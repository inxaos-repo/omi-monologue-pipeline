"""2026-12-26 06:12: the living room speaker woke for nothing, the transcriber made "I'll see you next time." of it, voice Bob ended without a word, and 20 s later the
speaker said "Still working on it" over the phone's answer to something else. Over HTTP; the agent is a stand-in that says what it is told, when it is told."""
import json
import threading
import time

import pytest

from omi_pipeline import ledger, responder, room, speak, turns, where
from test_paused_there import OMI, PE, PINE, h, phone, queued, until  # noqa: F401
from test_room import env, post, srv  # noqa: F401

SLOW, A = "What does the plan for the workshop cost?", "It costs 90 dollars."


@pytest.fixture
def q(h, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OMI_ROOM_WAIT_S", "0.8"); monkeypatch.setenv("OMI_ROOM_DOUBT_S", "0.4"); h.music = "paused"; h.push(); h.asked = []
    yield h


class Agent:
    """The live one: it only takes the question; what it says comes through /v1/speak, or never."""
    name = "openclaw"

    def __init__(self, h): self.h = h

    def answer(self, question, *a, **k): self.h.asked.append(question); return None


def ask(q, text, dev=PE):
    room._woke[dev] = time.time() - 1; r = room.run(dev, text, be=Agent(q)); return r


def tell(q, text, r, dev=PE):
    return post(f"{q.url}/v1/speak?device={dev}-t{r['turn_id']}", {"text": text})


@pytest.mark.parametrize("text", ["I'll see you next time.", "We'll see you next time.", "And I'll see you next time.", "We will see you in the next video!"])
def test_an_invented_goodbye_is_noise(q, text):
    r = ask(q, text); assert r["text"] == "" and q.asked == [] and not r["late"]


@pytest.mark.parametrize("text", ["I'll see you next week.", "See you soon.", "Good night.", "Remind me that I'll see you next time.", "What time will I see you next time?", "We'll see you next time, turn off the lights.",
                                  "Tell Sarah I'll see you next time.", "Yes!", "Cheers.", "Next time, remind me.", "See you next time I ask, okay?"])
def test_nothing_else_is(text):
    assert not ledger.noise(text)


@pytest.mark.parametrize("on_the_phone", [False, True])
def test_the_late_line_and_a_newer_request(q, on_the_phone):
    """Without one it is said as before; with one it would talk over the phone."""
    if on_the_phone: threading.Timer(0.3, where.went_on, (OMI,)).start()
    r = ask(q, SLOW); assert r["late"] and r["text"] == ("" if on_the_phone else room.LATE_ONE)


def test_a_request_from_before_does_not_count(q):
    where.went_on(OMI); time.sleep(0.05); assert ask(q, SLOW)["text"] == room.LATE_ONE


@pytest.mark.parametrize("on_the_phone", [False, True])
def test_the_answer_itself_is_never_lost(q, on_the_phone):
    if on_the_phone: threading.Timer(0.3, where.went_on, (OMI,)).start()
    r = ask(q, SLOW); tell(q, A, r); assert until(lambda: q.ann) and q.ann == [("assist_satellite.l", A)] and q.tg == []


def test_a_real_newer_request_through_the_responder(q):
    """The creamer: asked at the phone while the room's turn is open."""
    t = threading.Timer(0.2, phone, (q, "Add creamer to my Todoist shopping list."), {"near": None}); t.start(); r = ask(q, SLOW); t.join(5); assert r["late"] and r["text"] == ""


def test_nothing_was_asked_closes_the_turn(q):
    threading.Timer(0.2, lambda: tell(q, "(nothing)", {"turn_id": room._turns[PE]["id"]})).start(); t = time.time(); r = ask(q, "The only words that you know are the same.")
    assert r["text"] == "" and not r["late"] and r["kind"] == "nothing" and time.time() - t < 0.6 and q.ann == [] and q.tg == []


@pytest.mark.parametrize("text", ["(nothing)", "(Nothing).", " (nothing) "])
def test_too_late_it_is_not_read_out(q, text):
    r = ask(q, SLOW); assert r["late"]; tell(q, text, r); time.sleep(0.3); assert q.ann == [] and q.tg == [] and turns.open_turn(PE) is None


def test_it_does_not_close_the_next_turn(q):
    r = ask(q, SLOW); done = []; th = threading.Thread(target=lambda: done.append(ask(q, "When does the concert in Portland start?"))); th.start(); time.sleep(0.2)
    tell(q, "(nothing)", r); time.sleep(0.05); assert turns.open_turn(PE); tell(q, "At eight.", {"turn_id": room._turns[PE]["id"]}); th.join(5); assert done[0]["text"] == "At eight."


@pytest.mark.parametrize("text,dev,told", [("The only words that you know are the same.", PE, True), ("We'll show them up to down the stairs.", PE, True), ("Cheers.", PINE, True), (SLOW, PE, False), ("Add milk to the list.", PE, False),
                                           ("The only words that you know are the same.", OMI, False)])
def test_the_agent_is_told_how_to_end(q, text, dev, told):
    p = responder.OpenClawAnswer.__new__(responder.OpenClawAnswer).one_prompt(text, "", dev); assert ("speak exactly: (nothing)" in p) is told and ("Never end without speaking" in p) is told
