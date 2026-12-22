"""What code, not the model, keeps quiet: small talk after a "maybe", cards made of nothing."""

import pytest

from muca_server.cognition.coordination.models import ProjectState, Task
from muca_server.cognition.coordination.plan_writer import _may_ask_back, _small_talk

NOTHING = {"task_ids": [], "action": {"kind": "none"}, "progress": {"status": "none"}}


@pytest.mark.parametrize("message,data,answer,quiet", [
    ("ok ragazzi stacco, a domani", NOTHING, "A domani, Matteo!", True),
    ("comodo sto coso", NOTHING, "Ahah, le scadenze a portata di chat tornano comode.", True),
    ("e il design document?", NOTHING, "Scade il 5 dicembre.", False),
    ("dimmi chi fa le API", {**NOTHING, "task_ids": ["t3"]}, "Le fa Bruno.", False),
    ("Cadence dimmi l'obiettivo", NOTHING, "Consegnare il prototipo.", False),
    ("sì fallo", {**NOTHING, "action": {"kind": "new_task"}}, "La card è pronta.", False),
    ("la metà", {**NOTHING, "progress": {"status": "on_track"}}, "Bene, grazie.", False),
    ("ahah che ridere la lezione di ieri", NOTHING, "Cos'è successo di così divertente?", True),  # live, 22/12
    ("I'm so tired today, barely slept", NOTHING,
     "Barely sleeping makes for a rough day. Hope you get a chance to take it easy today, Matteo.", True),
])
def test_small_talk_after_a_maybe_is_silence(message, data, answer, quiet):
    assert _small_talk(message, data, answer) is quiet


@pytest.mark.parametrize("message,before,may", [
    ("ahah che ridere la lezione di ieri", "Cadence: Somma i contributi e moltiplica per 2,5.", False),
    ("esco con gli amici, a dopo", "Cadence: Le fa Bruno.", False),
    ("che finale ieri sera", "Cadence: Le fa Bruno.", False),
    ("io gioco in porta", "Cadence: Non gioco. Tu in che ruolo stai?", True),
    ("spostala a venerdì", "Cadence: Le fa Bruno.", True),
    ("ok assegnalo a Giulia", "Cadence: Non ha ancora un responsabile.", True),
    ("move it to Friday", "Cadence: It is due on Thursday.", True),
    ("il mockup è quasi finito", "Cadence: Le fa Bruno.", True),
])
def test_cadence_asks_back_only_when_somebody_was_talking_to_it(message, before, may):
    state = ProjectState(tasks=[Task(task_id="t1", title="Disegnare il mockup")])
    assert _may_ask_back(message, ["Matteo: chi fa le API?", before, f"Matteo: {message}"], state) is may


def test_a_question_back_is_kept_when_it_may_ask():
    assert _small_talk("spostala a venerdì", NOTHING, "Quale task intendi?", may_ask_back=True) is False
