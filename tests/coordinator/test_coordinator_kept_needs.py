"""
A need the group states while no card can come (R2, R3, R4) is asked later, not lost.

Live, 22/12: "the poster has nobody", said ten seconds after a card on the
sources, never got its own.
"""

from __future__ import annotations

import asyncio

import pytest

from muca_server.cognition.coordination import proactive
from muca_server.cognition.coordination.models import Evidence, ProposalKind
from muca_server.cognition.coordination.proactive import KEPT_SECONDS, STATED_SECONDS_BETWEEN, Verdict
from muca_server.cognition.coordination.proactive_writer import ProactiveDraft

from .m3_fixtures import task_payload
from .test_coordinator_m3_proactive import CS2, CS5, FakeWriter, deleg_draft, make_bridge, utter

CS7 = "cs7_blockers_dependencies"
SOURCES = [utter(1, "the sources have nobody", "Ada", 1000)]
POSTER = [*SOURCES, utter(2, "the poster has nobody either", "Bruno", 2000)]


@pytest.fixture(autouse=True)
def quick_checks(monkeypatch):
    monkeypatch.setattr(proactive, "KEPT_CHECK_SECONDS", 0.01)


def owner_draft(title, line, speaker="Ada"):
    payload = task_payload()
    context = payload.context.model_copy(update={"topic": title, "evidence": [Evidence(speaker=speaker, text=line, at_ms=1000)]})
    return ProactiveDraft(ProposalKind.TASK_OWNER, payload.model_copy(update={"title": title, "context": context}), "Stepping in because nobody has it.")


async def after_a_card(store, *later):
    """A bridge whose card on the sources has just come, and the poster's need just stopped by R4."""
    writer = FakeWriter(owner_draft("Find sources", "the sources have nobody"), *later)
    bridge, sent, clock = make_bridge(store, writer)
    assert await bridge.offer(CS5, history=SOURCES, message_count=10, assistant_id=0) is Verdict.TAKEN
    await bridge.wait()
    bridge.heard(2, "Bruno", "the poster has nobody either", 2000)
    assert await bridge.offer(CS5, history=POSTER, message_count=14, assistant_id=0, reason="nobody has the poster") is Verdict.VETOED
    await asyncio.sleep(0.05)
    assert len(sent) == 1
    return bridge, sent, clock, writer


async def test_a_need_said_right_after_a_card_gets_its_own_when_the_pause_is_over(store):
    bridge, sent, clock, writer = await after_a_card(store, owner_draft("Design the poster", "the poster has nobody either", "Bruno"))
    bridge.heard(1, "Ada", "ok, the order of the slides now", 3000)
    clock.now += STATED_SECONDS_BETWEEN + 1
    await asyncio.sleep(0.1)
    assert [card.payload["title"] for card in sent] == ["Find sources", "Design the poster"]
    # The writer knows what it is about, that it was put off, what is already asked and what was said since.
    call = writer.calls[1]
    assert call["noticed"] == "nobody has the poster" and call["kept"] is True and call["asked"] == ["Find sources"]
    assert [line.text for line in call["chat"]] == ["the sources have nobody", "the poster has nobody either", "ok, the order of the slides now"]


async def test_a_need_somebody_took_meanwhile_gets_no_card(store):
    bridge, sent, clock, writer = await after_a_card(store, None)  # the writer reads "I'll do it": nothing to draft
    bridge.heard(1, "Ada", "I'll do the poster", 3000)
    clock.now += STATED_SECONDS_BETWEEN + 1
    await asyncio.sleep(0.1)
    assert len(sent) == 1 and writer.calls[1]["chat"][-1].text == "I'll do the poster"


@pytest.mark.parametrize("why", ["late", "quiet"])
async def test_a_need_is_let_go_when_it_is_old_or_the_group_wants_quiet(store, why):
    bridge, sent, clock, writer = await after_a_card(store)
    if why == "quiet":
        await bridge.set_quiet(True)
        clock.now += STATED_SECONDS_BETWEEN + 1
    else:
        clock.now += KEPT_SECONDS + 1
    await asyncio.sleep(0.1)
    assert len(sent) == 1 and len(writer.calls) == 1 and bridge._keeper.done()


async def test_the_same_need_said_again_while_its_card_is_written_is_not_asked_twice(store):
    gate = asyncio.Event()

    class Slow(FakeWriter):
        async def draft(self, *args, **kwargs):
            await gate.wait()
            return await super().draft(*args, **kwargs)

    writer = Slow(owner_draft("Design the poster", "the poster has nobody either", "Bruno"))
    bridge, sent, clock = make_bridge(store, writer)
    assert await bridge.offer(CS5, history=SOURCES, message_count=10, assistant_id=0) is Verdict.TAKEN
    assert await bridge.offer(CS5, history=POSTER, message_count=11, assistant_id=0) is Verdict.VETOED
    gate.set()
    await bridge.wait()
    clock.now += STATED_SECONDS_BETWEEN + 1
    await asyncio.sleep(0.1)
    assert len(sent) == 1 and len(writer.calls) == 1


async def test_a_need_replaced_by_a_blocker_comes_after_it(store):
    first = asyncio.Event()

    class Slow(FakeWriter):
        async def draft(self, strategy_id, **kwargs):
            if not first.is_set():
                first.set()
                await asyncio.sleep(30)
            return await super().draft(strategy_id, **kwargs)

    writer = Slow(None, owner_draft("Design the poster", "the poster has nobody either", "Bruno"))
    bridge, sent, _ = make_bridge(store, writer)
    assert await bridge.offer(CS5, history=POSTER, message_count=10, assistant_id=0) is Verdict.TAKEN
    await first.wait()
    assert await bridge.offer(CS7, history=[*POSTER, utter(1, "I'm stuck")], message_count=11, assistant_id=0) is Verdict.TAKEN
    await asyncio.sleep(0.1)
    assert [call["strategy_id"] for call in writer.calls] == [CS7, CS5]  # no blocker after all: the need at once
    assert [card.payload["title"] for card in sent] == ["Design the poster"]


async def test_a_card_cadence_thinks_of_by_itself_is_not_put_off(store):
    bridge, sent, clock = make_bridge(store, FakeWriter(deleg_draft("a")))
    assert await bridge.offer(CS2, history=SOURCES, message_count=10, assistant_id=0) is Verdict.TAKEN
    await bridge.wait()
    assert await bridge.offer(CS2, history=POSTER, message_count=12, assistant_id=0) is Verdict.VETOED
    assert bridge._kept == [] and bridge._keeper is None
