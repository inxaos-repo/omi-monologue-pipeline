"""Damon asks something private in the living room, and guest mode goes on before the answer: it is not said aloud."""
import threading
import time

import pytest

from omi_pipeline import guests, responder, room
from test_room import Gateway, env  # noqa: F401

PE = "voice-pe"
SECRET = "Your blood test is on Tuesday at nine."


def ask(mp, on_after=None, say=SECRET, dev=PE):
    if on_after is not None:
        threading.Timer(on_after, lambda: guests.set_on(True, "telegram")).start()
    return room.run(dev, "When is my blood test?", be=Gateway(mp, say=say, delay=0.3))


@pytest.fixture(autouse=True)
def one(monkeypatch):
    monkeypatch.setenv("OMI_ONE_BRAIN", "*"); yield
    guests.set_on(False, "telegram")


def test_it_goes_to_telegram_and_is_not_said(monkeypatch, env):  # noqa: F811
    out = ask(monkeypatch, 0.1); assert out["text"] == "I've put that in Telegram." and not out["continue"]
    assert [x for x in env if SECRET in x and "guest mode is on" in x] and room._last.get(PE) is None


def test_without_guests_as_before(monkeypatch, env):  # noqa: F811
    assert ask(monkeypatch)["text"] == SECRET and not [x for x in env if SECRET in x]


def test_a_question_asked_with_guests_present_keeps_its_own_rules(monkeypatch, env):  # noqa: F811
    guests.set_on(True, "telegram"); assert ask(monkeypatch, say="It is raining.")["text"] == "It is raining."


def test_a_question_back_is_not_said_or_kept_either(monkeypatch, env):  # noqa: F811
    out = ask(monkeypatch, 0.1, "Shall I move your blood test?"); assert out["text"] == "I've put that in Telegram." and not out["continue"] and PE not in room._asked


def test_telegram_down_is_said_and_the_answer_is_not(monkeypatch):
    monkeypatch.setattr("omi_pipeline.voiceguard.telegram_send", lambda t: False)
    out = ask(monkeypatch, 0.1)["text"]; assert "Telegram didn't take it" in out and "blood" not in out


def test_the_backup_answer_too(monkeypatch, env):  # noqa: F811
    be = Gateway(monkeypatch, ok=False); real = be.fallback.answer
    be.fallback.answer = lambda *a: guests.set_on(True, "telegram") and SECRET or SECRET
    assert "blood" not in room.run(PE, "When is my blood test?", be=be)["text"]


def test_done_in_the_room_is_still_said(monkeypatch, env):  # noqa: F811
    def handle(dev, w, be):
        guests.set_on(True, "telegram"); responder._say(dev, "Paused.", "voice-media"); return {"kind": "media"}
    monkeypatch.setattr(responder, "handle", handle); assert room.run(PE, "Pause my music.")["text"] == "Paused."


def test_silent_mode_stays_silent(monkeypatch, env):  # noqa: F811
    t = {"private": True, "lines": [{"text": SECRET}]}; guests.set_on(True, "telegram")
    monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: False); assert room._guests_now(PE, t, "answer") == ""
