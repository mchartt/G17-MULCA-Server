"""R14, R15 and the wider R9: people answer first, and nothing is asked twice."""

from __future__ import annotations

import asyncio

from muca_server.cognition.coordination.models import Evidence, ProposalKind
from muca_server.cognition.coordination.proactive import Verdict, _same_task

from .test_coordinator_m3_proactive import CS2, CS5, FakeWriter, deleg_draft, make_bridge, utter

HISTORY = [utter(1, "we need someone for the slides", "Ada", 1000)]


def resting_on(text, speaker="Ada", topic="Slides"):
    draft = deleg_draft(topic)
    context = draft.payload.context.model_copy(update={"evidence": [Evidence(speaker=speaker, text=text, at_ms=1000)]})
    return type(draft)(draft.kind, draft.payload.model_copy(update={"context": context}), draft.rationale)


async def start(bridge, history=HISTORY, count=20, strategy=CS2):
    assert await bridge.offer(strategy, history=history, message_count=count, assistant_id=0) is Verdict.TAKEN
    await asyncio.sleep(0.05)


async def test_a_card_waits_for_people_and_comes_in_the_pause(store):
    bridge, sent, _ = make_bridge(store, FakeWriter(resting_on("we need someone for the slides")))
    bridge._settle_seconds = 0.2
    await start(bridge)
    assert sent == []  # just said: the group answers first
    await bridge.wait()
    assert len(sent) == 1


async def test_the_time_spent_writing_the_card_counts_in_the_pause(store):
    class SlowWriter(FakeWriter):
        async def draft(self, *args, **kwargs):
            await asyncio.sleep(0.4)
            return await super().draft(*args, **kwargs)

    bridge, sent, _ = make_bridge(store, SlowWriter(resting_on("we need someone for the slides")))
    bridge._settle_seconds = 0.4
    begun = asyncio.get_running_loop().time()
    await start(bridge)
    await bridge.wait()
    assert len(sent) == 1
    assert asyncio.get_running_loop().time() - begun < 0.7  # not 0.8: the two run together


async def test_somebody_takes_it_meanwhile_and_no_card_comes(store):
    writer = FakeWriter(resting_on("we need someone for the slides"), None)
    bridge, sent, _ = make_bridge(store, writer)
    bridge._settle_seconds = 5
    await start(bridge)
    bridge.heard(2, "Bruno", "I'll do them", 2000)
    await asyncio.wait_for(bridge.wait(), 1)
    assert sent == []
    assert [line.text for line in writer.calls[1]["chat"]] == ["we need someone for the slides", "I'll do them"]


async def test_the_chat_moves_on_and_the_need_is_still_there(store):
    draft = resting_on("we need someone for the slides")
    bridge, sent, _ = make_bridge(store, FakeWriter(draft, draft, draft))
    bridge._settle_seconds = 5
    await start(bridge)
    for n, text in enumerate(["did you see the match?", "yes!"], start=2):
        bridge.heard(n, "Bruno", text, n * 1000)
        await asyncio.sleep(0.05)
    await asyncio.wait_for(bridge.wait(), 1)
    assert len(sent) == 1


async def test_a_group_that_keeps_talking_about_it_is_left_alone(store):
    lines = ["we need someone for the slides", "who?", "hm", "maybe Chiara"]
    bridge, sent, _ = make_bridge(store, FakeWriter(*(resting_on(t, s) for t, s in zip(lines, ["Ada", "Bruno", "Ada", "Bruno"]))))
    bridge._settle_seconds = 5
    await start(bridge)
    for n, (who, name) in enumerate([(2, "Bruno"), (1, "Ada"), (2, "Bruno")], start=1):
        bridge.heard(who, name, lines[n], 1000 + n)
        await asyncio.sleep(0.05)
    await asyncio.wait_for(bridge.wait(), 1)
    assert sent == []


async def test_two_cards_without_an_answer_and_cadence_stops_asking(store):
    bridge, sent, clock = make_bridge(store, FakeWriter(deleg_draft("Fonts"), deleg_draft("Printing the poster"), deleg_draft("Booking a room")))
    for count in (20, 40, 60):
        await start(bridge, count=count)
        await bridge.wait()
        clock.now += 600
    assert len(sent) == 2


async def test_a_refused_card_does_not_come_back_the_same_day(store):
    bridge, sent, clock = make_bridge(store, FakeWriter(deleg_draft("Fonts"), deleg_draft("Fonts")))
    await start(bridge)
    await bridge.wait()
    await bridge._service().respond(sent[0].proposal_id, member_id=1, action="reject", participants=bridge._members())
    clock.now += 3600
    await start(bridge, count=60)
    await bridge.wait()
    assert len(sent) == 1


def test_the_same_work_in_other_words():
    assert _same_task("Scrivere i test di integrazione", "Eseguire i test di integrazione")
    assert _same_task("Trovare partecipanti per i test di usabilità", "Trovare almeno cinque partecipanti per i test di usabilità")
    assert not _same_task("Write the integration tests", "Write the design document")
    assert not _same_task("Slide", "Slide della review")
    assert ProposalKind.TASK_OWNER is not ProposalKind.DELEGATION and CS5 != CS2
