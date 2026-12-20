"""Tier B latency: dedicated turn worker, in-memory turn bytes, kick via ticker, TTS prerender."""
import threading
import time

import omi_pipeline.watcher as W
from omi_pipeline import responder, speak
from omi_pipeline.watcher import Watcher


def _reset():
    with W._turn_lock:
        W._turn_queue.clear()
        W._turn_mem.clear()
        W._turn_seen.clear()
    W._turn_event.clear()


def test_turn_worker_runs_turn_while_scan_busy(tmp_path, monkeypatch):
    _reset()
    monkeypatch.setenv("OMI_TURN_ACTIVE_S", "0")
    (tmp_path / "omi-p-20261220-1000.ogg").write_bytes(b"amb")
    gate, done = threading.Event(), {}

    def handler(f):
        if "amb" in f.read_bytes().decode():
            gate.wait(5)  # ambient ASR "stuck" on the scan thread
        else:
            done[f.name] = time.monotonic()
        return {"status": "transcribed"}
    w = Watcher(tmp_path, handler, settle=1, atomic=True, turn_worker=True)
    w.start_turn_worker()
    t = threading.Thread(target=w.scan, daemon=True)
    t.start()
    time.sleep(0.2)
    n = "omi-p-20261220-1001.ogg"
    (tmp_path / n).write_bytes(b"turn")
    t0 = time.monotonic()
    W.note_turn(n, b"turn")
    for _ in range(50):
        if n in done:
            break
        time.sleep(0.02)
    assert n in done and done[n] - t0 < 0.5  # settle=1 bypassed: trusted handover
    gate.set()
    t.join(5)
    w.stop_turn_worker()
    w._turn_thread.join(2)
    _reset()


def test_claims_prevent_double_transcription(tmp_path):
    _reset()
    n = "omi-p-20261220-1002.ogg"
    (tmp_path / n).write_bytes(b"x")
    calls = []
    gate = threading.Event()
    w = Watcher(tmp_path, lambda f: (calls.append(f.name), gate.wait(2)) and {"status": "transcribed"},
                settle=0, atomic=True)
    a = threading.Thread(target=w._process, args=(tmp_path / n, []), kwargs={"trusted": True})
    a.start()
    time.sleep(0.1)
    w._process(tmp_path / n, [], trusted=True)  # second claimant: skipped
    gate.set()
    a.join()
    w._process(tmp_path / n, [], trusted=True)  # done: skipped
    assert calls == [n]


def test_scan_skips_turns_owned_by_worker(tmp_path, monkeypatch):
    _reset()
    W.note_turn("omi-p-20261220-1003.ogg", b"t")
    (tmp_path / "omi-p-20261220-1003.ogg").write_bytes(b"t")
    w = Watcher(tmp_path, lambda f: {"status": "transcribed"}, settle=0, atomic=True)
    monkeypatch.setattr(w, "_worker_on", lambda: True)
    seen = []
    w.handler = lambda f: seen.append(f.name) or {"status": "transcribed"}
    monkeypatch.setattr(W, "_take_turns", lambda: [])
    w.scan()
    assert seen == []
    _reset()


def test_turn_bytes_bounded_and_popped(monkeypatch):
    _reset()
    monkeypatch.setenv("OMI_TURN_MEM_MAX", "2")
    for i in range(4):
        W.note_turn(f"c{i}", b"%d" % i)
    assert W.turn_bytes("c0") is None and W.turn_bytes("c3") == b"3" and W.turn_bytes("c3") is None
    _reset()


def test_wake_ticker_not_lost_mid_check(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_ANSWER_TICK_S", "30")
    monkeypatch.setenv("OMI_ANSWER_ENABLED", "1")
    whys, first = [], threading.Event()

    def tc(a, why):
        whys.append(why)
        if len(whys) == 1:
            responder.wake_ticker()  # kick lands during the check
        first.set()
    monkeypatch.setattr(responder, "_timed_check", tc)
    monkeypatch.setattr(responder.turns, "flush", lambda: None)
    monkeypatch.setattr(responder, "_ticker", None)
    responder._kicked.clear()
    responder.start_ticker(tmp_path)
    for _ in range(50):
        if len(whys) >= 2:
            break
        time.sleep(0.02)
    assert whys[:2] == ["tick", "turn-chunk"] and responder.ticker_running()


def test_prerender_serves_buffer_once(monkeypatch):
    import io
    monkeypatch.setattr(speak, "tts_url", lambda: "http://x")
    calls = []

    class R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass
    monkeypatch.setattr(speak, "open_tts", lambda it: calls.append(it["id"]) or R(b"RIFF" + b"a" * 40000))
    item = {"id": "p1", "text": "hi"}
    speak.prerender(item)
    r = speak.take_prerender(item)
    out = b""
    while True:
        b = r.read(8192)
        if not b:
            break
        out += b
    assert out.startswith(b"RIFF") and len(out) == 40004 and calls == ["p1"]
    assert speak.take_prerender(item) is None  # served once, then dropped


def test_prerender_failure_falls_back(monkeypatch):
    monkeypatch.setattr(speak, "tts_url", lambda: "http://x")

    def boom(it):
        raise OSError("tts down")
    monkeypatch.setattr(speak, "open_tts", boom)
    item = {"id": "p2", "text": "hi"}
    speak.prerender(item)
    time.sleep(0.1)
    assert speak.take_prerender(item) is None


def test_prerender_bounded_and_dropped(monkeypatch):
    monkeypatch.setattr(speak, "tts_url", lambda: "http://x")
    monkeypatch.setenv("OMI_TTS_PRERENDER_MAX", "2")
    ev = threading.Event()

    class Slow:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def read(self, n):
            ev.wait(2)
            return b""
    monkeypatch.setattr(speak, "open_tts", lambda it: Slow())
    for i in range(3):
        speak.prerender({"id": f"b{i}", "text": "x"})
    assert set(speak._pre) == {"b1", "b2"}
    speak.drop_prerender("b1")
    assert "b1" not in speak._pre
    ev.set()
    speak.drop_prerender("b2")
