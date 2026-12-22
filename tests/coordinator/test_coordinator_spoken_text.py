"""What was said in the call is corrected before Cadence reads it, never late and never with another meaning."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from muca_server.cognition.coordination.settings import CoordinatorSettings
from muca_server.cognition.coordination.spoken_text import SpokenText, refused
from muca_server.protocol import CoordinatorMirrorMessage

from .conftest import drain
from .test_coordinator_links import DISCORD, of_type
from .test_coordinator_voice import linked

HEARD = "io entro venerdì finisco il rasta e poi lo mando"
MEANT = "Io entro venerdì finisco il RASD e poi lo mando."


class Corrector:
    """A fake client: answers each line from a table, after a delay."""

    def __init__(self, answers: dict[str, str], delay: float = 0.0) -> None:
        self.answers, self.delay, self.asked = answers, delay, []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, *, messages, **options):
        self.asked.append((messages[1]["content"], options))
        await asyncio.sleep(self.delay)
        line = messages[1]["content"].rsplit("\n", 1)[-1]
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content=self.answers.get(line, line)))])


async def nothing():
    return ["RASD"], []


async def test_a_line_is_corrected_with_the_groups_own_words():
    client = Corrector({HEARD: MEANT})
    spoken = SpokenText(client, model="gpt-6-luna")
    assert await spoken.start(HEARD, names=["Ada"], context=nothing) == MEANT
    assert await spoken.written(HEARD) == MEANT
    assert await spoken.written("a typed line, never said") == "a typed line, never said"
    asked, options = client.asked[0]
    assert "Ada; RASD" in asked and options["reasoning_effort"] == "none"


async def test_past_the_limit_the_line_stays_as_heard():
    spoken = SpokenText(Corrector({HEARD: MEANT}, delay=5), model="gpt-6-luna", limit=0.05)
    started = time.monotonic()
    assert await spoken.start(HEARD, names=[], context=nothing) == HEARD
    assert time.monotonic() - started < 0.5


async def test_a_failure_or_a_short_line_keeps_the_words():
    broken = SpokenText(SimpleNamespace(), model="gpt-6-luna")
    assert await broken.start(HEARD, names=[], context=nothing) == HEARD
    client = Corrector({})
    assert await SpokenText(client, model="m").start("ok va bene", names=[], context=nothing) == "ok va bene"
    assert client.asked == []


@pytest.mark.parametrize("raw,fixed,ok", [
    (HEARD, MEANT, True),
    ("lo finisco entro martedì prossimo", "Lo finisco entro mercoledì prossimo.", False),
    ("ne servono tre per il test", "Ne servono 3 per il test.", True),
    ("ne servono tre per il test", "Ne servono 13 per il test.", False),
    ("io non lo faccio il report", "Io lo faccio il report.", False),
    ("i don't think we need that", "I don't think we need that.", True),
    ("lo mando a matthias domani sera", "Lo mando a Matías domani sera.", True),
    ("lo mando al prof domani sera", "Lo mando a Matías domani sera.", False),
    ("allora vediamo come va la demo", "Il gruppo discute lo stato della demo e i prossimi passi da compiere.", False),
    ("allora vediamo come va la demo", "", False),
])
def test_a_correction_never_changes_the_meaning(raw, fixed, ok):
    assert (refused(raw, fixed, ["Matías Rossi"]) == "") is ok


async def test_the_call_does_not_wait_and_the_lines_keep_their_order(tmp_path):
    _, _, web_q, discord, _ = await linked(tmp_path)
    second = "e io faccio le slide per la revio"
    client = Corrector({HEARD: MEANT, second: "E io faccio le slide per la review."}, delay=0.2)
    discord._spoken = SpokenText(client, model="gpt-6-luna")
    started = time.monotonic()
    await discord._on_voice(9001, "Chiara", HEARD, 0)
    await discord._on_voice(9002, "Dario", second, 0)
    await discord._on_voice(9001, "Chiara", "ok", 0)  # not corrected, still written last
    assert time.monotonic() - started < 0.15

    # A reader waits for the lines being corrected, and gets them as meant.
    lines = await discord._recent_chat()
    assert [line.split(": ", 1)[1] for line in lines if "(voice)" in line] == [MEANT, "E io faccio le slide per la review.", "ok"]
    shown = of_type(await drain(web_q), CoordinatorMirrorMessage)
    assert [m.text for m in shown] == [MEANT, "E io faccio le slide per la review.", "ok"]
    assert (await discord._catchup.recent_lines(DISCORD))[0].endswith(MEANT)


async def test_a_reader_in_a_hurry_gets_the_line_as_heard_and_misses_nothing(tmp_path, monkeypatch):
    _, _, _, discord, _ = await linked(tmp_path)
    monkeypatch.setattr("muca_server.cognition.coordination.router.WAIT_SECONDS", 0.1)
    discord._spoken = SpokenText(Corrector({HEARD: MEANT}, delay=30), model="gpt-6-luna", limit=20)
    await discord._on_voice(9001, "Chiara", HEARD, 0)
    started = time.monotonic()
    lines = await discord._recent_chat()
    assert time.monotonic() - started < 0.5
    assert any(line.endswith(HEARD) for line in lines)
    discord._spoken.close()


def test_the_model_is_the_small_one_the_server_already_names():
    on = {"MUCA_COORDINATOR_ENABLED": "true"}
    assert CoordinatorSettings.from_env(on).spoken_model == ""
    assert CoordinatorSettings.from_env({**on, "MUCA_SUMMARY_MODEL": "gpt-6-luna"}).spoken_model == "gpt-6-luna"
    assert CoordinatorSettings.from_env({**on, "MUCA_SUMMARY_MODEL": "x", "MUCA_COORDINATOR_SPOKEN_MODEL": "off"}).spoken_model == ""
