import time

import pytest

from omi_pipeline import followup, ledger, responder, turns


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_TELEMETRY_DIR", str(tmp_path))  # noqa
    monkeypatch.setenv("OMI_DICTATION_HOLD_S", "0")
    followup.reset()
    ledger.reset()
    yield
    followup.reset()
    ledger.reset()


def ch(name, start, text, **kw):
    return {"name": name, "device": "phone", "start": start, "end": start + 10, "text": text,
            "transcribed_at": start + 11, "speaker": "unlabeled",
            "wake": False, "bob_playback": False, "music": False, **kw}


def opened(pe, text="It's 64 degrees and sunny.", kind="answer", tid="t1"):
    followup.note_reply("phone", tid, text, "voice-answer")
    return followup.on_played({"device": "phone", "turn_id": tid, "kind": kind, "t": {"playback_end": int(pe * 1000)}})


def test_window_opens_after_reply_and_reports_state():
    pe = time.time()
    st = opened(pe)
    assert st["open"] and st["turn_id"] == "t1"
    assert 7 < st["until"] - pe <= 8.01
    assert followup.state("phone")["open"]


@pytest.mark.parametrize("kind,text", [("media", "Paused."), ("confirmation", "Okay."),
                                       ("delegated", "Queued for your OK in Telegram.")])
def test_no_window_for_media_confirm_or_gated(kind, text):
    assert opened(time.time(), text, kind) is None
    assert not followup.state("phone")["open"]


def test_followup_accepted_and_chained():
    pe = time.time() - 12
    opened(pe)
    cs = [ch("a", pe - 9, "It's 64 degrees and sunny.", bob_playback=True),
          ch("b", pe + 1, "What about tomorrow?")]
    w = followup.find("phone", cs, None)
    assert w and w["question"] == "What about tomorrow?"
    fu = w["followup"]
    assert fu["parent_turn_id"] == "t1" and fu["conversation_id"] == "t1" and fu["score"] >= 0.5


def test_echo_is_ignored():
    pe = time.time() - 12
    opened(pe)
    w = followup.find("phone", [ch("b", pe + 1, "it's 64 degrees and sunny")], None)
    assert w is None


@pytest.mark.parametrize("t", ["Thanks.", "Thank you, Bob.", "That's all.", "Never mind.", "Stop.", "Okay, thanks."])
def test_end_phrase_closes(t):
    pe = time.time() - 12
    opened(pe)
    r = followup.find("phone", [ch("b", pe + 1, t)], None)
    assert r and "_handled" in r
    assert not followup.state("phone")["open"]


def test_talking_to_someone_else_dropped(tmp_path):
    pe = time.time() - 12
    opened(pe)
    r = followup.find("phone", [ch("b", pe + 6.5, "Honey, did the dog get fed already this morning")], None)
    assert r and "_handled" in r
    log = (tmp_path / f"ledger-{time.strftime('%Y-%m-%d', time.gmtime())}.jsonl").read_text()
    assert "followup-below-threshold" in log and '"turn_id": "t1"' in log


def test_other_speaker_dropped(monkeypatch):
    pe = time.time() - 12
    opened(pe)
    r = followup.find("phone", [ch("b", pe + 1, "What about tomorrow?", speaker="speaker_2")], None)
    assert r and "_handled" in r


def test_wake_word_closes_window_fresh_turn():
    pe = time.time() - 12
    opened(pe)
    assert followup.find("phone", [ch("b", pe + 1, "Hey Bob, play music")], {"detected_at": pe + 1}) is None
    assert not followup.state("phone")["open"]


def test_timeout_closes():
    opened(time.time() - 60)
    followup.tick()
    assert not followup.state("phone")["open"]


def test_turn_chain_through_turns(tmp_path):
    tr = turns.start("phone", {"chunk": "b", "question": "What about tomorrow?",
                               "followup": {"parent_turn_id": "t1", "conversation_id": "t0", "depth": 2,
                                            "score": 0.8, "start_delta_s": 1.0}}, time.time())
    assert tr["parent_turn_id"] == "t1" and tr["conversation_id"] == "t0"
    turns.annotate("phone", {"kind": "answer", "spoken": "Rain."})
    turns.on_speak("phone", {"id": "s9", "source": "voice-answer", "text": "Rain tomorrow."})
    st = turns.on_played("s9", time.time() - 2, time.time())
    assert st and st["open"] and st["turn_id"] == tr["turn_id"] and st["conversation_id"] == "t0"


def test_check_answers_followup_without_wake(monkeypatch, tmp_path):
    now = time.time()
    pe = now - 27
    opened(pe)
    cs = [ch("omi-phone-20990101-000000", pe + 1, "What about tomorrow?"),
          ch("omi-phone-20990101-000010", pe + 11, "")]
    monkeypatch.setattr(responder.recent, "load", lambda *a, **k: cs)
    monkeypatch.setattr(responder, "claim", lambda k, now=None: True)
    monkeypatch.setattr(responder, "enabled", lambda: True)
    got = []
    monkeypatch.setattr(responder, "handle", lambda d, w, be=None: got.append(w))
    started = responder.check(tmp_path, now=now)
    time.sleep(0.05)
    assert started and started[0]["followup"]["parent_turn_id"] == "t1"
    assert followup.state("phone")["state"] == "pending"
