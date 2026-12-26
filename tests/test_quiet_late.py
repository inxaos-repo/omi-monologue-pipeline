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


# --- a real request the server doesn't recognise as one: never told to end in silence
REAL = ["It's too dark in here.", "I need a reminder for the dentist tomorrow.", "The music is way too loud.", "I'm cold.", "It's freezing in the loft.", "I can't see anything.", "The garage door is still open.",
        "I'd like some jazz.", "We're out of milk.", "I forgot what I had planned for today.", "I want to know the score of the game.", "Someone is at the door.", "My phone is missing.", "Too dark here.", "The plan needs one more step."]


@pytest.mark.parametrize("text", REAL)
@pytest.mark.parametrize("dev", [PE, PINE])
def test_a_real_sentence_is_handled_or_asked_about(q, text, dev):
    p = responder.OpenClawAnswer.__new__(responder.OpenClawAnswer).one_prompt(text, "", dev)
    if "(nothing)" in p: assert "Only if it is clearly noise" in p and "handle it as usual; if unsure, ask him in one short question" in p and "Never end without speaking" in p


@pytest.mark.parametrize("text", ["I'm cold.", "Too dark here."])
def test_a_few_words_and_a_slow_answer(q, text):
    """Not known as a request, so the speaker waits only a moment; what the agent says then is still said."""
    r = ask(q, text); assert q.asked == [text] and r["text"] == ""; tell(q, "Shall I turn on the lamp?", r); assert until(lambda: q.ann) and q.ann == [("assist_satellite.l", "Shall I turn on the lamp?")] and q.tg == []


# --- the late answer when he has really asked something else at the phone meanwhile, and got it answered there
def told(q):
    return [m for m in q.tg if A in m]  # the phone's own request has a message of its own here


def at_the_phone(q, text="Add creamer to my Todoist shopping list.", a="Creamer is on your shopping list."):
    phone(q, text, near=None); speak.enqueue(OMI, a, source="api"); assert a in str(queued())


@pytest.mark.parametrize("when", ["during the turn", "after it"])
def test_the_late_answer_after_a_real_request_at_the_phone(q, when):
    t = threading.Timer(0.2, at_the_phone, (q,))
    if when == "during the turn": t.start()
    r = ask(q, SLOW); assert r["late"] and r["text"] == ("" if when == "during the turn" else room.LATE_ONE)
    if when == "after it": at_the_phone(q)
    else: t.join(5)
    tell(q, A, r); assert until(lambda: q.ann); time.sleep(0.2); assert q.ann == [("assist_satellite.l", A)] and told(q) == [] and A not in str(queued())  # once, where he asked


@pytest.mark.parametrize("why", ["at night", "the speaker is busy"])
def test_or_in_telegram_when_it_cannot_be_said_there(q, monkeypatch, why):
    """Never nowhere."""
    from omi_pipeline import outreach
    r = ask(q, SLOW); at_the_phone(q)
    if why == "at night": monkeypatch.setattr(outreach, "quiet_hours", lambda *a: True)
    else: room._turns[PE] = {**room._turns[PE], "id": "next", "open": True}
    tell(q, A, r); assert until(lambda: told(q)); time.sleep(0.2); assert len(told(q)) == 1 and q.ann == []


def test_or_as_text_when_silent_mode_came_on(q, monkeypatch):
    """The agent gets it back and writes it as its reply, which the gateway takes to Telegram: as with every answer in silent mode."""
    from omi_pipeline import mode
    r = ask(q, SLOW); at_the_phone(q); monkeypatch.setattr(mode, "speech_allowed", lambda *a: False)
    code, x = tell(q, A, r); assert code == 200 and x["suppressed"] and "Write the answer in your final reply (not NO_REPLY)" in x["message"] and q.ann == []
