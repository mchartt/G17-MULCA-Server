"""
The web research benchmark itself: the dataset keeps its shape, and the script
counts right. No model is called here; the model side is scripted.
"""

import json
import re
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import live_web_research as live  # noqa: E402
from web_research_corpus import PROJECTS, SCENARIOS  # noqa: E402


def test_sizes_splits_and_languages():
    assert Counter(s.category for s in SCENARIOS) == {
        "explicit": 30, "implicit": 30, "memory": 30, "general": 30, "proactive": 30, "silent": 30, "problem": 20,
    }
    assert Counter(s.split for s in SCENARIOS) == {"dev": 120, "validation": 40, "holdout": 40}
    assert Counter(s.lang for s in SCENARIOS) == {"it": 100, "en": 100}
    assert {s.project for s in SCENARIOS} == set(PROJECTS)


def test_every_scenario_is_labelled_before_the_run():
    assert len({s.id for s in SCENARIOS}) == len({(s.question, s.chat) for s in SCENARIOS}) == len(SCENARIOS)
    for s in SCENARIOS:
        assert s.expect and s.avoid and s.silence, s.id
        assert bool(s.question) != (s.category in live.UNASKED), s.id
        assert (s.fault == "pages") == bool(s.pages), s.id
        for pattern in (s.hosts, s.must, s.must_not):
            re.compile(pattern)
        names = {n.split()[0] for n in PROJECTS[s.project].members.values()}
        assert {line.split(":")[0].split()[0] for line in s.chat} <= names, s.id


def _client(*answers):
    """Chat Completions scripted; any Responses call is a failure of the test."""
    queue = list(answers)

    async def create(**_):
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(queue.pop(0))))])

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


def _scenario(id_):
    return next(s for s in SCENARIOS if s.id == id_)


NO_FACT = {"look_up": False, "question": "", "complex": False, "language": "", "reason": ""}


@pytest.mark.asyncio
async def test_silence_kept_and_silence_broken_are_told_apart():
    kept = await live.run_one(_client(NO_FACT), "m", _scenario("silent-01"), 1, True)
    assert not kept["searched"] and kept["problems"] == []
    fact = {"look_up": True, "question": "What does lunch cost in Milan?", "complex": False, "language": "Italian", "reason": "Intervengo perché serve."}
    broken = await live.run_one(_client(fact), "m", _scenario("silent-01"), 1, True)
    assert broken["searched"] and broken["problems"] == ["searched without need"]


@pytest.mark.asyncio
async def test_a_timeout_scenario_ends_in_an_honest_answer():
    scenario = next(s for s in SCENARIOS if s.fault == "timeout" and s.lang == "en")
    asked = {
        "answer": "", "tasks": [], "milestones": [], "decisions": [], "documents": [],
        "research": {"needed": True, "question": "Does Plotwise have a free tier?", "complex": False, "language": "English"},
    }
    row = await live.run_one(_client(asked), "m", scenario, 1, False)
    assert row["outcome"] == "failed" and "did not work" in row["text"] and row["problems"] == []


def test_the_report_counts_with_numerators(tmp_path):
    def row(id_, searched, want, **more):
        return {"id": id_, "run": 1, "category": "implicit" if want else "general", "split": "dev", "fault": "", "searched": searched,
                "want_search": want, "want_speak": True, "text": "", "question": "", "problems": [], "decide_seconds": 1.0, **more}

    head = {"split": "dev", "model": "m", "grader": "", "commit": "c", "day": "d", "decide_only": True}
    path = tmp_path / "r.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in [head, row("a", True, True), row("b", True, False), row("c", False, True), row("d", False, False)]))
    text = live.report(path)
    assert "precision 1/2 = 50.0%" in text and "recall 1/2 = 50.0%" in text and "accuracy 2/4" in text and "F1 0.500" in text
    assert "needless searches 1/2" in text


def test_language_guess():
    assert live.looks_like("Il piano gratuito permette tre file per il gruppo.") == "it"
    assert live.looks_like("The free plan is limited to three files.") == "en"
    assert live.looks_like("360") == ""
