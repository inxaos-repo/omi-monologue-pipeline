import io
import json
from types import SimpleNamespace

from omi_pipeline import hallucination as H
from omi_pipeline import providers as P


def seg(text, nsp=0.1, lp=-0.3, cr=1.2):
    return {"text": text, "no_speech_prob": nsp, "avg_logprob": lp, "compression_ratio": cr}


def test_vad_env(monkeypatch):
    monkeypatch.delenv("OMI_WHISPER_VAD", raising=False)
    assert H.vad_enabled() and H.vad_parameters() == {"min_silence_duration_ms": 500}
    monkeypatch.setenv("OMI_WHISPER_VAD", "false")
    assert not H.vad_enabled()


def test_low_confidence_dropped():
    assert H.drop_reason(seg("real words here", nsp=0.8, lp=-1.5))
    assert H.drop_reason(seg("real words here", nsp=0.8, lp=-0.5)) is None
    assert H.drop_reason(seg("real words here", nsp=0.3, lp=-1.5)) is None


def test_compression_ratio_dropped(monkeypatch):
    assert H.drop_reason(seg("la la la la", cr=3.0))
    monkeypatch.setenv("OMI_COMPRESSION_RATIO_THRESHOLD", "5")
    assert H.drop_reason(seg("la la la la", cr=3.0)) is None


def test_phrases():
    for t in ["Thank you.", "Thanks for watching!", " you", "Bye.", "Please subscribe!",
              "Thank you. Thank you.", "you you you"]:
        assert H.is_hallucination_phrase(t), t
    for t in ["Thank you for the help with the garden", "you should call Bob", "bye the way, mulch"]:
        assert not H.is_hallucination_phrase(t), t


def test_filter_segments_logs_and_empty():
    logs = []
    out = H.filter_segments([seg("Thank you."), seg("Buy mulch tomorrow."), seg("you")], logs.append)
    assert out == "Buy mulch tomorrow."
    assert any("dropped segment" in m for m in logs)
    assert H.filter_segments([seg("Thanks for watching!")], logs.append) == ""
    objs = [SimpleNamespace(text=" hello there", no_speech_prob=0.0, avg_logprob=-0.2, compression_ratio=1.0)]
    assert H.filter_segments(objs, logs.append) == "hello there"


def test_remote_transcribe_uses_verbose_json_and_vad(monkeypatch, tmp_path):
    f = tmp_path / "a.wav"; f.write_bytes(b"RIFF")
    seen = {}

    def fake_post(url, body, headers, timeout=300):
        seen["body"] = body
        return {"text": "Thank you. Hi", "segments": [seg("Thank you."), seg("Hi Bob")]}
    monkeypatch.setattr(P, "_post", fake_post)
    monkeypatch.delenv("OMI_WHISPER_VAD", raising=False)
    assert P.transcribe(f, "http://x", "m") == "Hi Bob"
    assert b"verbose_json" in seen["body"] and b"vad_filter" in seen["body"]
