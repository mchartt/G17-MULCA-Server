"""
Web research for Cadence: a bounded loop, with its guarantees in code.

    Understand -> Search -> Evaluate -> Refine -> Answer

    Understand  the ask model (plan_writer.py), or open_fact.py, decides that the project does not
                hold the answer and writes ONE standalone question; private_reason()
                refuses it if it carries anything private.
    Search      SearchProvider.search(): one model call that may use the
                provider's web search tool a few times.
    Evaluate    the same call returns a verdict (enough or not, what is missing,
                whether sources disagree); check_findings() then checks in code
                that a search really ran and that every source was really read.
    Refine      not enough: one more round with the model's next question, unless
                it repeats an earlier one, or rounds or time are over. An answer
                the checks refused is asked for again once.
    Answer      Research: the text and its sources, or an honest failure.

What the code guarantees, whatever the model writes:
  - only the checked question reaches the web: never the plan, the chat, the
    documents or the members (the provider is not given them);
  - no invented citation: a source the search tool did not return fails the round;
  - "I searched" is only ever said after a search that ran;
  - at most `rounds` rounds and `seconds` seconds: the loop always ends;
  - a web page can change nothing: the result is text and links, and no action
    is ever read from it.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .models import ProjectState

logger = logging.getLogger(__name__)

MAX_RESEARCH_QUESTION = 300
MAX_ANSWER = 800
MAX_SOURCES = 3
MAX_SOURCE_TITLE = 70
MAX_URL = 320  # an official gazette's address takes 240
MAX_URLS = 700  # all of them: with these, the longest answer stays under Discord's 2,000 characters
# A question sharing this many words in a row with the project's own texts is
# quoting them, not asking about the world.
COPIED_WORDS = 8


@dataclass(frozen=True, slots=True)
class Budget:
    """How far one research may go."""

    rounds: int
    seconds: float
    calls_per_round: int = 3
    refine_until: float = float("inf")  # seconds after which no further round starts


# A group waits in a chat. A round that started may finish, but no new one
# starts after `refine_until`: what was verified by then is said, with what is
# missing (measured 21/12: rounds 3-5 took up to a minute and completed no answer).
ORDINARY = Budget(rounds=3, seconds=40, refine_until=15)
COMPLEX = Budget(rounds=5, seconds=60, refine_until=30)


@dataclass(frozen=True, slots=True)
class WebSource:
    url: str
    title: str
    date: str = ""  # as the page gives it, "" when it does not


@dataclass(frozen=True, slots=True)
class Findings:
    """What one search round returned: the model's verdict and what the tool really did."""

    verdict: dict[str, Any]
    searches: int
    read_urls: frozenset[str]
    tokens: tuple[int, int] = (0, 0)  # input, output
    cost_usd: float = 0.0


class SearchProvider(Protocol):
    async def search(
        self, question: str, *, today: date, language: str, max_calls: int, earlier: list[str], timeout: float
    ) -> Findings:
        """One round. `earlier`: what the previous rounds found missing. Raises on a provider error."""


class Outcome(StrEnum):
    ANSWERED = "answered"
    PARTIAL = "partial"  # something verified, but the model says a part is missing
    NOT_FOUND = "not_found"  # searched, nothing good enough
    FAILED = "failed"  # the search itself did not work


@dataclass(frozen=True, slots=True)
class Research:
    outcome: Outcome
    text: str = ""
    sources: tuple[WebSource, ...] = ()
    missing: str = ""
    rounds: int = 0
    searches: int = 0
    seconds: float = 0.0
    tokens: tuple[int, int] = (0, 0)
    cost_usd: float = 0.0
    questions: tuple[str, ...] = field(default=())
    checked: date | None = None  # the day it was searched, when it was not now (research_memory.py)


class AnswerMemory(Protocol):
    """Answers already found (research_memory.py)."""

    async def recall(self, question: str, language: str) -> Research | None: ...

    async def keep(self, question: str, language: str, found: Research) -> None: ...


# ----------------------------------------------------------------------
# Understand: what may leave the server
# ----------------------------------------------------------------------

_PRIVATE = (
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),  # an email address
    re.compile(r"(?<!\w)\+?\d[\d\s().-]{7,}\d(?!\w)"),  # a phone or an id number
    re.compile(r"/join/\w+", re.IGNORECASE),  # an invite link of the space
    re.compile(r"\b(?:sk|xox[a-z]|gh[pousr]|AKIA)[-_]?[A-Za-z0-9_-]{10,}"),  # a key or a token
    re.compile(r"\b(?=\w*\d)(?=\w*[A-Za-z])\w{24,}\b"),
)
_ISO_DATES = re.compile(r"\b\d{4}(?:-\d{2}-\d{2})?(?:\s*[-–/]\s*\d{4}(?:-\d{2}-\d{2})?)?\b")


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", (text or "").casefold())


def private_reason(
    question: str, *, members: Iterable[str], state: ProjectState | None = None, documents: Iterable[str] = ()
) -> str:
    """Why this question must not leave the server, or "" when it may."""
    if any(p.search(_ISO_DATES.sub(" ", question)) for p in _PRIVATE):
        return "contact, code or key"
    asked = _words(question)
    for name in members:
        # "Ada Rossi (Slack)" -> ada, rossi: the first name alone is enough to point at a person.
        parts = [w for w in _words(re.sub(r"\(.*?\)", "", name)) if len(w) >= 3]
        written = {w.casefold() for w in re.findall(r"\b[A-ZÀ-Þ]\w+", question)}
        if any(part in written for part in parts) or (len(parts) > 1 and all(part in asked for part in parts)):
            return "a member's name"
    texts = list(documents)
    if state is not None:
        if state.charter is not None:
            texts += [state.charter.goal, *state.charter.deliverables]
        texts += [t.description for t in state.tasks]
        texts += [d.reason for d in state.decisions]
    runs = {tuple(asked[i : i + COPIED_WORDS]) for i in range(len(asked) - COPIED_WORDS + 1)}
    if runs:
        for text in texts:
            words = _words(text)
            if any(tuple(words[i : i + COPIED_WORDS]) in runs for i in range(len(words) - COPIED_WORDS + 1)):
                return "a passage of the project"
    return ""


# ----------------------------------------------------------------------
# Evaluate: what the model says, against what the tool did
# ----------------------------------------------------------------------


class Unverified(ValueError):
    """The round's answer does not hold: no search ran, or a source was never read."""


def clean_url(url: str) -> str:
    """An https link without tracking parameters or fragment, or "" when it is not one."""
    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname or "." not in parts.hostname or parts.username:
        return ""
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.startswith("utm_")])
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or "/", query, ""))


def _same_page(url: str) -> str:
    parts = urlsplit(clean_url(url))
    return f"{(parts.netloc or '').removeprefix('www.')}{parts.path.rstrip('/')}?{parts.query}".rstrip("?")


_MARK = re.compile(r"\[(\d+)\]")
_LINK = re.compile(r"\[([^\]]+)\]\((?:https?://)[^)]*\)")
_BARE_URL = re.compile(r"https?://\S+")
# "[1] (w3.org)": the search tool adds the site by itself after a citation; the source line already says it.
_SITE_AFTER_MARK = re.compile(r"(?<=\])([.,;:]?)\s*\((?:[\w-]+\.)+[a-z]{2,}\)", re.IGNORECASE)


def check_findings(found: Findings) -> tuple[str, tuple[WebSource, ...]]:
    """
    The answer text with its [n] marks and the sources behind them, renumbered
    in order of appearance. Raises Unverified when a claim cannot be traced.
    """
    if found.searches < 1:
        raise Unverified("no search ran")
    text = _BARE_URL.sub("", _LINK.sub(r"\1", str(found.verdict.get("answer") or ""))).strip()
    text = _SITE_AFTER_MARK.sub(r"\1", text)
    if not text:
        raise Unverified("empty answer")
    listed = found.verdict.get("sources") or []
    read = {_same_page(u) for u in found.read_urls}
    order: list[int] = []
    for mark in _MARK.findall(text):
        number = int(mark)
        if not 1 <= number <= len(listed):
            raise Unverified(f"[{number}] is not a listed source")
        if number not in order:
            order.append(number)
    if not order:
        raise Unverified("no source cited")
    if len(order) > MAX_SOURCES:
        raise Unverified("too many sources")
    sources = []
    for number in order:
        item = listed[number - 1]
        url = clean_url(str(item.get("url") or ""))
        if not url or _same_page(url) not in read:
            raise Unverified("a cited page was not returned by the search")
        if len(url) > MAX_URL:
            raise Unverified("the address of a cited page is too long: cite another page")
        host = (urlsplit(url).hostname or "").removeprefix("www.")
        title = " ".join(str(item.get("title") or "").replace("**", "").split()) or host
        sources.append(WebSource(url, title[:MAX_SOURCE_TITLE], str(item.get("date") or "").strip()[:20]))
    if len(text) > MAX_ANSWER:
        raise Unverified("answer too long")
    if sum(len(s.url) for s in sources) > MAX_URLS:
        raise Unverified("too many long addresses: cite fewer pages")
    text = _MARK.sub(lambda m: f"[{order.index(int(m.group(1))) + 1}]", text)
    return text, tuple(sources)


# ----------------------------------------------------------------------
# The loop
# ----------------------------------------------------------------------


class WebResearcher:
    def __init__(
        self,
        provider: SearchProvider,
        *,
        ordinary: Budget = ORDINARY,
        complex_: Budget = COMPLEX,
        clock: Callable[[], float] = time.monotonic,
        memory: AnswerMemory | None = None,
    ) -> None:
        self._provider = provider
        self._memory = memory
        self._ordinary = ordinary
        self._complex = complex_
        self._clock = clock

    async def recall(self, question: str, *, language: str) -> Research | None:
        """The answer, if this very question was already answered and still holds: no search, no cost."""
        return await self._memory.recall(question, language) if self._memory is not None else None

    async def run(self, question: str, *, complex_: bool = False, today: date, language: str) -> Research:
        """Search, and keep a complete answer for the next time. Never raises: every way it can end is an Outcome."""
        found = await self._search(question, complex_=complex_, today=today, language=language)
        if self._memory is not None and found.outcome is Outcome.ANSWERED:
            await self._memory.keep(question, language, found)
        return found

    async def _search(self, question: str, *, complex_: bool, today: date, language: str) -> Research:
        budget = self._complex if complex_ else self._ordinary
        started = self._clock()
        asked = " ".join(question.split())[:MAX_RESEARCH_QUESTION]
        questions: list[str] = []
        earlier: list[str] = []
        searches, tokens, cost, worked, retried = 0, (0, 0), 0.0, False, False
        best: tuple[str, tuple[WebSource, ...], str] | None = None

        def end(outcome: Outcome, text: str = "", sources: tuple[WebSource, ...] = (), missing: str = "") -> Research:
            return Research(
                outcome, text, sources, missing, len(questions), searches, self._clock() - started, tokens, cost, tuple(questions)
            )

        while len(questions) < budget.rounds:
            left = budget.seconds - (self._clock() - started)
            if left <= 1 or (questions and budget.seconds - left > budget.refine_until):
                break
            questions.append(asked)
            try:
                found = await asyncio.wait_for(
                    self._provider.search(
                        asked, today=today, language=language, max_calls=budget.calls_per_round, earlier=list(earlier), timeout=left
                    ),
                    timeout=left,
                )
            except Exception as error:  # a timeout too; CancelledError is not an Exception and goes through
                logger.warning("web research round %d failed: %s", len(questions), type(error).__name__)
                break  # the provider's client already retries what is worth retrying
            worked = worked or found.searches > 0
            searches += found.searches
            tokens = (tokens[0] + found.tokens[0], tokens[1] + found.tokens[1])
            cost += found.cost_usd
            missing = " ".join(str(found.verdict.get("missing") or "").split())[:200]
            try:
                text, sources = check_findings(found)
            except Unverified as error:
                logger.info("web research round %d not verified: %s", len(questions), error)
                earlier.append(f"the last answer was refused: {error}")
                if not retried and found.searches > 0 and str(found.verdict.get("answer") or "").strip():
                    retried = True  # it found something and wrote it badly: the same question, once more
                    continue
            else:
                if found.verdict.get("enough") is True:
                    return end(Outcome.ANSWERED, text, sources)
                best = (text, sources, missing)
                earlier.append(missing or "the evidence was not enough")
            following = " ".join(str(found.verdict.get("next_question") or "").split())[:MAX_RESEARCH_QUESTION]
            if not following or _words(following) in [_words(q) for q in questions]:
                break  # nothing new to look for: another round would only cost time
            asked = following
        if best is not None:
            return end(Outcome.PARTIAL, *best)
        return end(Outcome.NOT_FOUND if worked else Outcome.FAILED)


# ----------------------------------------------------------------------
# Answer: what the group reads
# ----------------------------------------------------------------------


# The answer already says what it could not confirm: once is enough.
_SAYS_MISSING = re.compile(r"\b(?:could(?: not|n[’']t) (?:confirm|verify|find)|non ho (?:potuto|trovato))\b", re.IGNORECASE)


def is_italian(language: str) -> bool:
    """A language as the models name it in English ("Italian")."""
    return language.strip().lower().startswith(("ital", "it-")) or language.strip().lower() == "it"


def research_text(found: Research, *, it: bool) -> str:
    """
    The chat message, plain text on every channel. The last lines are the
    sources, "[1] title — url", under a fixed label the clients recognise.
    """
    if found.outcome is Outcome.FAILED:
        return (
            "La ricerca sul web non ha funzionato, quindi non ho una risposta verificata. Riprovate tra poco."
            if it else "The web search did not work, so I have no verified answer. Try again in a moment."
        )
    if found.outcome is Outcome.NOT_FOUND:
        return (
            "Ho cercato sul web, ma non ho trovato una fonte abbastanza affidabile per rispondere."
            if it else "I searched the web but found no source reliable enough to answer."
        )
    lines = [found.text]
    if found.outcome is Outcome.PARTIAL and found.missing and not _SAYS_MISSING.search(found.text):
        lines.append(f"{'Non ho trovato conferma su' if it else 'I could not confirm'}: {found.missing.rstrip('.')}.")
    if found.checked is not None:
        lines.append(f"Verificato il {found.checked:%d/%m}." if it else f"Checked on {found.checked:%d %b}.")
    lines.append("Fonti web:" if it else "Web sources:")
    for n, source in enumerate(found.sources, start=1):
        when = f" ({source.date})" if source.date else ""
        lines.append(f"[{n}] {source.title}{when} — {source.url}")
    return "\n".join(lines)


# ----------------------------------------------------------------------
# What a member said about searching: decided here, not by the model
# ----------------------------------------------------------------------

_NO_SEARCH = re.compile(
    r"\b(?:non|senza)\s+(?:\w+\s+)?(?:cercare|cerca|cercarlo|ricerche|guardare)\b.*\b(?:web|internet|online|rete|google)\b"
    r"|\b(?:don'?t|do not|without|no need to)\s+(?:\w+\s+)?(?:search|searching|google|googling|look(?:ing)?)\b.*\b(?:web|internet|online|up|it)\b",
    re.IGNORECASE,
)
_SEARCH = re.compile(
    r"\b(?:cerca(?:mi|ci|lo|la|re)?|controlla(?:re)?|verifica(?:re)?|guarda(?:re)?)\b[^.?!]{0,60}\b(?:sul web|su internet|in rete|online|su google)\b"
    r"|\bfa(?:i|re)?\s+una\s+ricerca\s+(?:sul web|su internet|in rete|online)\b"
    r"|\b(?:search|check|look(?: it| this)?(?: up)?|verify)\b[^.?!]{0,60}\b(?:the web|the internet|online|on google)\b",
    re.IGNORECASE,
)
# "I searched…" in an answer that rests on no search.
CLAIMS_SEARCH = re.compile(
    r"\b(?:ho (?:appena )?(?:cercato|controllato|verificato|trovato)|dalla (?:mia )?ricerca|cercando)\b[^.?!]{0,40}\b(?:web|internet|online|rete)\b"
    r"|\bI(?:'ve| have)?(?: just)? (?:searched|checked|looked|found)\b[^.?!]{0,40}\b(?:web|internet|online)\b"
    r"|\baccording to (?:the web|my search)\b",
    re.IGNORECASE,
)


_AGAIN = re.compile(
    r"\b(?:di nuovo|ricontrolla\w*|riverifica\w*|ricerca(?:lo|la)?\s+ancora|aggiornat[aoie]|è ancora così|"
    r"again|re-?check|double.?check|up to date|still (?:true|valid|the case))\b",
    re.IGNORECASE,
)


def asks_to_search_again(text: str) -> bool:
    """ "Check again", "is it still so?": an answer found before is not enough."""
    return bool(_AGAIN.search(text or ""))


def asks_not_to_search(text: str) -> bool:
    return bool(_NO_SEARCH.search(text or ""))


def asks_to_search(text: str) -> bool:
    return bool(_SEARCH.search(text or "")) and not asks_not_to_search(text)
