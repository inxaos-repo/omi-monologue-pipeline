import json

from omi_pipeline import diarize, memory, metrics


def _sess():
    base = 1_800_000_000.0
    texts = ["Hey Sarah, did you get the invoice?", "Yeah, I sent it this morning, Damon.",
             "Great, thanks.", ""]
    return [{"device": "d1", "start": base + i * 10, "end": base + i * 10 + 10, "transcript": t,
             "name": f"omi-d1-20270115-0{i}0000.wav"} for i, t in enumerate(texts)]


def _resp(lines, tin=100, tout=50):
    return {"model": "claude-sonnet-5-5", "usage": {"input_tokens": tin, "output_tokens": tout},
            "content": [{"type": "text", "text": json.dumps({"lines": lines, "notes": "n"})}]}


def test_label_apply_and_tags(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    metrics.reset()
    box = memory.Outbox(tmp_path)
    for c in _sess():
        (tmp_path / f"{c['name'][:-4]}.chunk.json").write_text(json.dumps(c))
    assert box.enqueue(_sess(), "s1")
    p = tmp_path / memory.OUTBOX / "s1.json"
    rec = json.loads(p.read_text())
    assert rec["diarize"] == "pending" and len(rec["lines"]) == 3
    # sender must hold a pending item
    sent = []
    s = memory.Sender(tmp_path, send=sent.append)
    s()
    assert sent == []
    call = lambda sysm, user: _resp([{"i": 0, "speaker": "Damon", "confidence": 0.9},
                                     {"i": 1, "speaker": "Sarah", "confidence": 0.8},
                                     {"i": 2, "speaker": "Damon", "confidence": 0.7}])
    diarize.Diarizer(tmp_path, call=call).once()
    rec = json.loads(p.read_text())
    assert rec["diarize"] == "done"
    assert "(Sarah) Yeah" in rec["item"]["content"] and "(Damon) Hey Sarah" in rec["item"]["content"]
    assert {"speaker:damon", "speaker:sarah", "speaker:other"} <= set(rec["item"]["tags"])
    assert "speaker:unlabeled" not in rec["item"]["tags"]
    sp = json.loads((tmp_path / "s1.speakers.json").read_text())
    assert sp["usage"]["input_tokens"] == 100 and sp["lines"][1]["speaker"] == "Sarah"
    ch = json.loads((tmp_path / "omi-d1-20270115-010000.chunk.json").read_text())
    assert ch["speaker"] == "Sarah"
    s()
    assert len(sent) == 1


def test_missing_key_retains_unlabeled(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    metrics.reset()
    box = memory.Outbox(tmp_path)
    box.enqueue(_sess(), "s2")
    diarize.Diarizer(tmp_path, call=lambda *a: 1 / 0).once()
    rec = json.loads((tmp_path / memory.OUTBOX / "s2.json").read_text())
    assert rec["diarize"] == "failed" and "speaker:unlabeled" in rec["item"]["tags"]
    assert "omi_diarize_failures_total 1" in metrics.render()
    sent = []
    memory.Sender(tmp_path, send=sent.append)()
    assert len(sent) == 1


def test_api_error_and_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    box = memory.Outbox(tmp_path)
    box.enqueue(_sess(), "s3")

    def boom(*a):
        raise RuntimeError("HTTP 529 overloaded")
    diarize.Diarizer(tmp_path, call=boom).once()
    assert json.loads((tmp_path / memory.OUTBOX / "s3.json").read_text())["diarize"] == "failed"
    # pending item older than the wait gets sent unlabeled
    box.enqueue(_sess(), "s4")
    sent = []
    memory.Sender(tmp_path, send=sent.append, now=lambda: 1e12)()
    assert len(sent) == 2


def test_cost_guards(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_DIARIZE_CHUNK_TOKENS", "20")
    monkeypatch.setenv("OMI_DIARIZE_MAX_INPUT_TOKENS", "40")
    lines = [{"t": "10:00:00", "text": "x" * 40} for _ in range(10)]
    calls = []

    def call(sysm, user):
        calls.append(user)
        return _resp([])
    r = diarize.label(lines, None, call)
    assert len(calls) >= 2 and r["labels"] == [None] * 10
    assert r["usage"]["input_tokens"] == 100 * len(calls)
    monkeypatch.setenv("OMI_DIARIZE_DAILY_CALLS", "1")
    b = diarize.Budget(tmp_path)
    try:
        diarize.label(lines, b, call)
        raise AssertionError("cap not enforced")
    except RuntimeError as e:
        assert "daily call cap" in str(e)


def test_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_DIARIZE_ENABLED", "0")
    memory.Outbox(tmp_path).enqueue(_sess(), "s5")
    rec = json.loads((tmp_path / memory.OUTBOX / "s5.json").read_text())
    assert rec["diarize"] == "off"


def test_parse_tolerates_trailing_text():
    t = 'Sure:\n```json\n{"lines": [{"i": 0, "speaker": "Damon"}], "notes": "x"}\n```\n{"extra": 1}\nDone.'
    assert diarize._parse(t)["lines"][0]["speaker"] == "Damon"
