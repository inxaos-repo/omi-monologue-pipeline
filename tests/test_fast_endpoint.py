"""Fast-intent endpointing with music playing (live turns 2026-11-30 18:27 / 18:28) + diag traces."""
import json

import pytest

from omi_pipeline import recent as R, responder, turns

T0 = 1_800_000_000.0


def ch(i, text, lag=1.5, music=False, size=2):
    s = T0 + size * i
    return {"name": f"c{i}", "device": "d", "start": s, "end": s + size, "text": text,
            "transcribed_at": s + size + lag, "music": music, "wake": R.has_wake(text)}


def run(cs, until=60):
    t = cs[0]["start"]
    while t < T0 + until:
        got = [c for c in cs if c["transcribed_at"] <= t]
        w = R.find_wake(got)
        fi = responder.fast_intent(w)
        if fi:
            return t, fi["question"], "fast_intent"
        why = responder.endpoint_reason(w, got, t)
        if why:
            return t, w["question"], why
        t += 0.5
    return None, None, None


def test_126adc95_skip_this_track_under_lyrics():
    # Spotify lyrics kept the server from ever seeing silence: ended at 34.75 s before the fix
    lyr = "I keep on running through the night, baby don't you know"
    cs = [ch(0, "Hey Bob,"), ch(1, "Skip this track"), ch(2, lyr), ch(3, lyr), ch(4, lyr), ch(5, lyr)]
    t, q, why = run(cs)
    assert why == "fast_intent" and q == "Skip this track"
    assert t - T0 <= 6  # as soon as chunk 1 is transcribed (was 34.75 s)


def test_a4ed37b1_skip_this_dot_track():
    cs = [ch(0, "Hey Bob, skip this."), ch(1, "track"), ch(2, "")]
    t, q, why = run(cs)
    assert why == "fast_intent" and q == "skip this."
    assert t - T0 <= 4


@pytest.mark.parametrize("partial", ["turn off the", "set the volume to", "set brightness to"])
def test_partial_commands_wait(partial):
    w = R.find_wake([ch(0, "Hey Bob, " + partial)])
    assert responder.fast_intent(w) is None


def test_agent_question_under_music_capped_at_max():
    lyr = "la la la la oh yeah"
    cs = [ch(0, "Hey Bob, what's on my calendar tomorrow")] + [ch(i, lyr, music=True) for i in range(1, 15)]
    t, q, why = run(cs)
    assert why in ("max", "silence")
    assert t - T0 <= 10 + 1.5 + 4 + 1


def test_endpoint_reason_on_trace():
    tr = turns.start("d", {"detected_at": T0, "chunk": "c0", "endpoint_reason": "fast_intent"}, T0)
    assert tr is None or tr.get("endpoint_reason") == "fast_intent"


def test_phone_trace_stored_and_joined(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_TELEMETRY_DIR", str(tmp_path))
    turns.phone_trace("d", {"turn_id": "abc", "wake_ms": T0 * 1000, "events": [{"e": "wake"}]})
    f = list((tmp_path / "diag").glob("phone-*.jsonl"))
    assert f and json.loads(f[0].read_text().splitlines()[0])["turn_id"] == "abc"
    rows = turns.join_traces([{"turn_id": "abc", "t": {}}, {"turn_id": "zzz", "t": {}}])
    assert rows[0]["phone"]["turn_id"] == "abc" and "phone" not in rows[1]


def test_where_breakdown():
    w = turns.where({"wake_phone": 0, "chunk_sent": 16000, "chunk_recv": 16300, "asr_start": 16300,
                     "asr_end": 17000, "endpoint": 17500, "playback_start": 20000})
    assert w["phone_capture"] == 16000 and w["endpoint_wait"] == 500 and w["total"] == 20000
