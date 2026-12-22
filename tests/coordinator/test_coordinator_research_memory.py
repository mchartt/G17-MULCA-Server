"""A web answer already verified is given again, for nothing, as long as it can be trusted."""

from __future__ import annotations

from datetime import date

import pytest

from muca_server.cognition.coordination.research_memory import ResearchMemory, key_of
from muca_server.cognition.coordination.web_research import (
    Outcome,
    WebResearcher,
    asks_to_search_again,
    research_text,
)

from .test_coordinator_web_research import TODAY, ScriptedSearch, found

FIGMA = "How many editors can a Figma free plan have?"


class Clock:
    now = 1_766_400_000.0  # 2025-12-22

    def __call__(self) -> float:
        return self.now


def researcher(tmp_path, *rounds, clock=None):
    search = ScriptedSearch(*rounds)
    return WebResearcher(search, memory=ResearchMemory(tmp_path, clock=clock or Clock())), search


async def ask(web, question=FIGMA, language="English"):
    known = await web.recall(question, language=language)
    return known or await web.run(question, today=TODAY, language=language)


async def test_the_same_question_is_searched_once_even_after_a_restart(tmp_path):
    web, search = researcher(tmp_path, found())
    first = await ask(web)
    again, no_search = researcher(tmp_path)
    second = await ask(again, "how many editors can have a figma FREE plan")
    assert (second.text, second.sources) == (first.text, first.sources)
    assert second.outcome is Outcome.ANSWERED and second.checked == date(2025, 12, 22)
    assert second.searches == 0 and "Checked on 22 Dec." in research_text(second, it=False)
    assert "Checked" not in research_text(first, it=False)


@pytest.mark.parametrize("other,language", [
    ("How many editors can a Miro free plan have?", "English"),
    ("How many editors can a Figma paid plan have?", "English"),
    (FIGMA, "Italian"),
])
async def test_a_question_one_word_apart_is_another_question(tmp_path, other, language):
    web, _ = researcher(tmp_path, found())
    await ask(web)
    assert await web.recall(other, language=language) is None


def test_numbers_and_denials_count():
    assert key_of("Is Figma free for 3 editors?", "en") != key_of("Is Figma free for 5 editors?", "en")
    assert key_of("Quali musei non sono aperti lunedì?", "it") != key_of("Quali musei sono aperti lunedì?", "it")
    assert key_of("what is it?", "en") == ""


async def test_what_moves_is_kept_for_a_day_the_rest_for_a_week(tmp_path):
    clock = Clock()
    web, _ = researcher(tmp_path, found(), found(), clock=clock)
    await ask(web)
    await ask(web, "What is the current price of Figma?")
    clock.now += 2 * 24 * 3600
    assert await web.recall(FIGMA, language="English") is not None
    assert await web.recall("What is the current price of Figma?", language="English") is None
    clock.now += 6 * 24 * 3600
    assert await web.recall(FIGMA, language="English") is None


async def test_an_incomplete_answer_is_not_kept(tmp_path):
    web, _ = researcher(tmp_path, found(enough=False, missing="the date"))
    assert (await ask(web)).outcome is Outcome.PARTIAL
    assert await web.recall(FIGMA, language="English") is None


async def test_a_broken_file_only_means_a_search(tmp_path):
    (tmp_path / "web_answers.db").write_text("not a database, and long enough to be refused as one" * 20)
    web, _ = researcher(tmp_path, found())
    assert (await ask(web)).outcome is Outcome.ANSWERED


@pytest.mark.parametrize("text,again", [
    ("ricontrolla sul web", True), ("is it still valid?", True), ("cerca di nuovo", True),
    ("quanti editor ha Figma gratis?", False), ("how long is the free trial?", False),
])
def test_checking_again_is_a_new_search(text, again):
    assert asks_to_search_again(text) is again
