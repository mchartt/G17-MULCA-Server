"""
Digest (digest.py): what changed on the web space's board, told in a linked
Discord or Slack channel, with no model call.
"""

from __future__ import annotations

import pytest

from muca_server.cognition.coordination.digest import MAX_LINES, changes, digest_text, run_digest, snapshot
from muca_server.cognition.coordination.models import Decision, ProjectState, Task
from muca_server.cognition.coordination.settings import CoordinatorSettings
from muca_server.protocol import AssistantTextMessage

from .conftest import drain
from .test_coordinator_links import _linked


def _state(tasks=(), decisions=()):
    return ProjectState(tasks=list(tasks), decisions=list(decisions))


def _names(member_id):
    return {1: "Ada", 2: "Bruno"}.get(member_id, "?")


def test_every_kind_of_change_is_found_and_nothing_else():
    before = snapshot(_state([
        Task(task_id="t1", title="Questionnaire", owner_id=1, due_date="2026-12-04"),
        Task(task_id="t2", title="Wireframes", owner_id=1),
        Task(task_id="t3", title="Old idea"),
        Task(task_id="t4", title="Same as before", owner_id=2, due_date="2026-12-10"),
    ]))
    after = _state(
        [
            Task(task_id="t1", title="Questionnaire", owner_id=1, due_date="2026-12-07"),
            Task(task_id="t2", title="Wireframes", owner_id=2, status="done"),
            Task(task_id="t4", title="Same as before", owner_id=2, due_date="2026-12-10"),
            Task(task_id="t5", title="Pitch video", owner_id=2, due_date="2026-12-01"),
        ],
        [Decision(decision_id="d1", question="Figma or Framer?", choice="Figma", decided_by=1, decided_at=1.0)],
    )
    kinds = [(c["kind"], c.get("title") or c.get("choice")) for c in changes(before, after)]
    assert kinds == [
        ("due", "Questionnaire"),
        ("done", "Wireframes"),  # a done task's new owner is not news
        ("added", "Pitch video"),
        ("removed", "Old idea"),
        ("decision", "Figma"),
    ]


def test_the_text_in_english_and_in_italian():
    before = snapshot(_state([Task(task_id="t1", title="Questionnaire", owner_id=1, due_date="2026-12-04")]))
    after = _state([Task(task_id="t1", title="Questionnaire", owner_id=2, due_date="2026-12-07")])
    found = changes(before, after)
    english = digest_text(found, _names, it=False)
    assert "“Questionnaire” now belongs to Bruno" in english
    assert "“Questionnaire”: deadline 7 Dec (was 4 Dec)" in english
    assert "web space" in english
    italian = digest_text(found, _names, it=True)
    assert "“Questionnaire” ora è di Bruno" in italian
    assert "scadenza 7 dic (era 4 dic)" in italian


def test_a_long_digest_stays_short():
    found = [{"kind": "added", "title": f"Task {i}", "owner": None, "due": None} for i in range(MAX_LINES + 3)]
    text = digest_text(found, _names, it=False)
    assert text.count("• ") == MAX_LINES + 1
    assert "and 3 more changes" in text


def test_the_switch_is_off_unless_set():
    assert CoordinatorSettings.from_env({}).digest_interval_seconds == 0.0
    assert CoordinatorSettings.from_env({"MUCA_COORDINATOR_DIGEST_HOURS": "24"}).digest_interval_seconds == 24 * 3600


class Clock:
    def __init__(self, at=1_000_000.0):
        self.at = at

    def __call__(self):
        return self.at


async def _look(router, clock, interval=3600.0, busy=""):
    said = []

    async def say(text):
        said.append(text)

    async def language():
        return "en"

    posted = await run_digest(
        conversation_id=router._conversation.conversation_id,
        linked=router._home() != router._conversation.conversation_id,
        store=router._store_now(),
        interval_seconds=interval,
        busy=lambda: busy,
        names=router._roster,
        language=language,
        say=say,
        clock=clock,
    )
    return posted, said


@pytest.mark.asyncio
async def test_a_change_made_on_the_web_reaches_discord_once_after_the_interval(tmp_path):
    group, web, web_q, discord, discord_q = await _linked(tmp_path)
    store = web._store_now()
    await store.add_task_by_hand("t1", "Questionnaire", 100_000_001, "2026-12-04")
    clock = Clock()

    # First look: Cadence starts watching, says nothing.
    assert await _look(discord, clock) == (False, [])

    # On the web board: the deadline moves and Bruno gets the task.
    await store.edit_task("t1", {"due_date": "2026-12-07", "owner_id": 100_000_002})

    clock.at += 1800  # not yet the interval
    assert await _look(discord, clock) == (False, [])

    clock.at += 1800
    posted, said = await _look(discord, clock)
    assert posted
    assert "“Questionnaire” now belongs to Bruno" in said[0]
    assert "deadline 7 Dec (was 4 Dec)" in said[0]

    # Told once: the next interval with no change is silent.
    clock.at += 3600
    assert await _look(discord, clock) == (False, [])


@pytest.mark.asyncio
async def test_a_busy_channel_waits_and_loses_nothing(tmp_path):
    group, web, web_q, discord, discord_q = await _linked(tmp_path)
    store = web._store_now()
    clock = Clock()
    await _look(discord, clock)
    await store.add_task_by_hand("t1", "Pitch video", None, None)
    clock.at += 3600
    assert await _look(discord, clock, busy="a card is being drafted") == (False, [])
    clock.at += 600
    posted, said = await _look(discord, clock)
    assert posted and "New task: “Pitch video”" in said[0]


@pytest.mark.asyncio
async def test_no_digest_on_the_web_or_in_an_unlinked_channel(tmp_path):
    group, web, web_q, discord, discord_q = await _linked(tmp_path)
    clock = Clock()
    for _ in range(2):
        assert await _look(web, clock) == (False, [])
        clock.at += 7200
    alone, alone_q = group.router("channel:77", {5: "Eva"})
    for _ in range(2):
        assert await _look(alone, clock) == (False, [])
        clock.at += 7200


@pytest.mark.asyncio
async def test_the_router_posts_the_digest_in_the_channel(tmp_path):
    group, web, web_q, discord, discord_q = await _linked(tmp_path)
    discord.digest_timer._interval = 1e-9  # due at every look
    assert await discord._digest() is False  # first look
    await web._store_now().add_task_by_hand("t1", "Pitch video", 9002, None)
    assert await discord._digest() is True
    posted = [m for m in await drain(discord_q) if isinstance(m, AssistantTextMessage)]
    assert posted and "New task: “Pitch video” (Dario)" in posted[-1].text
