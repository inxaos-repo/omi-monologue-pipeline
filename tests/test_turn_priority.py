"""Wake-turn audio jumps the serial STT queue and dispatches without waiting for the ticker (2026-12-09)."""
import threading

from omi_pipeline import ingest, responder
from omi_pipeline.watcher import TURN_SUFFIX, Watcher


def test_store_marks_turn_and_eou(tmp_path):
    a = ingest.store(tmp_path, b"x", "ogg", "omi-phone", 1796842697, turn=True)
    b = ingest.store(tmp_path, b"x", "ogg", "omi-phone", 1796842700, eou=True)
    c = ingest.store(tmp_path, b"x", "ogg", "omi-phone", 1796842710)
    assert a.with_name(a.name + TURN_SUFFIX).exists()
    assert b.with_name(b.name + TURN_SUFFIX).exists()
    assert not c.with_name(c.name + TURN_SUFFIX).exists()
    assert ingest.TURN_SUFFIX == TURN_SUFFIX
    assert ingest._turn({"wake_ms": "1796842697805"}) and not ingest._turn({})


def test_turn_chunks_scan_before_ambient_backlog(tmp_path):
    for n in ("omi-p-20261209-105746.ogg", "omi-p-20261209-105820-2.ogg", "omi-p-20261209-105830.ogg"):
        (tmp_path / n).write_bytes(b"amb")
    for n in ("omi-p-20261209-105817.ogg", "omi-p-20261209-105820.ogg"):
        (tmp_path / n).write_bytes(b"turn")
        (tmp_path / (n + TURN_SUFFIX)).write_text("1")
    order = []
    w = Watcher(tmp_path, lambda f: order.append(f.name) or {"status": "transcribed"}, settle=0, atomic=True)
    w.scan()
    assert order[:2] == ["omi-p-20261209-105817.ogg", "omi-p-20261209-105820.ogg"]
    assert order[2:] == ["omi-p-20261209-105746.ogg", "omi-p-20261209-105820-2.ogg", "omi-p-20261209-105830.ogg"]


def test_kick_runs_check_now(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_ANSWER_ENABLED", "1")
    calls = []
    monkeypatch.setattr(responder, "check", lambda a: calls.append(a) or [{"x": 1}])
    assert responder.kick(tmp_path) == [{"x": 1}] and calls == [tmp_path]


def test_kick_while_check_running_wakes_ticker(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_ANSWER_ENABLED", "1")
    monkeypatch.setattr(responder, "check", lambda a: [])
    responder._kicked.clear()
    with responder._check_lock:  # ticker mid-check: kick must not block the watcher
        assert responder.kick(tmp_path) == []
    assert responder._kicked.is_set()
    responder._kicked.clear()


def test_kick_disabled_noop(tmp_path, monkeypatch):
    monkeypatch.delenv("OMI_ANSWER_ENABLED", raising=False)
    monkeypatch.setattr(responder, "check", lambda a: (_ for _ in ()).throw(AssertionError))
    assert responder.kick(tmp_path) == []
