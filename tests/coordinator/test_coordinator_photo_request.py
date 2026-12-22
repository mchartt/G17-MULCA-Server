"""A photo shared without calling Cadence: judged from the words, never from the picture."""

from __future__ import annotations

from muca_server.cognition.coordination.photo_request import look_request
from muca_server.protocol import CoordinatorNoticeMessage

from .conftest import drain
from .test_coordinator_conversational import task
from .test_coordinator_language_charter import make
from .test_coordinator_router import command, of_type


async def look(router, queue, said="cosa c'è scritto?", **args):
    await router.route_coordinator(command("look", 1, said=said, photos=["board.jpg"], **args))
    await router.wait_for_background()
    return of_type(await drain(queue), CoordinatorNoticeMessage)[-1]


async def test_the_model_says_whether_the_photo_is_for_cadence(store):
    await task(store, "Survey")
    router, queue, client = make(store, {"look": True}, {"look": False})
    notice = await look(router, queue, after_cadence=True)
    assert notice.look is True and notice.ok and notice.text == ""
    asked = client.calls[0]["messages"][-1]["content"]
    assert isinstance(asked, str) and "cosa c'è scritto?" in asked and "board.jpg" in asked  # words only, no picture
    assert (await look(router, queue, "noi in laboratorio")).look is False
    assert (await store.load_state()).documents == []


async def test_a_failed_call_is_a_no(store):
    await task(store, "Survey")
    router, queue, _ = make(store, RuntimeError("down"))
    assert (await look(router, queue)).look is False


def test_the_request_says_when_the_photo_came():
    now = look_request({"said": "e questa?", "photos": ["a.png"]}, sender="Ada", members=["Ada", "Bruno"], chat=[])
    before = look_request({"said": "", "photos": "x", "earlier": True}, sender="Ada", members=[], chat=["Ada: ciao"])
    assert "with this message" in now and "Writing now: Ada" in now and "just answered" not in now
    assert "a little before" in before and "(no words: only the photo)" in before and "Ada: ciao" in before
