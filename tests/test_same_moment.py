"""2026-12-25 13:16: the living room heard "What's the weather in the world?", the Omi "what's the weather tomorrow?". One sentence, two answers.
Wake times as recorded: the room's from Home Assistant, the phone's its own, 0.7 to 0.9 s apart in all six shared requests."""
import threading
import time

import pytest

from omi_pipeline import ledger, room
from test_room import env  # noqa: F401

ROOM, OMI = "voice-pe", "omi-phone"
SAT = "assist_satellite.pe"
WORLD, TOMORROW = "What's the weather in the world?", "what's the weather tomorrow?"


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    monkeypatch.setenv("OMI_TELEMETRY_DIR", str(tmp_path / "t")); monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path / "i"))
    monkeypatch.setenv("OMI_LEDGER_ASYNC", "0"); monkeypatch.setenv("OMI_LEDGER_SHARED_S", "0"); ledger.reset(); room._woke.clear()
    yield
    ledger.reset(); room._woke.clear()


def pair(first, second, d1=ROOM, d2=OMI, w1=0.0, w2=0.82, t1=3.96, t2=4.19, key="b"):
    t = time.time() - 10; n = [0]

    def one(d, text, w, at, k):
        src = "omi-wake" if d == OMI else "omi-wake-pe"
        return ledger.admit(src, d, text, key=f"{d}:{k}", ts=t + at, **({"heard": t + w} if d == OMI else {"woke": t + w} if w is not None else {}))
    a = one(d1, first, w1, t1, "a"); assert a["act"]
    return a, one(d2, second, w2, t2, key)


def test_the_real_case():
    a, b = pair(WORLD, TOMORROW); assert not b["act"] and b["reason"] == "duplicate-moment" and b["ref"] == a["event_id"]


def test_the_other_way_round():
    assert not pair(TOMORROW, WORLD, OMI, ROOM, 0.82, 0.0)[1]["act"]


def test_two_room_speakers():
    assert not pair(WORLD, TOMORROW, ROOM, "pinevoice", 0.0, 0.3)[1]["act"]


@pytest.mark.parametrize("w", [2.2, 5.3, -2.5, 9])
def test_another_moment_is_another_request(w):
    assert pair(WORLD, TOMORROW, w2=w, t2=w + 4)[1]["act"]


def test_without_a_wake_time_as_before():
    assert pair(WORLD, TOMORROW, w1=None)[1]["act"]


def test_the_same_device_is_never_its_own_duplicate():
    t = time.time(); ledger.admit("omi-wake", OMI, WORLD, key="x", ts=t, heard=t - 3); assert ledger.admit("omi-wake", OMI, TOMORROW, key="y", ts=t, heard=t - 3)["act"]


@pytest.mark.parametrize("a,b", [("Pause my music.", "What's the weather tomorrow?"), ("Turn on the kitchen lights.", "Turn on the TV."), ("What time is it?", "What day is it?"), ("What's next on my calendar?", "What's the weather today?"),
                                 ("Turn it up.", "Turn it down."), ("Set a timer for ten minutes.", "Is the garage door open?"), ("Play some jazz.", "Play some rock."), ("You", "Hey, Ball."), ("Next.", "Pause.")])
def test_one_hey_bob_is_one_request_whatever_the_two_made_of_it(monkeypatch, a, b):
    """Never both. Which one counts: test_two_versions.py."""
    assert not pair(a, b)[1]["act"]; ledger.reset(); assert not pair(b, a, "pinevoice", key="c")[1]["act"]
    ledger.reset(); assert pair(a, b, "kitchen", w2=1.6, key="d")[1]["act"]  # not quite the same moment, and nothing in common
    from omi_pipeline import guests
    monkeypatch.setattr(guests, "on", lambda: True); ledger.reset(); assert pair(a, b, "den", key="e")[1]["act"]  # two people


@pytest.mark.parametrize("a,b", [("Turn on the kitchen lights.", "turn on the kitten lights"), ("Move my music to the media room.", "move my music to the meteor room"), ("Tell me a long story.", "tell me a wrong story."), ("Set a timer for fifteen minutes.", "set a timer for fifty minutes")])
def test_misheard_runs_once(a, b):
    assert not pair(a, b)[1]["act"]


def test_the_device_that_heard_a_second_request_is_not_dropped():
    assert pair("Pause my music.", "Pause my music and move it to the loft.")[1]["act"]
    ledger.reset(); assert not pair("Pause my music and move it to the loft.", "Pause my music.", key="z", d1="pinevoice")[1]["act"]


def test_the_second_half_of_a_sentence_keeps_its_own_rules():
    assert pair("Pause my music.", "move my music to the loft.", key="wake:1:and")[1]["act"]


def ev(new, old="idle"):
    return {"entity_id": SAT, "new_state": {"state": new}, "old_state": {"state": old}}


@pytest.mark.parametrize("player", [None, "media_player.x"])
def test_the_room_wake_time_comes_from_home_assistant(monkeypatch, player):
    monkeypatch.setattr(room, "speakers", lambda: {ROOM: {"satellite": SAT, "player": player}}); monkeypatch.setattr("omi_pipeline.duck.on_wake", lambda *a, **k: None)
    room.on_satellite(ev("listening")); t = room._woke[ROOM]; time.sleep(0.02)
    room.on_satellite(ev("listening", "listening")); assert room._woke[ROOM] == t  # still the same one
    assert room.woke(ROOM, t + 4) == t and room.woke(ROOM, t + 4) is None
    room._woke[ROOM] = t; assert room.woke(ROOM, t + 41) is None


def test_a_room_turn_passes_it_on(monkeypatch):
    got = {}; monkeypatch.setattr(ledger, "admit", lambda *a, **k: got.update(k) or {"act": False, "reason": "x", "ref": None}); monkeypatch.setattr("omi_pipeline.responder._log", lambda *a, **k: None)
    room._woke[ROOM] = time.time() - 4; room.run(ROOM, WORLD); assert abs(got["woke"] - time.time() + 4) < 1 and "heard" not in got


@pytest.mark.parametrize("phone,room_text,runs", [("And then we went over there with the kids", "Turn on the office light.", "Turn on the office light."), ("Skip.", "Cheers.", "Skip."),
                                                  ("Move my music to the media room.", "Move my music to the meteor room.", "Move my music to the media room.")])
def test_the_phone_first_with_a_text_that_asks_for_nothing(monkeypatch, env, phone, room_text, runs):  # noqa: F811
    """The review of #156: the phone garbled the sentence, the room speaker had the command, and it wasn't done."""
    from omi_pipeline import haact, mode, responder, speak, turns
    monkeypatch.setenv("OMI_PRIVATE_DEVICES", "omi-phone,voice-pe"); monkeypatch.setattr(mode, "speech_allowed", lambda *a, **k: True); monkeypatch.setattr(speak, "_render", lambda i: None)
    monkeypatch.setattr(haact, "enabled", lambda: True); monkeypatch.setattr(haact, "classify", lambda q: {"q": q} if "light" in q else None)
    ran = []; ledger.reset(); room.reset(); turns.reset()

    def handle(d, w, be=None):
        ran.append(w["question"]); time.sleep(0.4 if d == "omi-phone" else 0); speak.enqueue(room.here_tag(d) if room.is_room(d) else d, "x", source="ha"); return {"kind": "ha"}
    monkeypatch.setattr(responder, "handle", handle); n = time.time(); room._worn["omi-phone"] = n - 3
    ev = ledger.admit("omi-wake", "omi-phone", phone, key="p", ts=n, heard=n - 3, woke=n - 3); t = threading.Thread(target=handle, args=("omi-phone", {"question": phone})); t.start(); time.sleep(0.05)
    room._woke["voice-pe"] = n - 3.2; room.run("voice-pe", room_text); t.join(5); assert ev["act"] and runs in ran and ran.count(runs) == 1 and (runs == phone) == (len(ran) == 1)
