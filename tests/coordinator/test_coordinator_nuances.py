"""What code, not the model, keeps quiet: small talk after a "maybe", cards made of nothing."""

import pytest

from muca_server.cognition.coordination.plan_writer import _small_talk

NOTHING = {"task_ids": [], "action": {"kind": "none"}, "progress": {"status": "none"}}


@pytest.mark.parametrize("message,data,answer,quiet", [
    ("ok ragazzi stacco, a domani", NOTHING, "A domani, Matteo!", True),
    ("comodo sto coso", NOTHING, "Ahah, le scadenze a portata di chat tornano comode.", True),
    ("e il design document?", NOTHING, "Scade il 5 dicembre.", False),
    ("dimmi chi fa le API", {**NOTHING, "task_ids": ["t3"]}, "Le fa Bruno.", False),
    ("Cadence dimmi l'obiettivo", NOTHING, "Consegnare il prototipo.", False),
    ("sì fallo", {**NOTHING, "action": {"kind": "new_task"}}, "La card è pronta.", False),
    ("la metà", {**NOTHING, "progress": {"status": "on_track"}}, "Bene, grazie.", False),
    ("io gioco in porta", NOTHING, "E da quanto?", False),
])
def test_small_talk_after_a_maybe_is_silence(message, data, answer, quiet):
    assert _small_talk(message, data, answer) is quiet
