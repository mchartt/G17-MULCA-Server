"""CS9 and R13: one idea when the group is stuck, and quiet when a member asks for it."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from muca_server import run_server
from muca_server.cognition.coordination.idea import IDEA, IdeaWriter
from muca_server.cognition.coordination.proactive import IDEA_SECONDS, ProactiveBridge, Verdict
from muca_server.cognition.coordination.proposals import ProposalService
from muca_server.cognition.coordination.quiet import QUIET_SECONDS, quiet_request
from muca_server.cognition.coordination.writer import ProposalWriter

from .conftest import FakeChatClient, FakeConversation
from .test_coordinator_language_charter import make
from .test_coordinator_m3_proactive import CS5, FakeWriter, utter
from .test_coordinator_router import command
from .test_coordinator_proposals import Clock
from .test_coordinator_web_research import TODAY

STUCK = [utter(1, "come facciamo i test?", "Ada"), utter(2, "boh non mi viene niente", "Bruno"), utter(3, "idem", "Chiara")]
GOOD = {"offer": True, "reason": "Intervengo perché i test sono fermi.", "idea": "Potreste provare con due compagni di corso su carta. Vi va?"}


def idea_bridge(store, *drafts, conversation=None, cards=()):
    clock, said = Clock(), []
    client = FakeChatClient(*drafts)

    async def say(text):
        said.append(text)

    async def send(proposal):
        said.append(proposal)

    bridge = ProactiveBridge(
        conversation or FakeConversation(), writer=FakeWriter(*cards), store=lambda: store,
        service=lambda: ProposalService(store, clock=clock), send_proposal=send, today=lambda: TODAY, clock=clock,
        ideas=IdeaWriter(ProposalWriter(client)), say=say,
    )
    return SimpleNamespace(bridge=bridge, said=said, client=client, clock=clock)


async def offer(f, count=20, strategy=IDEA, history=STUCK):
    verdict = await f.bridge.offer(strategy, history=history, message_count=count, assistant_id=0)
    await f.bridge.wait()
    return verdict


async def test_a_stuck_group_gets_one_idea_and_not_another_soon_after(store):
    f = idea_bridge(store, GOOD, GOOD)
    assert await offer(f) is Verdict.TAKEN
    assert f.said == [f"{GOOD['reason']}\n\n{GOOD['idea']}"]
    f.clock.now += IDEA_SECONDS - 60
    assert await offer(f, count=60) is Verdict.VETOED
    f.clock.now += 120
    assert await offer(f, count=60) is Verdict.TAKEN and len(f.said) == 2


@pytest.mark.parametrize("drafts", [
    [{"offer": False, "reason": "", "idea": ""}],
    [{**GOOD, "idea": "Fate i test su carta."}] * 2,  # no way to say no
    [{**GOOD, "idea": "x? " * 200}] * 2,
    [RuntimeError("down")] * 2,
])
async def test_every_doubt_about_an_idea_ends_in_silence(store, drafts):
    f = idea_bridge(store, *drafts)
    await offer(f)
    assert f.said == [] and await store.mark("proactive") is None


async def test_no_idea_in_a_private_chat(store):
    assert await offer(idea_bridge(store, conversation=FakeConversation(is_private=True))) is Verdict.VETOED


async def test_a_request_to_be_quiet_stops_everything_unasked_and_survives_a_restart(store):
    f = idea_bridge(store)
    await f.bridge.set_quiet(True)
    assert await offer(f) is Verdict.VETOED and await offer(f, strategy=CS5) is Verdict.VETOED
    assert f.bridge.busy().startswith("R13")  # check-ins and progress questions wait too
    again = idea_bridge(store, GOOD)  # the server restarted
    again.clock.now = f.clock.now + 60
    assert await offer(again) is Verdict.VETOED
    again.clock.now = f.clock.now + QUIET_SECONDS + 1
    assert await offer(again) is Verdict.TAKEN


async def test_a_member_can_let_it_speak_again(store):
    f = idea_bridge(store, GOOD)
    await f.bridge.set_quiet(True)
    await f.bridge.set_quiet(False)
    assert await offer(f) is Verdict.TAKEN


@pytest.mark.parametrize("text,wanted", [
    ("stai zitta un attimo", True), ("non intervenire per favore", True), ("basta con i consigli", True),
    ("lasciaci lavorare", True), ("parla solo se ti chiamiamo", True), ("please stop interrupting", True),
    ("be quiet for a bit", True), ("only speak... write only when we ask", True),
    ("ok puoi tornare a intervenire", False), ("you can speak again", False),
    ("non puoi intervenire", True), ("basta così per oggi", None), ("a che punto siamo?", None),
    ("perché stai zitta?", None), ("non interrompere il flusso di login quando l'utente chiude la pagina, aggiungi una task per questo", None),
    ("aggiungi una task per i messaggi di errore", None),
])
def test_what_counts_as_a_request_to_be_quiet(text, wanted):
    assert quiet_request(text) is wanted


async def test_the_router_hears_the_request(store, monkeypatch):
    router, _, _ = make(store)
    heard = []

    class Bridge:
        def __getattr__(self, name):
            async def anything(*args, **kwargs):
                heard.append((name, args))
            return anything

    router.proactive = Bridge()
    monkeypatch.setattr(router._plan, "handle", lambda message: _nothing())
    from .test_coordinator_conversational import task

    await task(store, "Survey")
    await router.route_coordinator(command("ask", 1, question="stai zitta"))
    assert ("set_quiet", (True,)) in heard


async def _nothing():
    return None


def test_the_judge_can_pick_an_idea_only_with_the_coordinator_on():
    assert IDEA in run_server.ambient_strategy_ids(True) and IDEA not in run_server.ambient_strategy_ids(False)
