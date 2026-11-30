import json

from omi_pipeline import metrics, speak, turns


def test_turn_record_and_histograms(tmp_path):
    turns.reset()
    turns.configure(tmp_path)
    turns.chunk("omi-p-20261130-150635", device="p", chunk_recv=100.0, wake_phone=99.0, chunk_sent=99.8)
    turns.chunk("omi-p-20261130-150637", device="p", chunk_recv=102.0, chunk_sent=101.9)
    turns.chunk("omi-p-20261130-150637", asr_start=102.1, asr_end=102.5)
    turns.start("p", {"chunk": "omi-p-20261130-150635", "question": "skip this track"}, 103.0)
    turns.mark("p", "action_done", 103.4, kind="media")
    turns.on_speak("p", {"id": "x1", "source": "voice-media", "queued_at": 103.5})
    turns.on_played("x1", 104.5, 105.0)
    rec = json.loads((tmp_path / "voice-turns.jsonl").read_text().splitlines()[-1])
    assert rec["closed"] == "played" and rec["kind"] == "media" and rec["wake_phone"] == 99.0
    assert rec["chunk_recv"] == 102.0 and rec["asr_end"] == 102.5  # last chunk of the command
    assert rec["from_chunk_recv"]["action_done"] == 1.4 and rec["from_chunk_recv"]["playback_start"] == 2.5
    out = "\n".join(turns.render())
    assert 'omi_voice_turn_seconds_bucket{until="action_done",le="1.5"} 1' in out
    assert 'omi_voice_stage_seconds_count{stage="endpoint"} 1' in out
    assert "omi_voice_stage_seconds" in metrics.render(None)


def test_ack_does_not_bind_and_timeout_flush(tmp_path):
    turns.reset()
    turns.configure(tmp_path)
    turns.start("p", {"chunk": "none", "question": "q"}, 10.0)
    turns.on_speak("p", {"id": "a", "source": "voice-ack", "queued_at": 11.0})
    turns.flush(now=500.0)
    rec = json.loads((tmp_path / "voice-turns.jsonl").read_text().splitlines()[-1])
    assert rec["closed"] == "timeout" and rec["ack_queued"] == 11.0 and "speak_queued" not in rec


def test_speak_enqueue_hooks_turn(tmp_path):
    turns.reset()
    turns.configure(tmp_path)
    turns.start("dev-t", {"chunk": "c", "question": "q"}, 1.0)
    it = speak.enqueue("dev-t", "Done.", source="voice-answer")
    assert turns._open["dev-t"]["speak_id"] == it["id"]
