"""2026-12-25 10:39: "Hey Bob. What's playing?" on the phone, 12 s after the same question on another speaker, was dropped as a duplicate:
no answer, no turn, and the music stayed low for 20 s. A heard wake never ends in silence."""
import json
import time

import pytest

from omi_pipeline import duck, ledger, recent, responder, room, turns

PHONE = "omi-phone"
W = 1798223957.574  # the wake, phone clock


def stem(t):  # local time, as the server names them
    return f"omi-{PHONE}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(t))}"


@pytest.fixture
def phone(tmp_path, monkeypatch):
    arch = tmp_path / "archive"; arch.mkdir()
    for k, v in {"OMI_TELEMETRY_DIR": tmp_path / "tel", "OMI_INTAKE_DIR": tmp_path / "in", "OMI_ANSWER": "1", "OMI_TELEGRAM_GATE": "0"}.items():
        monkeypatch.setenv(k, str(v))
    monkeypatch.setattr(responder, "enabled", lambda: True); monkeypatch.setattr(responder.followup, "enabled", lambda: False)
    ledger.reset(); turns.reset(); room.reset()
    for d in (responder._done, responder._acked, responder._inflight, responder._first, responder._empty):
        d.clear()
    box = type("B", (), {"handled": [], "said": [], "ended": [], "arch": arch, "now": W})()
    monkeypatch.setattr(responder, "handle", lambda d, w, be=None: box.handled.append(w["question"]) or {"kind": "status"})
    monkeypatch.setattr(responder, "_say", lambda d, t, src=None: box.said.append((d, t)))
    monkeypatch.setattr(duck, "on_turn_end", lambda d: box.ended.append(d))

    def put(start, end, text, got, **k):
        fn = f"{stem(start)}.chunk.json"
        (arch / fn).write_text(json.dumps({"device": PHONE, "start": start, "end": end, "transcript": text, "received_at": got, "turn": True, "wake_ms": int(W * 1000), **k})); recent.note(arch, fn)

    def check(at):
        responder.check(arch, now=at)
        time.sleep(0.05)
    box.put, box.check = put, check
    box.wake = lambda text="Hey Bob.": put(W - 3.574, W - 1.074, text, W - 0.451, preroll=True)
    box.words = lambda text="What's playing?", **k: put(W - 0.574, W + 1.326, text, W + 1.25, preroll=False, eou=True, **k)
    box.turns = lambda: [(t["transcript"], t.get("closed"), t.get("reason")) for t in turns.recent(10)]
    yield box
    ledger.reset(); turns.reset()


def stitched(text="Hey Bob. What's playing?"):
    return {"wake_stitch": {"from": stem(W - 3.574), "text": text, "skip_s": 0.33, "audio_s": 4.07, "ms": 1230}}


def test_the_same_question_again_on_the_phone_is_answered(phone):
    """The trace: asked on the other speaker at 10:39:06.95, wake on the phone 10.6 s later, its words in at +2.96 s."""
    ledger.admit("omi-wake-pe", "pinevoice", "What's playing?", key="pinevoice:7817a3d9", ts=W - 10.62)
    phone.wake(); phone.words(**stitched()); phone.check(W + 2.96)
    assert phone.handled == ["What's playing?"]


def test_one_sentence_heard_by_two_is_still_answered_once(phone):
    """The other speaker had it complete 1.5 s after the phone's wake: the same breath."""
    first = ledger.admit("omi-wake-pe", "pinevoice", "What's playing?", key="p:1", ts=W + 1.5)
    phone.wake(); phone.words(**stitched()); phone.check(W + 3)
    assert phone.handled == [] and phone.said == [] and set(phone.ended) == {PHONE}  # the other one answers; the music is let go at once
    assert phone.turns()[0][1] == f"dropped: duplicate of {first['event_id']}"
    n = len(phone.ended); phone.check(W + 4); assert len(phone.ended) == n


@pytest.mark.parametrize("later,act", [(0.5, False), (3, False), (5.9, False), (7, True), (12, True)])
def test_a_room_speaker_after_the_phone(phone, later, act):
    ledger.admit("omi-wake", PHONE, "What's playing?", key="a", ts=W)
    assert ledger.admit("omi-wake-pe", "voice-pe", "What's playing?", key="b", ts=W + later)["act"] == act


@pytest.mark.parametrize("heard,act", [(W - 5, False), (W, False), (W + 0.9, False), (W + 1.5, True), (None, False)])
def test_said_again_or_heard_twice(phone, heard, act):
    ledger.admit("omi-wake", "pendant", "Skip this.", key="a", ts=W)
    assert ledger.admit("omi-wake", PHONE, "Skip this.", key="b", ts=W + 4, heard=heard)["act"] == act


def test_only_the_wake_and_then_nothing(phone):
    phone.wake(); phone.words(""); phone.check(W + 2)
    assert phone.said == []  # the last piece came 0.7 s ago
    phone.check(W + 3.5); phone.check(W + 5); phone.check(W + 30)
    assert phone.said == [(PHONE, responder.DIDNT_CATCH)] and phone.handled == []
    assert phone.turns()[0][1] == "dropped: no words after the wake"


def test_time_to_think_is_left_alone(phone):
    """ "Hey Bob." ... and the question ten seconds later: no speech end from the phone yet."""
    phone.wake()
    for s in (2, 6, 11, 15):
        phone.check(W + s)
    assert phone.said == []
    phone.check(W + 17); assert phone.said == [(PHONE, responder.DIDNT_CATCH)]


@pytest.mark.parametrize("why", ["pending", "stitch"])
def test_not_while_it_is_being_transcribed(phone, monkeypatch, why):
    phone.wake(); phone.words("")
    if why == "pending":
        monkeypatch.setattr(recent, "pending", lambda *a, **k: True)
    else:
        real = recent.load; monkeypatch.setattr(recent, "load", lambda *a, **k: [{**c, "wake_stitch_pending": True} for c in real(*a, **k)])
    phone.check(W + 5)
    assert phone.said == []


def test_an_old_wake_is_not_brought_up_after_a_restart(phone):
    phone.wake(); phone.words(""); phone.check(W + 90)
    assert phone.said == []


def test_a_crash_is_said(phone, monkeypatch):
    def boom(*a):
        raise RuntimeError("x")
    monkeypatch.setattr(responder, "handle", boom)
    phone.wake(); phone.words(**stitched()); phone.check(W + 3)
    assert phone.said == [(PHONE, "Sorry, something went wrong.")] and phone.turns()[0][1] == "dropped: error: RuntimeError"


def test_dictation_stays_quiet_but_leaves_its_reason(phone, monkeypatch):
    monkeypatch.setattr(ledger, "voice_gate", lambda *a, **k: (False, "dictation"))
    phone.wake(); phone.words(**stitched()); phone.check(W + 3)
    assert phone.handled == [] and phone.said == [] and set(phone.ended) == {PHONE} and phone.turns()[0][1] == "dropped: dictation"


# --- review of fe57bb2
@pytest.mark.parametrize("length", [8, 12, 18])
def test_a_recording_without_a_wake_time_does_not_run_it_again(phone, length):
    """Without the phone's wake time, when he said it is a guess that can be many seconds late."""
    ledger.admit("omi-wake-pe", "voice-pe", "Skip this song", key="p:1", ts=W + 2)
    phone.put(W, W + length, "Hey Bob. Skip this song", W + length + 0.5, wake_ms=None, turn=False)
    for s in (1, 2, 4, 8):
        phone.check(min(W + length + s, W + 21))
    assert phone.handled == [] and phone.said == []


def test_no_sorry_over_the_other_speakers_answer(phone, capsys):
    ledger.admit("omi-wake-pe", "pinevoice", "What's playing?", key="p:1", ts=W + 1.8)
    phone.wake(); phone.words(""); phone.check(W + 4); phone.check(W + 6)
    assert phone.said == [] and phone.handled == [] and set(phone.ended) == {PHONE}
    assert phone.turns()[0][1] == "dropped: no words after the wake; pinevoice has the question" and "pinevoice has the question" in capsys.readouterr().out


def test_an_older_question_elsewhere_is_no_reason_for_silence(phone):
    ledger.admit("omi-wake-pe", "pinevoice", "What's playing?", key="p:1", ts=W - 10)
    phone.wake(); phone.words(""); phone.check(W + 4)
    assert phone.said == [(PHONE, responder.DIDNT_CATCH)]


def test_words_after_the_apology_are_answered(phone):
    phone.wake(); phone.words(""); phone.check(W + 4)
    assert phone.said == [(PHONE, responder.DIDNT_CATCH)]
    phone.put(W + 3, W + 5, "What's playing?", W + 6, preroll=False, eou=True)
    phone.check(W + 8); phone.check(W + 10)
    assert phone.handled == ["What's playing?"] and len(phone.said) == 1


def test_a_dropped_repeat_at_a_room_speaker_is_logged(phone, monkeypatch, capsys):
    monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: True)
    now = time.time(); first = ledger.admit("omi-wake", PHONE, "What's playing?", key="a", ts=now - 2)
    logged = []; monkeypatch.setattr(responder, "_log", logged.append)
    r = room.run("voice-pe", "What's playing?")
    assert r["kind"] == "duplicate" and phone.handled == []
    assert logged[0]["kind"] == "dropped" and logged[0]["reason"] == f"duplicate of {first['event_id']}" and "no answer to" in capsys.readouterr().out


@pytest.mark.parametrize("took", [True, False])
def test_no_sorry_while_the_other_speaker_still_hears_a_long_question(phone, monkeypatch, took):
    busy = ["pinevoice"]; monkeypatch.setattr(room, "listening_elsewhere", lambda: busy[0])
    phone.wake(); phone.words("")
    for s in (4, 8, 15):
        phone.check(W + s)
    assert phone.said == []
    if took:
        ledger.admit("omi-wake-pe", "pinevoice", "a very long question", key="p:9", ts=W + 16)
    busy[0] = None; phone.check(W + 17)
    assert phone.said == ([] if took else [(PHONE, responder.DIDNT_CATCH)])


def test_a_speaker_that_never_stops_listening_is_no_excuse(phone, monkeypatch):
    monkeypatch.setattr(room, "listening_elsewhere", lambda: "pinevoice")
    phone.wake(); phone.words(""); phone.check(W + 46)
    assert phone.said == [(PHONE, responder.DIDNT_CATCH)]


@pytest.mark.parametrize("live,state,want", [(True, "listening", "pinevoice"), (True, "processing", "pinevoice"), (True, "responding", None), (True, "idle", None), (False, "listening", None)])
def test_which_speaker_is_listening(monkeypatch, live, state, want):
    from omi_pipeline import haact
    monkeypatch.setattr(room, "speakers", lambda: {"pinevoice": {"satellite": "assist_satellite.p"}, "voice-pe-test": {"satellite": "assist_satellite.t"}})
    monkeypatch.setitem(haact._states_cache, "live", live); monkeypatch.setitem(haact._states_cache, "states", [{"entity_id": "assist_satellite.t", "state": "listening"}, {"entity_id": "assist_satellite.p", "state": state}])
    assert room.listening_elsewhere() == want
