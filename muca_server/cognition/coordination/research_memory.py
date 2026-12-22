"""
ResearchMemory: web answers already verified, given again instead of paid again.

A search costs about 7 cents and 5 to 20 seconds, nearly all of it the model
reading pages; an answer found here costs nothing and is immediate. An index of
the exact kind, on purpose: the same words in any order, the same numbers and
the same language. "Free plan of Figma" and "free plan of Miro" are one word
apart, so nothing looser can be trusted with a fact. Only complete answers are
kept, for a week, or a day when the question is about something that moves.

One file for the server: a question for the web never carries anything about a
group (web_research.private_reason), and no group is told who asked before.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path

import aiosqlite

from .web_research import Outcome, Research, WebSource

logger = logging.getLogger(__name__)

FILE = "web_answers.db"
KEEP_SECONDS = 7 * 24 * 3600
KEEP_MOVING_SECONDS = 24 * 3600
MAX_ANSWERS = 2000

_MOVING = re.compile(
    r"\b(?:today|now|current(?:ly)?|latest|newest|price|prices|pricing|costs?|status|outage|weather|"
    r"oggi|adesso|ora|attual[ei]|attualmente|ultim[aeio]|prezz[io]|costa|costi|stato|sciopero|meteo)\b",
    re.IGNORECASE,
)
# Words that carry no part of the question. "not" and "non" do: they are not here.
_EMPTY = frozenset(
    "a an the of for to in on at is are was were be do does did can could will would it its this that there and or with by from as "
    "what which how much many when where who il lo la i gli le l un uno una di del dello della dei degli delle da dal dalla in nel nella "
    "a al alla ai per con su sul sulla è e o che chi cosa come quanto quanta quanti quante quando dove quale quali si sono ha hanno".split()
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS web_answer (
    question TEXT PRIMARY KEY,
    answer TEXT NOT NULL,
    found_at REAL NOT NULL,
    until REAL NOT NULL
)
"""


def key_of(question: str, language: str) -> str:
    """The words of a question that matter, in one order: its place in the index."""
    words = set(re.findall(r"\d+(?:[.,]\d+)*|[^\W\d_]+", question.casefold())) - _EMPTY
    return f"{language.strip().lower()[:2]}|{' '.join(sorted(words))}" if len(words) >= 2 else ""


class ResearchMemory:
    """Never raises: without its file, every question is simply searched."""

    def __init__(self, db_dir: str | Path, *, clock: Callable[[], float] = time.time) -> None:
        self._path = Path(db_dir) / FILE
        self._clock = clock

    async def recall(self, question: str, language: str) -> Research | None:
        key = key_of(question, language)
        if not key:
            return None
        try:
            async with aiosqlite.connect(self._path) as db:
                await db.execute(_SCHEMA)
                cursor = await db.execute(
                    "SELECT answer, found_at FROM web_answer WHERE question = ? AND until > ?", (key, self._clock())
                )
                row = await cursor.fetchone()
            if row is None:
                return None
            saved = json.loads(row[0])
            return Research(
                Outcome.ANSWERED,
                saved["text"],
                tuple(WebSource(**source) for source in saved["sources"]),
                checked=_day(row[1]),
            )
        except Exception:
            logger.warning("The web answers already found could not be read", exc_info=True)
            return None

    async def keep(self, question: str, language: str, found: Research) -> None:
        key = key_of(question, language)
        if not key or found.outcome is not Outcome.ANSWERED:
            return
        now = self._clock()
        until = now + (KEEP_MOVING_SECONDS if _MOVING.search(question) else KEEP_SECONDS)
        answer = json.dumps({"text": found.text, "sources": [asdict(source) for source in found.sources]}, ensure_ascii=False)
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            async with aiosqlite.connect(self._path) as db:
                await db.execute(_SCHEMA)
                await db.execute("INSERT OR REPLACE INTO web_answer VALUES (?, ?, ?, ?)", (key, answer, now, until))
                await db.execute("DELETE FROM web_answer WHERE until <= ?", (now,))
                await db.execute(
                    "DELETE FROM web_answer WHERE question NOT IN (SELECT question FROM web_answer ORDER BY found_at DESC LIMIT ?)",
                    (MAX_ANSWERS,),
                )
                await db.commit()
        except Exception:
            logger.warning("A web answer could not be kept", exc_info=True)


def _day(at: float) -> date:
    return datetime.fromtimestamp(at, tz=timezone.utc).date()
