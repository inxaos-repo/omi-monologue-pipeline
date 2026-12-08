import json

from omi_pipeline import memory as M
from omi_pipeline import metrics, playback, recent

SENT = "This is a test of Bob's outbound voice. No actions were taken."
T0 = 1_800_000_000.0


def setup_function(_):
    metrics.reset()


def rec(tmp_path, start=T0 + 2, audio_ms=4000, device="omi-phone", text=SENT):
    return playback.record(tmp_path, device, {"id": "s1", "text": text},
                           {"id": "s1", "started_at_ms": start * 1000, "audio_ms": audio_ms}, now=T0 + 10)


def chunk(text, start=T0, device="omi-phone"):
    return {"name": "c.ogg", "device": device, "start": start, "end": start + 10, "transcript": text}


def test_wer_and_span_wer():
    assert playback.wer(SENT, SENT.lower()) == 0
    assert playback.span_wer(SENT, "uh okay " + SENT + " then I said yes") == 0
    e = playback.span_wer(SENT, "This is probably a test of Bob's outbound voice, boss. No actions were taken.")
    assert 0.15 < e < 0.3


def test_normalization_not_adlib():
    assert playback.wer("I'm insufferably pleased", "I am insufferably pleased.") == 0
    assert playback.wer("Thursday at three fifteen", "Thursday at 3.15") == 0


def test_record_window_from_started_at(tmp_path):
    w = rec(tmp_path)
    assert w["start"] == T0 + 2 and w["end"] == T0 + 6
    assert json.loads((tmp_path / playback.LOG_NAME).read_text())["id"] == "s1"


def test_record_fallback_without_started_at(tmp_path):
    w = playback.record(tmp_path, "d", {"id": "x", "text": "hi"}, {"ttfa_ms": 500, "played_ms": 3500}, now=100.0)
    assert w["start"] == 97.0 and w["end"] == 100.0
    assert playback.record(tmp_path, "d", None, {}) is None


def test_exact_echo_tagged_no_mismatch(tmp_path):
    rec(tmp_path)
    c = playback.check(chunk(SENT), tmp_path)
    assert c["speaker"] == playback.SPEAKER and c["bob_playback"]["wer"] == 0
    assert playback.is_echo(c) and c["bob_playback_checked"]
    assert 'omi_speak_mismatch_total{' not in metrics.render()
    assert 'omi_speak_last_wer{device="omi-phone"} 0' in metrics.render()


def test_adlib_counted_and_logged_still_echo(tmp_path):
    rec(tmp_path)
    c = playback.check(chunk("This is probably a test of Bob's outbound voice, boss. No actions were taken."), tmp_path)
    assert playback.is_echo(c)
    assert 'omi_speak_mismatch_total{device="omi-phone"} 1' in metrics.render()
    m = json.loads((tmp_path / playback.MISMATCH_NAME).read_text())
    assert m["id"] == "s1" and m["wer"] > 0.15


def test_unrelated_speech_not_tagged(tmp_path):
    rec(tmp_path)
    c = playback.check(chunk("hey can you pick up milk on the way home tonight please"), tmp_path)
    assert not playback.is_echo(c) and "speaker" not in c


def test_no_overlap_other_device_or_time(tmp_path):
    rec(tmp_path)
    assert not playback.is_echo(playback.check(chunk(SENT, device="other"), tmp_path))
    c = playback.check(chunk(SENT, start=T0 + 60), tmp_path)
    assert not playback.is_echo(c) and "bob_playback_checked" not in c  # re-checkable later


def test_memory_skips_echo_and_wake():
    s = [{"name": "a", "device": "d", "start": T0, "end": T0 + 10, "transcript": "hey bob " + SENT,
          "speaker": "bob-playback", "bob_playback": {"id": "s1", "wer": 0}},
         {"name": "b", "device": "d", "start": T0 + 10, "end": T0 + 20, "transcript": "real words from damon"}]
    it = M.build_item(s, "sid")["item"]
    assert "outbound voice" not in it["content"] and "real words" in it["content"]
    assert "wake:hey-bob" not in it["tags"] and "speaker:bob-playback" not in it["tags"]


def test_recent_no_wake_for_echo(tmp_path, monkeypatch):
    d = {"device": "d", "start": T0, "end": T0 + 10, "transcript": "hey bob what time is it",
         "speaker": "bob-playback", "bob_playback": {"id": "s1", "wer": 0}}
    import datetime as dt
    ts = dt.datetime.fromtimestamp(T0).strftime("%Y%m%d-%H%M%S")
    (tmp_path / f"omi-d-{ts}.chunk.json").write_text(json.dumps(d))
    cs = recent.load(tmp_path, T0 - 1, T0 + 100)
    assert cs and all(not c["wake"] for c in cs)


def test_reply_plus_next_wake_not_echo(tmp_path):
    # 2026-12-07 16:10: "Paused. Hey Bob." was tagged echo, hiding the wake for "resume my Spotify"
    playback.record(tmp_path, "omi-phone", {"id": "p1", "text": "Paused."},
                    {"id": "p1", "started_at_ms": (T0 + 2) * 1000, "audio_ms": 900}, now=T0 + 10)
    c = playback.check(chunk("Paused. Hey Bob."), tmp_path)
    assert not c.get("bob_playback") and c["bob_playback_partial"]["id"] == "p1"
    c2 = playback.check(chunk("Paused."), tmp_path)
    assert c2["bob_playback"]["id"] == "p1"
