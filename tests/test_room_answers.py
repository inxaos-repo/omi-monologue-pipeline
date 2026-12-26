"""2026-12-25 13:54 in the Loft: "Hey Bob, what time is it?" at the PineVoice, with the phone in his pocket. The PineVoice listened for 15 s, the phone answered, and
the second time the PineVoice took the phone's answer for a question. Times as recorded, W = its wake. One answer, from the speaker he stands at."""
import time

import pytest

from omi_pipeline import guests, ledger, responder, room, speak
from test_room import Gateway, env  # noqa: F401
from test_wake_never_silent import PHONE, W, phone  # noqa: F401

PINE, PE = "pinevoice", "voice-pe"
Q = "What time is it?"


@pytest.fixture(autouse=True)
def house(monkeypatch):
    monkeypatch.setattr(room, "is_private", lambda d: not guests.on()); room.reset()
    yield
    guests.set_on(False, "telegram"); room.reset()
    with speak._cv:
        speak._items.clear(); speak._queues.clear()


def in_text(p, q=Q, start=W - 1, got=W + 9):  # the phone's own wake model missed it (0.10): "Hey Bob" only in the words
    p.put(start, start + 9.5, f"Hey Bob, {q}", got, wake_ms=None, turn=False, eou=True)


def listening(dev=PINE, t=W, end=None):
    room._ear[dev] = {"t": t, "end": end}


# --- what the room speaker understood
def ask(mp, text, dev=PINE, say="It's 1:55 PM."):
    be = Gateway(mp, say=say); return room.run(dev, text, be=be)


def told(line="It's 1:55 PM.", dev=PHONE, ago=4.0):
    i = speak.enqueue(dev, line)
    with speak._cv:
        i["queued_at"] = time.time() - ago
    return i


def woke(ago=12.8, dev=PINE):
    room._woke[dev] = time.time() - ago


def test_bobs_answer_on_the_phone_is_no_question(monkeypatch, env):  # noqa: F811
    """13:55:31: "It's 1.55 p.m.", then 20 s later "I'm working on it"."""
    told(); woke(); out = ask(monkeypatch, "It's 1.55 p.m."); assert out["text"] == "" and out["kind"] == "duplicate"


def test_his_question_and_bobs_answer_in_one(monkeypatch, env):  # noqa: F811
    got = []; monkeypatch.setattr(responder, "handle", lambda d, w, be=None: got.append(w["question"]) or {"kind": "status"})
    told(); woke(); ask(monkeypatch, "Turn on the fan. It's 1.55 p.m."); assert got == ["Turn on the fan."]


def test_part_of_a_long_answer(monkeypatch, env):  # noqa: F811
    told("The printer is at 62 percent, and it should be done at about four in the afternoon."); woke(); assert ask(monkeypatch, "it should be done at about four")["text"] == ""


def test_what_another_room_speaker_said(monkeypatch, env):  # noqa: F811
    room._aloud.append({"device": PE, "text": "It's 1:55 PM.", "at": time.time() - 3}); woke(); assert ask(monkeypatch, "It's 1.55 PM")["text"] == ""


@pytest.mark.parametrize("line,ago,text", [("It's 1:55 PM.", 40, "It's 1.55 p.m."), ("Shall I pause the music?", 3, "Pause the music"), ("It's 1:55 PM.", 4, "What time is it?"), ("Paused.", 3, "Play my music"), ("Yes.", 3, "Yes"), ("The office light is on.", 3, "Is the office light on?"),
                                          ("Office light off.", 3, "Turn off the office light."), ("Music moved to the bedroom.", 3, "Move my music to the bedroom."), ("Volume 40.", 8, "Volume 40.")])
def test_his_own_words_are_kept(line, ago, text):
    told(line, ago=ago); n = time.time(); assert room.without_bob(PINE, text, n - 6, n) == text


def test_without_a_wake_time_nothing_is_cut():
    told(); assert room.without_bob(PINE, "It's 1.55 p.m.", None, time.time()) == "It's 1.55 p.m."


def test_a_speaker_may_quote_itself():
    room._aloud.append({"device": PINE, "text": "It's 1:55 PM.", "at": time.time() - 3}); n = time.time(); assert room.without_bob(PINE, "It's 1:55 PM.", n - 6, n)


def test_home_assistant_says_when_it_listens(monkeypatch):
    monkeypatch.setattr(room, "speakers", lambda: {PINE: {"satellite": "assist_satellite.p"}})
    ev = lambda new, old: room.on_satellite({"entity_id": "assist_satellite.p", "new_state": {"state": new}, "old_state": {"state": old}})  # noqa: E731
    ev("listening", "idle"); assert room._ear[PINE]["end"] is None
    ev("processing", "listening"); assert room._ear[PINE]["end"]
    ev("responding", "processing"); assert room._ear[PINE]["over"]


# --- asked again, or heard twice (13:49:41 and 13:49:56)
def test_the_real_repeat():
    ledger.reset(); a = ledger.admit("omi-wake-pe", PINE, Q, key="1", ts=W, woke=W - 3.6); assert a["act"]
    b = ledger.admit("omi-wake", PHONE, Q, key="2", ts=W + 14.6, began=W + 3.4); assert b["act"]  # he asked again: the phone answers
    c = ledger.admit("omi-wake-pe", PINE, Q, key="3", ts=W + 28.2, woke=W + 12.6); assert not c["act"] and c["ref"] == b["event_id"]
    assert c["pair"] == {"answered": PHONE, "answered_text": Q, "dropped": PINE, "dropped_text": Q}


@pytest.mark.parametrize("began,act", [(W - 6, False), (W + 0.5, False), (W + 2, True), (None, False)])
def test_the_phone_without_a_wake_time(began, act):
    ledger.reset(); ledger.admit("omi-wake-pe", PINE, Q, key="1", ts=W, woke=W - 3.6)
    assert ledger.admit("omi-wake", PHONE, Q, key="2", ts=W + 8, began=began)["act"] == act


def test_a_room_speaker_asked_after_the_answer():
    ledger.reset(); ledger.admit("omi-wake", PHONE, Q, key="1", ts=W, heard=W - 4); assert ledger.admit("omi-wake-pe", PINE, Q, key="2", ts=W + 5, woke=W + 2)["act"]


def test_a_third_device_matches_the_dropped_words_too():
    ledger.reset(); a = ledger.admit("omi-wake-pe", PE, "What's the weather in the world?", key="1", ts=W + 4, woke=W)
    b = ledger.admit("omi-wake", PHONE, "What's the weather tomorrow morning?", key="2", ts=W + 4.2, heard=W + 0.8); assert not b["act"]
    c = ledger.admit("omi-wake-pe", PINE, "Whether tomorrow morning", key="3", ts=W + 5, woke=W + 0.2); assert not c["act"] and c["ref"] == a["event_id"]
    assert not ledger.admit("omi-wake-pe", "kitchen", "Pause my music", key="4", ts=W + 5, woke=W + 0.2)["act"]  # one "Hey Bob", one request, whatever it understood
