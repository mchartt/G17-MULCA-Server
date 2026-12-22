"""
ProactiveBridge: how a coordinator strategy (CS5, CS2, CS3) becomes a card.

Where it sits (M3):

    intervention agent picks a strategy
        -> CoalaPolicy.on_intervention_signal (cognition/policy.py)
             existing vetoes (cooldown, modality)
             -> bridge.offer(...)            "is this one of yours?"
                  NOT_MINE -> the lab's normal path (main agent replies)
                  VETOED   -> silence (one of the rules below said no)
                  TAKEN    -> silence in the chat; the card is drafted in the
                              background and posted when ready

Deterministic rules, checked in code and never left to the model (project
rules 4.3 and 11, spec NFR3, GL4, GL10):

    R1  only in a group conversation, never in a DM
    R2  one draft at a time per group; a more urgent strategy (PRIORITY) that
        fires while a less urgent one is still being drafted replaces it,
        only before that draft is saved (in the 20/11 live run a CS5 card on
        "I'll look at it tonight" made the CS7 on "Mathias must first send me
        the data for the RASD" be dropped 7 s later)
    R3  at least MIN_MESSAGES_BETWEEN messages since the last proactive card
    R4  at least MIN_SECONDS_BETWEEN since the last proactive card.
        A need the group stated (STATED_NEEDS) that R2, R3 or R4 stops is put
        off, not lost: it is asked once the seconds of R4 have passed, if it still
        stands (`_keep`). Live, 22/12: "the poster has nobody" said ten
        seconds after a card on the sources never got its own
    R5  never right after the agent's own message (no two in a row), except for
        STATED_NEEDS: the member who wrote in between has just said the need
    R6  "Not now": a silenced (strategy, topic) never gets a card (checked
        after the draft, when the topic is known)
    R7  CS5: no card for a task the plan already shows with an owner;
        CS7: no card for a task already marked blocked, or for a dependency
        the plan already records; K3: no card on a decision already reopened
    R8  no card while the plan opener listens for the group's answers to
        "How do you want to plan the work?" (opener.py): their replies
        ("I take the API") are answers, not gaps to fill
    R9  no second card on the same thing (topic, plan task, or a task title in
        other words) while the first waits for a click, nor for a day after
        the group said no to it. An owner card and a "who takes it?" card on
        one task are the same thing (22/12: two within three messages)
    R10 one responder per message: a message the client already sent to
        Cadence's ask (a web follow-up offered as "maybe") is not answered a
        second time by the lab's solicited strategies (respond_when_addressed,
        remember, provide_summary). Before this, such a follow-up could get
        two replies, the second in English from an agent that cannot see the
        plan ("I have no access beyond the chat", 20/11 screenshots). The same
        holds for a card: a message Cadence's ask already has gets no
        proactive card as well (21/11 live test: one line, "qualcuno dovrebbe
        preparare le domande entro venerdì", got two cards and a chat reply)
    R11 one voice: in a group text chat the lab's solicited strategies are
        answered by Cadence's ask (plan_commands.answer_late, a sure call),
        which reads the project, never by the lab's main agent. The lab's
        intervention agent still decides WHEN; only who writes changes. Not
        in a DM, not for a spoken turn, and the lab's path stays the fallback
        when Cadence cannot take the message
    R12 the lab's unsolicited strategies (pleasant_conversation,
        maintain_focus, resolve_conflict, participation_equality) never speak
        in a group chat or a group voice call while the coordinator is on. They are left out
        of the "ambient" catalog (run_server.py), but the web runs in "wake"
        mode, whose catalog still offers them: on 21/11 pleasant_conversation
        answered "blu o verde?" in English, from the agent that cannot see
        the plan

    R13 a member asked Cadence to be quiet (quiet.py): nothing unasked for two
        hours, or until someone says it may speak again. It still answers
        whoever calls it.

    R14 people first (22/12). A card or an idea nobody asked for comes
        after SETTLE_SECONDS of silence, so the group can answer by itself. The
        seconds count from the last message, and the card is written meanwhile.
        A card a member asks for (plan_commands.py) never waits. If somebody writes meanwhile, the draft is
        made again on the chat as it is now, where "I'll do it" ends in
        silence. So Cadence speaks into a pause, or, after SETTLE_ROUNDS
        drafts, about something the chat left behind, and never over people
        who are answering each other. A stated blocker waits only when it is
        the last thing said
    R15 with MAX_OPEN cards still waiting for a click nothing else is asked,
        except about a stated blocker: a group that does not answer is telling
        us something

CS9 (idea.py): one idea in the chat when the group says it is stuck. The rarest
of all: besides R3 and R4, IDEA_MESSAGES and IDEA_SECONDS since the last idea.

CS8 (open_fact.py) follows the same rules but posts a chat message instead of
a card: a fact the group is stuck on, looked up on the web, with its sources.
It is the least urgent draft (R2), and it waits for the long R3/R4 gaps.

R3 and R4 count only cards actually posted: a draft that fails or is
dropped does not silence the group. Their marker is saved in the group's
SQLite file (store.save_mark("proactive", ...)) and read back on the first offer of
a new session, so a server restart does not reset them. The policy's own cooldown
(`cooldown_messages` in the strategy YAML) still applies on top, and it counts
every draft, posted or not. STATED_NEEDS have none: with it the judge is told
not to pick the strategy at all, so a need said then never reached R3 and R4, which
can put it off (live, 22/12).

Linked groups (links.py): several channels share one project, and each has
its own bridge. The group must still get one unsolicited card at a time, so:
    - R4 (time) is for the whole group: the time of the last card is read
      from the shared file at every offer, whichever channel posted it;
    - R3 (messages) stays per channel, because each channel counts its own
      messages: its count is saved under "proactive:<conversation id>";
    - the members a card may name (CS5 owner) are the group's, on every
      channel (`members`, the router's roster), not only this channel's.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, replace
from collections.abc import Awaitable, Callable
from datetime import date
from enum import StrEnum
from functools import partial
from typing import Any

from .models import BlockerCertainty, BlockerPayload, Proposal, ProposalKind, TaskAssignmentPayload, TaskStatus
from .plan_writes import known_prerequisite, topic_key
from .project_memory import RESEND_EVERY, project_memory
from .proactive_writer import STRATEGY_KINDS, ChatLine, ProactiveDraft, ProactiveWriter
from .idea import IDEA, IdeaWriter
from .open_fact import OPEN_FACT, OpenFactWriter
from .proposals import ProposalService
from .quiet import QUIET_MARK, QUIET_SECONDS
from .store import CoordinationStore
from .web_research import Outcome, WebResearcher, is_italian, research_text

logger = logging.getLogger(__name__)

MIN_MESSAGES_BETWEEN = 10  # NFR3: one unsolicited intervention every 10 messages at most
MIN_SECONDS_BETWEEN = 5 * 60  # NFR3: ... and every 5 minutes at most
# What the group itself just said it needs is not held back that long (22/11
# demo run): "I'll write the guide by Tuesday", an agreed change, "app or
# kiosk, we keep going back and forth" and "I'm stuck until…" got no card
# because another card had been posted a minute before, in another channel
# too. These three record the group's own words; the long gap stays for the
# cards Cadence thinks of by itself (delegation, a decision reopened).
STATED_NEEDS = frozenset({"cs5_owner_and_date", "cs3_close_decision", "cs7_blockers_dependencies"})
# 22/12: 2 messages and 60 s let two cards out within three lines of an evening
# chat. A blocker keeps the short gap: somebody is waiting.
STATED_MESSAGES_BETWEEN = 4
STATED_SECONDS_BETWEEN = 120
BLOCKER = "cs7_blockers_dependencies"
BLOCKER_MESSAGES_BETWEEN = 2
BLOCKER_SECONDS_BETWEEN = 60
SETTLE_SECONDS = 8.0  # R14: silence since the last message, the writing of the card included
SETTLE_ROUNDS = 3  # drafts of one card while people keep writing; then it is let go
MAX_OPEN = 2  # R15
REFUSED_SECONDS = 24 * 3600  # R9
CHAT_WINDOW = 20  # recent messages the writer sees
KEPT_SECONDS = 10 * 60  # a need put off is let go after this: the chat is elsewhere by then
MAX_KEPT = 3
KEPT_CHECK_SECONDS = 15.0  # another channel of the group may post a card meanwhile
# R2: which draft wins when two strategies fire close together. A stated
# blocker with a date at risk matters more than an open decision, which
# matters more than a missing owner or a simple task to hand out.
PRIORITY = {
    "cs7_blockers_dependencies": 3,
    "cs3_close_decision": 2,
    "cs3_reopened_decision": 2,
    "cs5_owner_and_date": 1,
    "cs2_delegate_simple_task": 0,
    OPEN_FACT: 0,
    IDEA: 0,
}
# CS9: an idea nobody asked for is welcome now and then, not as a habit.
IDEA_MESSAGES = 20
IDEA_SECONDS = 20 * 60
IDEA_MARK = "proactive_idea"


# The lab's strategies that answer a member with free text (R10).
SOLICITED = frozenset({"respond_when_addressed", "remember", "provide_summary", "always_reply"})
CLAIM_SECONDS = 120
# R11 answers only the message just judged. Found live 21/12: in a Discord
# call the observers judge every spoken turn, and when a turn had no transcript
# the newest line of the history was an old typed question, so Cadence answered
# it again in the chat, unasked, minutes later. A typed message is judged within
# seconds of being sent.
STALE_SECONDS = 60


def claim_key(text: str) -> str:
    return " ".join((text or "").lower().split())[:300]


@dataclass(frozen=True, slots=True)
class Kept:
    """A need the group stated while no card could come: asked a little later (`_keep`)."""

    strategy_id: str
    chat: list[ChatLine]  # up to the line that states it
    message_count: int
    reason: str
    at: float


def _gaps(strategy_id: str) -> tuple[int, float]:
    """R3 and R4: the messages and the seconds since the last card."""
    if strategy_id == BLOCKER:
        return BLOCKER_MESSAGES_BETWEEN, BLOCKER_SECONDS_BETWEEN
    if strategy_id in STATED_NEEDS:
        return STATED_MESSAGES_BETWEEN, STATED_SECONDS_BETWEEN
    return MIN_MESSAGES_BETWEEN, MIN_SECONDS_BETWEEN


class Verdict(StrEnum):
    NOT_MINE = "not_mine"
    VETOED = "vetoed"
    TAKEN = "taken"


class ProactiveBridge:
    def __init__(
        self,
        conversation: Any,
        *,
        writer: ProactiveWriter,
        store: Callable[[], CoordinationStore],
        service: Callable[[], ProposalService],
        send_proposal: Callable[[Proposal], Awaitable[None]],
        members: Callable[[], dict[int, str]] | None = None,
        today: Callable[[], date] = date.today,
        clock: Callable[[], float] = time.time,
        listening: Callable[[], bool] | None = None,
        answer: Callable[[int, str], bool] | None = None,
        name_of: Callable[[int], str | None] | None = None,
        open_facts: OpenFactWriter | None = None,
        ideas: IdeaWriter | None = None,
        researcher: WebResearcher | None = None,
        say: Callable[[str], Awaitable[None]] | None = None,
        activity: Callable[[str, str], Awaitable[None]] | None = None,
        written: Callable[[str], Awaitable[str]] | None = None,
        settle_seconds: float = 0.0,
    ) -> None:
        self._conversation = conversation
        # R11: hands a message to Cadence's ask (router); False = it could not take it.
        self._answer = answer
        # R8: True while the plan opener waits for the group's answers.
        self._listening = listening or (lambda: False)
        self._writer = writer
        self._store = store
        self._service = service
        self._send_proposal = send_proposal
        # Who a card may name: the whole group when linked, else this channel.
        self._members = members or (lambda: dict(conversation.participants()))
        # The group's name for a speaker ("Ada (Slack)", names.py): the chat lines a card
        # writer reads use the same names as the members it may name.
        self._name_of = name_of or (lambda speaker: None)
        # R3 counts this channel's own messages; R4's time is the group's.
        self._count_mark = f"proactive:{getattr(conversation, 'conversation_id', '')}"
        # CS8: all four, or the strategy is not one of this bridge's.
        self._open_facts = open_facts
        self._ideas = ideas  # CS9: with `say`, or the strategy is not one of this bridge's
        self._last_idea: tuple[int, float] | None = None
        self._quiet_until = 0.0  # R13
        self._researcher = researcher
        self._say = say
        self._activity = activity
        self._written = written  # a spoken line as corrected (spoken_text.py)
        self._looked_up: set[str] = set()  # questions already looked up in this session
        self._settle_seconds = settle_seconds
        self._lines: list[ChatLine] = []  # R14: what was said since the running draft was asked for
        self._said = asyncio.Event()
        self._last_said = time.monotonic()
        self._today = today
        self._clock = clock
        self._task: asyncio.Task | None = None
        # R2: the strategy being drafted, and whether its draft is still only
        # a model call (it can then be replaced; once saving starts, never).
        self._drafting: str | None = None
        self._running: Kept | None = None  # the stated need being drafted, put off if R2 replaces it
        self._kept: list[Kept] = []
        self._keeper: asyncio.Task | None = None
        self._recent: deque[ChatLine] = deque(maxlen=CHAT_WINDOW)  # what was said, card or no card
        self._cited: deque[tuple[str, str]] = deque(maxlen=50)  # the lines the last cards rest on
        # Message count and time of the last card posted (R3, R4).
        self._last_count: int | None = None
        self._last_at: float | None = None
        self._mark_loaded = False
        # R10: texts the client sent to Cadence's ask, and when.
        self._claimed: dict[str, float] = {}
        # Card offers vetoed by R10, by message: (at, strategy, history, count, assistant id, reason).
        self._held: dict[str, tuple] = {}
        # Messages ask read as a possible follow-up and did not answer: a card may still come.
        self._silent: dict[str, float] = {}
        # K1: the project memory last told to the observer, and when.
        self._memory_sent: str | None = None
        self._memory_sent_at_count = 0

    # ------------------------------------------------------------------
    # Called by CoalaPolicy
    # ------------------------------------------------------------------

    async def offer(
        self,
        strategy_id: str,
        *,
        history: list,
        message_count: int,
        assistant_id: int,
        reason: str = "",
    ) -> Verdict:
        """
        Decide at once (the turn is waiting); the draft runs in the background.
        `reason`: the intervention agent's words on why the strategy fired
        (its prompt fragment), handed to the card writer.
        """
        looks_up = strategy_id == OPEN_FACT and self._researcher is not None
        has_idea = strategy_id == IDEA and self._ideas is not None and self._say is not None
        if strategy_id not in STRATEGY_KINDS and not looks_up and not has_idea:
            if strategy_id not in SOLICITED:
                if self._group_turn():
                    logger.info(
                        "%s coordinator vetoed %s: R12 the lab's unsolicited strategies stay silent",
                        self._conversation.conversation_id, strategy_id,
                    )
                    return Verdict.VETOED
                return Verdict.NOT_MINE
            if not history:
                return Verdict.NOT_MINE
            last = history[-1]
            if self.is_claimed(last.content):
                logger.info("%s coordinator: R10 Cadence's ask already has this message", self._conversation.conversation_id)
                return Verdict.VETOED
            return self._hand_to_ask(strategy_id, last, assistant_id)
        if history and self.is_claimed(history[-1].content) and claim_key(history[-1].content) not in self._silent:
            logger.info(
                "%s coordinator vetoed %s: R10 Cadence's ask already has this message",
                self._conversation.conversation_id, strategy_id,
            )
            # Kept for a moment: if ask stays silent on this message (it was
            # not for Cadence after all), the card it deserved is offered
            # again (`release`). 22/11: "I'm stuck on the screen texts" and
            # "I'll have them by tomorrow" got nothing, because each was
            # written right after its author had talked to Cadence.
            self._held[claim_key(history[-1].content)] = (
                self._clock(), strategy_id, list(history), message_count, assistant_id, reason
            )
            return Verdict.VETOED
        await self._load_mark()
        if self._preempt(strategy_id):
            logger.info("%s coordinator: %s replaces a draft still being written", self._conversation.conversation_id, strategy_id)
        chat = [
            ChatLine(speaker=self._name_of(u.speaker_id) or u.speaker_name or str(u.speaker_id), text=u.content, at_ms=u.timestamp_ms)
            for u in history[-CHAT_WINDOW:]
            if u.speaker_id != assistant_id and u.content.strip()
        ]
        # Not `reason`: that is the judge's own words, passed on to the writer below.
        vetoed = self._veto(history, message_count, assistant_id, strategy_id)
        if vetoed:
            logger.info("%s coordinator vetoed %s: %s", self._conversation.conversation_id, strategy_id, vetoed)
            if vetoed.startswith(("R2", "R3", "R4")) and strategy_id in STATED_NEEDS and chat:
                self._keep(Kept(strategy_id, chat, message_count, reason, self._clock()))
            return Verdict.VETOED
        self._start(strategy_id, chat, message_count, reason)
        return Verdict.TAKEN

    def _start(self, strategy_id: str, chat: list[ChatLine], message_count: int, reason: str, *, kept: bool = False) -> None:
        self._lines = []
        self._last_said = time.monotonic()
        self._running = Kept(strategy_id, chat, message_count, reason, self._clock()) if strategy_id in STATED_NEEDS else None
        if strategy_id == OPEN_FACT:
            work = self._answer_open_fact
        elif strategy_id == IDEA:
            work = self._offer_idea
        else:
            work = partial(self._post, strategy_id, kept=kept)
        self._task = asyncio.create_task(self._work(work, chat, message_count, reason))

    # ------------------------------------------------------------------
    # A stated need that R2, R3 or R4 put off
    # ------------------------------------------------------------------

    def _keep(self, need: Kept) -> None:
        self._kept = [*self._kept, need][-MAX_KEPT:]
        if self._keeper is None or self._keeper.done():
            self._keeper = asyncio.create_task(self._ask_kept())

    async def _ask_kept(self) -> None:
        """Ask what was put off, one card at a time, as soon as R4 allows it (its wait replaces R3's messages)."""
        try:
            while self._kept:
                if self._task is not None and not self._task.done():
                    await asyncio.wait({self._task})
                    continue
                await self._load_mark()
                now = self._clock()
                # Said again while its own card was being written: that card is enough.
                self._kept = [
                    need for need in self._kept
                    if now - need.at < KEPT_SECONDS and (need.chat[-1].speaker, need.chat[-1].text[:300]) not in self._cited
                ]
                if now < self._quiet_until:  # R13
                    self._kept = []
                ready = [need for need in self._kept if self._last_at is None or now - self._last_at >= _gaps(need.strategy_id)[1]]
                if not ready or self._listening():
                    if self._kept:
                        await asyncio.sleep(KEPT_CHECK_SECONDS)
                    continue
                if self._task is not None and not self._task.done():
                    continue  # another card began while the marks were read
                need = max(ready, key=lambda n: (PRIORITY.get(n.strategy_id, 0), -n.at))
                self._kept = [other for other in self._kept if other is not need]
                chat, since = self._until_now(need.chat)
                logger.info("%s coordinator: %s, put off before, is asked now", self._conversation.conversation_id, need.strategy_id)
                self._start(need.strategy_id, chat, need.message_count + since, need.reason, kept=True)
        except Exception:
            logger.exception("%s coordinator could not ask what was put off", self._conversation.conversation_id)

    def _until_now(self, chat: list[ChatLine]) -> tuple[list[ChatLine], int]:
        """The chat up to the need, with what was said since, and how many lines that is."""
        recent = [(line.speaker, line.text) for line in self._recent]
        last = (chat[-1].speaker, chat[-1].text)
        after = len(recent) - recent[::-1].index(last) if last in recent else 0
        known = {(line.speaker, line.text) for line in chat[-SETTLE_ROUNDS:]}
        new = [line for line in list(self._recent)[after:] if (line.speaker, line.text) not in known]
        return [*chat, *new][-CHAT_WINDOW:], len(new)

    async def _work(self, work, chat: list[ChatLine], message_count: int, reason: str) -> None:
        """Run a draft on the chat as written: spoken lines with the recogniser's mistakes corrected."""
        await work(await self._as_written(chat), message_count, reason)

    async def _as_written(self, chat: list[ChatLine]) -> list[ChatLine]:
        if self._written is None:
            return chat
        return [replace(line, text=await self._written(line.text)) for line in chat]

    def heard(self, speaker_id: int, name: str, text: str, at_ms: int) -> None:
        """R14: somebody wrote or spoke in the group, whatever the judge makes of it."""
        if not text.strip():
            return
        line = ChatLine(speaker=self._name_of(speaker_id) or name, text=text, at_ms=at_ms)
        self._recent.append(line)
        if self._task is not None and not self._task.done():
            self._lines.append(line)
            self._last_said = time.monotonic()
            self._said.set()

    async def _pause(self) -> bool:
        """Give people time to answer: True once nobody wrote for long enough, False as soon as somebody does."""
        if self._lines:
            return False
        self._said.clear()
        try:
            await asyncio.wait_for(self._said.wait(), timeout=max(0.0, self._last_said + self._settle_seconds - time.monotonic()))
        except TimeoutError:
            return True
        return False

    async def _with_new_lines(self, chat: list[ChatLine]) -> list[ChatLine]:
        """The chat as it is now."""
        new, self._lines = self._lines, []
        known = {(line.speaker, line.text) for line in chat[-SETTLE_ROUNDS:]}
        return [*chat, *await self._as_written([line for line in new if (line.speaker, line.text) not in known])][-CHAT_WINDOW:]

    def set_answer(self, answer: Callable[[int, str], bool] | None) -> None:
        """R11: the router gives the way to Cadence's ask once its commands exist."""
        self._answer = answer

    def _group_turn(self) -> bool:
        """
        True in a group conversation, typed or spoken (R12). Spoken too since
        27/11: a Discord voice call listened to in "ambient" mode, so that
        Cadence can turn what is said into cards, must not hear the lab's
        unsolicited strategies speak up either. Since 14/12 nothing is said
        aloud at all in a group call (policy._never_speaks).
        """
        return not (self._conversation.is_private or self._conversation.is_ephemeral)

    def _hand_to_ask(self, strategy_id: str, last: Any, assistant_id: int) -> Verdict:
        """R11: a solicited strategy in a group text chat is answered by Cadence's ask."""
        conversation_id = self._conversation.conversation_id
        text = (getattr(last, "content", "") or "").strip()
        speaker = getattr(last, "speaker_id", None)
        if (
            self._answer is None
            or self._conversation.is_private
            or self._conversation.is_ephemeral
            or getattr(last, "modality", "text") != "text"
            or not text
            or speaker is None
            or speaker == assistant_id
        ):
            return Verdict.NOT_MINE
        at_ms = getattr(last, "timestamp_ms", None)
        if isinstance(at_ms, (int, float)) and at_ms > 0 and self._clock() - at_ms / 1000 > STALE_SECONDS:
            logger.info(
                "%s coordinator vetoed %s: R11 the newest message is %.0f s old, not the turn just judged",
                conversation_id, strategy_id, self._clock() - at_ms / 1000,
            )
            return Verdict.VETOED
        try:
            taken = self._answer(speaker, text)
        except Exception:  # the lab's path stays the fallback: the member still gets an answer
            logger.exception("%s coordinator: could not hand %s to Cadence's ask", conversation_id, strategy_id)
            return Verdict.NOT_MINE
        if not taken:
            return Verdict.NOT_MINE
        self.claim(text)
        logger.info("%s coordinator: R11 %s answered by Cadence's ask", conversation_id, strategy_id)
        return Verdict.TAKEN

    def claim(self, text: str) -> None:
        """R10: the client sent this message to Cadence's ask; the lab's agent must not answer it too."""
        now = self._clock()
        self._claimed = {k: at for k, at in self._claimed.items() if now - at < CLAIM_SECONDS}
        self._claimed[claim_key(text)] = now

    async def release(self, text: str) -> Verdict | None:
        """
        Cadence's ask read this message as a possible follow-up and stayed
        silent: the message is nobody's any more. If the judge had a card for
        it (held by R10), that card is offered now; if the judge comes later,
        it is let through. Returns the new verdict, or None if nothing was held.
        """
        key = claim_key(text)
        now = self._clock()
        # The claim stays (the lab's agent must still not answer this message);
        # only a card is let through from now on.
        self._silent = {k: at for k, at in self._silent.items() if now - at < CLAIM_SECONDS}
        self._silent[key] = now
        self._held = {k: v for k, v in self._held.items() if now - v[0] < CLAIM_SECONDS}
        held = self._held.pop(key, None)
        if held is None:
            return None
        _, strategy_id, history, message_count, assistant_id, reason = held
        logger.info("%s coordinator: ask stayed silent, %s is offered again", self._conversation.conversation_id, strategy_id)
        return await self.offer(strategy_id, history=history, message_count=message_count, assistant_id=assistant_id, reason=reason)

    def is_claimed(self, text: str) -> bool:
        at = self._claimed.get(claim_key(text))
        return at is not None and self._clock() - at < CLAIM_SECONDS

    def busy(self) -> str:
        """For time-driven messages (CS6, timed check-in): R2 and R8 of this bridge, or ""."""
        if self._task is not None and not self._task.done():
            return "R2 a card draft is running"
        if self._listening():
            return "R8 the plan opener is listening"
        if self._clock() < self._quiet_until:
            return "R13 a member asked for quiet"
        return ""

    async def set_quiet(self, quiet: bool) -> None:
        """R13: a member asked Cadence to be quiet, or to speak again; for the whole group, kept across restarts."""
        self._quiet_until = self._clock() + QUIET_SECONDS if quiet else 0.0
        if quiet:
            self._kept = []
        if quiet and self._task is not None and not self._task.done() and self._drafting is not None:
            self._task.cancel()  # what was being written is no longer wanted
        await self._store().save_mark(QUIET_MARK, 0, self._quiet_until)

    async def observer_note(self, message_count: int) -> str:
        """
        K1: the project memory for the intervention agent (project_memory.py),
        or "" when it has not changed since it was last sent and fewer than
        RESEND_EVERY messages have passed. Called by the policy on every
        judged turn; a database error gives "" (the turn goes on as before).
        """
        try:
            state = await self._store().load_state()
            note = project_memory(state, dict(self._members()), self._today())
        except Exception:
            logger.exception("%s coordinator: could not build the project memory", self._conversation.conversation_id)
            return ""
        if not note:
            return ""
        stale = message_count - self._memory_sent_at_count >= RESEND_EVERY
        if note == self._memory_sent and not stale:
            return ""
        self._memory_sent = note
        self._memory_sent_at_count = message_count
        return note

    async def wait(self) -> None:
        """Wait for a running draft (tests, shutdown)."""
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)

    async def _load_mark(self) -> None:
        """
        The R3/R4 markers from the group's file. The time of the last card is
        read at every offer (another channel of the group may have posted one
        a minute ago); this channel's message count only once, after a restart.
        """
        try:
            store = self._store()
            shared = await store.mark("proactive")
            if shared is not None and (self._last_at is None or shared[1] > self._last_at):
                self._last_at = shared[1]
            quiet = await store.mark(QUIET_MARK)
            self._quiet_until = quiet[1] if quiet is not None else 0.0
            idea = await store.mark(IDEA_MARK)
            if idea is not None:
                # Another channel's idea counts for its time; the messages are this channel's own.
                count = self._last_idea[0] if self._last_idea is not None else idea[0]
                self._last_idea = (count, idea[1])
            if not self._mark_loaded:
                self._mark_loaded = True
                own = await store.mark(self._count_mark)
                if own is not None and self._last_count is None:
                    self._last_count = own[0]
        except Exception:
            logger.exception("%s coordinator: could not read the R3/R4 marker", self._conversation.conversation_id)

    # ------------------------------------------------------------------
    # Rules and drafting
    # ------------------------------------------------------------------

    def _preempt(self, strategy_id: str) -> bool:
        """R2: cancel a running draft of a less urgent strategy, if it is still only a model call."""
        running = self._drafting
        if self._task is None or self._task.done() or running is None:
            return False
        if PRIORITY.get(strategy_id, 0) <= PRIORITY.get(running, 0):
            return False
        self._task.cancel()
        self._task = None
        self._drafting = None
        if self._running is not None:
            self._keep(self._running)
        return True

    def _veto(self, history: list, message_count: int, assistant_id: int, strategy_id: str = "") -> str:
        """The first rule (R1-R5, R8) that says no, or "" if none does."""
        if self._conversation.is_private or self._conversation.is_ephemeral:
            return "R1 not a group conversation"
        if self._task is not None and not self._task.done():
            return "R2 a draft is already running"
        if self._listening():
            return "R8 the plan opener is listening for the group's answers"
        if self._clock() < self._quiet_until:
            return "R13 a member asked for quiet"
        if strategy_id == IDEA and self._last_idea is not None:
            count, at = self._last_idea
            if self._clock() - at < IDEA_SECONDS or 0 <= message_count - count < IDEA_MESSAGES:
                return "CS9 an idea was offered a short while ago"
        messages, seconds = _gaps(strategy_id)
        # Below 0: the session was rebuilt and counts from the start again; R4 still holds.
        if self._last_count is not None and 0 <= message_count - self._last_count < messages:
            return "R3 too few messages since the last card"
        if self._last_at is not None and self._clock() - self._last_at < seconds:
            return "R4 too little time since the last card"
        if strategy_id not in STATED_NEEDS and len(history) >= 2 and history[-2].speaker_id == assistant_id:
            # history[-1] is the message being judged; the one before it is
            # the agent's own: a card now would be two agent messages in a row.
            # Not for what the member just stated: said once, right after an
            # answer to somebody else, it was lost for good (live, 22/12).
            return "R5 the agent spoke last"
        return ""

    async def _post(self, strategy_id: str, chat: list[ChatLine], message_count: int, noticed: str = "", *, kept: bool = False) -> None:
        """Draft, check R6 and R7, save the pending proposal, send the card. `kept`: a need put off before."""
        conversation_id = self._conversation.conversation_id
        try:
            store = self._store()
            state = await store.load_state()
            waiting = await store.open_proposals(self._clock())
            if strategy_id != BLOCKER and sum(_unasked(card) for card in waiting) >= MAX_OPEN:
                logger.info("%s coordinator vetoed %s: R15 the group has cards to answer", conversation_id, strategy_id)
                return
            waiting += await store.refused_proposals(self._clock() - REFUSED_SECONDS)
            snoozes = await store.active_snoozes(self._clock())
            silenced = sorted(topic for sid, topic in snoozes if sid == strategy_id)
            members = dict(self._members())
            asked = [title for card in waiting if (title := _asks(card))]
            self._drafting = strategy_id
            for turn in range(1, SETTLE_ROUNDS + 1):
                draft = await self._writer.draft(
                    strategy_id,
                    chat=chat,
                    members=members,
                    profiles=state.members,
                    tasks=state.tasks,
                    silenced_topics=silenced,
                    today=self._today(),
                    decisions=state.decisions,
                    noticed=noticed,
                    asked=asked,
                    kept=kept,
                )
                if draft is None:
                    logger.warning("%s coordinator: no valid %s draft, staying silent", conversation_id, strategy_id)
                    return
                dropped = _dropped(draft, silenced, state.tasks, state.decisions) or _duplicate(draft, waiting)
                if dropped:
                    logger.info("%s coordinator dropped %s: %s", conversation_id, strategy_id, dropped)
                    return
                # A stated blocker does not wait for a pause, and a card that still
                # stands after people went on to something else has waited enough
                # (a voice call has no pauses): but nothing comes out on the last
                # things said.
                if strategy_id == BLOCKER and not _rests_on(draft, chat[-1]):
                    break
                if turn == SETTLE_ROUNDS and not any(_rests_on(draft, line) for line in chat[-2:]):
                    break
                if await self._pause():
                    break
                chat = await self._with_new_lines(chat)  # R14: people are talking, look again
                noticed = noticed if kept else ""  # what was put off is still what this card is about
            else:
                logger.info("%s coordinator dropped %s: R14 the group is still on it", conversation_id, strategy_id)
                return
            self._drafting = None  # from here on the draft is saved, never replaced
            proposal = await self._service().create(
                draft.kind,
                draft.payload,
                rationale=draft.rationale,
                origin_channel="group",
            )
            await self._mark_posted(store, message_count)
            self._cited.extend((e.speaker, e.text) for e in draft.payload.context.evidence)
            await self._send_proposal(proposal)
        except asyncio.CancelledError:
            logger.info("%s coordinator: %s draft replaced by a more urgent one", conversation_id, strategy_id)
            raise
        except Exception:
            # Project rule: a model or database error never breaks the chat.
            logger.exception("%s coordinator failed on %s", conversation_id, strategy_id)
        finally:
            if self._drafting == strategy_id:
                self._drafting = None

    async def _mark_posted(self, store: CoordinationStore, message_count: int) -> None:
        """R3 and R4: something unasked is about to be posted."""
        self._last_count = message_count
        self._last_at = self._clock()
        await store.save_mark("proactive", self._last_count, self._last_at)
        await store.save_mark(self._count_mark, self._last_count, self._last_at)

    async def _offer_idea(self, chat: list[ChatLine], message_count: int, noticed: str = "") -> None:
        """CS9: say one idea in the chat, or stay silent. Nothing is saved; a more urgent card replaces it (R2)."""
        conversation_id = self._conversation.conversation_id
        self._drafting = IDEA
        try:
            store = self._store()
            for _ in range(SETTLE_ROUNDS):
                idea = await self._ideas.draft(chat=chat, state=await store.load_state(), today=self._today(), noticed=noticed)
                if idea is None:
                    logger.info("%s coordinator: the group needs no idea, staying silent", conversation_id)
                    return
                if await self._pause():
                    break
                chat, noticed = await self._with_new_lines(chat), ""  # R14
            else:
                logger.info("%s coordinator: R14 the group is still on it, no idea", conversation_id)
                return
            self._drafting = None  # from here on it is posted, never replaced
            await self._mark_posted(store, message_count)
            self._last_idea = (message_count, self._clock())
            await store.save_mark(IDEA_MARK, *self._last_idea)
            await self._say(f"{idea.reason}\n\n{idea.text}")
        except asyncio.CancelledError:
            logger.info("%s coordinator: the idea was replaced or no longer wanted", conversation_id)
            raise
        except Exception:
            logger.exception("%s coordinator failed on %s", conversation_id, IDEA)
        finally:
            if self._drafting == IDEA:
                self._drafting = None

    async def _answer_open_fact(self, chat: list[ChatLine], message_count: int, noticed: str = "") -> None:
        """
        CS8: look the open fact up and say it in the chat, or stay silent. The
        whole search can be replaced by a more urgent card (R2): a member's
        stated blocker does not wait for it.
        """
        conversation_id = self._conversation.conversation_id
        self._drafting = OPEN_FACT
        try:
            store = self._store()
            state = await store.load_state()
            fact = await self._open_facts.draft(
                chat=chat,
                members=dict(self._members()),
                state=state,
                today=self._today(),
                noticed=noticed,
                documents=[text for _, text in await store.document_texts()],
            )
            if fact is None:
                logger.info("%s coordinator: no open fact to look up, staying silent", conversation_id)
                return
            key = claim_key(fact.request.question)
            if key in self._looked_up:
                logger.info("%s coordinator: this fact was already looked up", conversation_id)
                return
            self._looked_up.add(key)
            language = {"it": "Italian", "en": "English"}.get(state.language, fact.request.language)
            found = await self._researcher.recall(fact.request.question, language=language)
            if found is None:
                await self._activity("searching", "")
                try:
                    found = await self._researcher.run(
                        fact.request.question, complex_=fact.request.complex_, today=self._today(), language=language
                    )
                finally:
                    await self._activity("idle", "")
            if found.outcome is not Outcome.ANSWERED:
                logger.info("%s coordinator: open fact %s, staying silent", conversation_id, found.outcome.value)
                return
            self._drafting = None  # from here on it is posted, never replaced
            await self._mark_posted(store, message_count)
            await self._say(f"{fact.reason}\n\n{research_text(found, it=is_italian(language))}")
        except asyncio.CancelledError:
            logger.info("%s coordinator: the search was replaced by a more urgent card", conversation_id)
            raise
        except Exception:
            logger.exception("%s coordinator failed on %s", conversation_id, OPEN_FACT)
        finally:
            if self._drafting == OPEN_FACT:
                self._drafting = None


def _asks(card: Proposal) -> str:
    """What a card asks, in a few words: the writer must not ask it again (R9 has the last word)."""
    payload = card.payload
    return str(payload.get("title") or payload.get("question") or (payload.get("context") or {}).get("topic") or "").strip()


def _unasked(card: Proposal) -> bool:
    """R15: a card Cadence made on its own, not one a member asked for."""
    return card.origin_channel == "group" and (card.payload.get("context") or {}).get("strategy_id") in STRATEGY_KINDS


def _rests_on(draft: ProactiveDraft, last: ChatLine) -> bool:
    """R14: the last thing said is part of why this card exists, so nobody could answer it yet."""
    return any(e.speaker == last.speaker and e.text == last.text[:300] for e in draft.payload.context.evidence)


_SMALL = frozenset("the and for with del dei delle della degli dal per con una uno gli che non fare scrivere eseguire preparare write make prepare run".split())


def _same_task(one: str, other: str) -> bool:
    """Two titles of one piece of work: "Scrivere i test di integrazione", "Eseguire i test di integrazione"."""
    a, b = ({w for w in topic_key(text).split() if len(w) > 2 and w not in _SMALL} for text in (one, other))
    return len(a & b) >= 2 and len(a & b) / min(len(a), len(b)) >= 0.85


def _duplicate(draft: ProactiveDraft, open_cards: list[Proposal]) -> str:
    """
    R9: a card still waiting for a click, or refused today, already asks the
    same thing (same kind and topic, or for CS5/CS2 the same task). The group
    can still answer the first one; a second copy would only be noise.
    """
    hands_out = (ProposalKind.TASK_OWNER, ProposalKind.DELEGATION)
    task_id = getattr(draft.payload, "task_id", None)
    topic = topic_key(draft.payload.context.topic)
    title = topic_key(getattr(draft.payload, "title", "") or "")
    for card in open_cards:
        if card.kind in hands_out and draft.kind in hands_out and (
            (task_id is not None and card.payload.get("task_id") == task_id)
            or _same_task(card.payload.get("title") or "", draft.payload.title)
        ):
            return "R9 a card already asks who does this"
        if card.kind is not draft.kind:
            continue
        context = card.payload.get("context") or {}
        if topic_key(context.get("topic", "")) == topic:
            return "R9 an open card already asks this"
        if title and topic_key(card.payload.get("title", "") or "") == title:
            return "R9 an open card already asks this"
    return ""


def _dropped(draft: ProactiveDraft, silenced: list[str], tasks, decisions=()) -> str:
    """R6 and R7, on the finished draft. Returns why it is dropped, or ""."""
    context = draft.payload.context
    if topic_key(context.topic) in silenced:
        return "R6 topic silenced with Not now"
    if draft.kind is ProposalKind.TASK_OWNER:
        assert isinstance(draft.payload, TaskAssignmentPayload)
        title = topic_key(draft.payload.title)
        if any(t.owner_id is not None and topic_key(t.title) == title for t in tasks):
            return "R7 the plan already has this task with an owner"
    if draft.kind is ProposalKind.BLOCKER:
        assert isinstance(draft.payload, BlockerPayload)
        payload = draft.payload
        task = next((t for t in tasks if payload.task_id is not None and t.task_id == payload.task_id), None)
        if payload.certainty is BlockerCertainty.BLOCKED and task is not None and task.status is TaskStatus.BLOCKED:
            return "R7 the task is already marked blocked"
        if task is not None and payload.depends_on_task_id is not None and payload.depends_on_task_id in task.depends_on:
            return "R7 the plan already records this dependency"
        if payload.depends_on_task_id is None and known_prerequisite(
            task, payload.depends_on_title, payload.depends_on_owner_id, tasks
        ):
            return "R7 the plan already records this prerequisite"
    if draft.kind is ProposalKind.REVISIT:
        decision = next((d for d in decisions if d.decision_id == draft.payload.decision_id), None)
        if decision is None or decision.reopened_at is not None:
            return "R7 the decision is no longer closed in the log"
    return ""
