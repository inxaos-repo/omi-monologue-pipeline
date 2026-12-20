"""Tier A latency: keep-alive ingest, concurrent fast-action speech, event-driven dictation hold."""
import http.client
import threading
import time

import pytest

from omi_pipeline import ingest, ledger, media, responder


@pytest.fixture
def srv(tmp_path):
    s = ingest.make_server(tmp_path, "127.0.0.1", 0, token="s3cret")
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s.server_address[1]
    s.shutdown()


def test_keepalive_reuses_connection_and_drains_unread_bodies(srv):
    c = http.client.HTTPConnection("127.0.0.1", srv, timeout=5)
    c.request("GET", "/healthz")
    r = c.getresponse(); assert r.status == 200 and r.read() == b"ok"
    assert r.version == 11 and not r.will_close
    sock = c.sock
    # unauthorized POST with a body the route never reads: must be drained, connection stays usable
    c.request("POST", "/v1/segment?device=x", body=b"z" * 5000, headers={"content-length": "5000"})
    r = c.getresponse(); r.read(); assert r.status == 401
    c.request("POST", "/v1/mode", body=b"{}", headers={"authorization": "Bearer s3cret"})
    r = c.getresponse(); r.read(); assert r.status < 500
    c.request("GET", "/healthz")
    r = c.getresponse(); assert r.read() == b"ok"
    assert c.sock is sock  # same TCP connection the whole time


def test_speak_next_204_has_length(srv):
    c = http.client.HTTPConnection("127.0.0.1", srv, timeout=5)
    c.request("GET", "/v1/speak/next?device=t&wait=0", headers={"authorization": "Bearer s3cret"})
    r = c.getresponse(); r.read()
    if r.status == 204:
        assert r.getheader("content-length") == "0"
    c.request("GET", "/healthz")
    assert c.getresponse().read() == b"ok"


def test_capped_reader_never_reads_past_body():
    import io
    raw = io.BytesIO(b"abcdefNEXT")
    b = ingest._Capped(raw, 6)
    assert b.read() == b"abcdef" and b.read(10) == b"" and raw.read() == b"NEXT"


@pytest.fixture
def said(monkeypatch):
    out = []
    monkeypatch.setattr(responder, "_say", lambda d, t, s: out.append((round(time.time(), 2), t, s)))
    monkeypatch.setattr(responder.turns, "mark", lambda *a, **k: None)
    return out


def test_fast_action_speaks_own_result_when_quick(said):
    r = responder._act_and_say(lambda: {"ok": True, "spoken": "Paused."}, "Paused.", "d", "voice-media")
    assert r["ok"] and [t for _, t, _ in said] == ["Paused."]


def test_slow_action_acks_within_300ms_then_silent_on_success(said):
    t0 = time.time()
    r = responder._act_and_say(lambda: (time.sleep(0.8), {"ok": True, "spoken": "Skipped."})[1],
                               "Skipped.", "d", "voice-media")
    assert len(said) == 1 and said[0][0] - t0 < 0.5 and r["provisional"] == "Skipped."


def test_slow_action_failure_speaks_correction(said):
    responder._act_and_say(lambda: (time.sleep(0.5), {"ok": False, "spoken": "Couldn't reach the player."})[1],
                           "Paused.", "d", "voice-media")
    assert [t for _, t, _ in said] == ["Paused.", "Couldn't reach the player."]
    assert said[1][2] == "voice-media-correction"


def test_slow_action_already_speaks_correction(said):
    responder._act_and_say(lambda: (time.sleep(0.5), {"ok": True, "already": "x", "spoken": "It's already playing."})[1],
                           "Playing.", "d", "voice-media")
    assert [t for _, t, _ in said][-1] == "It's already playing."


def test_no_provisional_waits_for_result(said):
    responder._act_and_say(lambda: (time.sleep(0.5), {"ok": True, "spoken": "Volume 40."})[1], None, "d", "v")
    assert [t for _, t, _ in said] == ["Volume 40."]


def test_media_provisional():
    assert media.provisional({"cmd": "pause"}) == "Paused."
    assert media.provisional({"cmd": "volume_set", "level": 30}) == "Volume 30."
    assert media.provisional({"cmd": "volume_up"}) is None


def test_hold_skipped_on_eou_without_telegram(monkeypatch):
    monkeypatch.setenv("OMI_DICTATION_HOLD_S", "0.5")
    ledger._reset_dictation()
    assert responder._hold_s({"endpoint_reason": "eou"}) == 0.0
    assert responder._hold_s({"endpoint_reason": "silence"}) == 0.5
    ledger._tg.append({"text": "hi", "ts": time.time()})
    assert responder._hold_s({"endpoint_reason": "eou"}) == 0.5
    ledger._reset_dictation()


def test_wait_cancelled_returns_early_on_cancel():
    ledger._reset_dictation()
    ledger._vturns["k"] = {"device": "d", "text": "turn off the lights please now", "ts": time.time(),
                           "turn_id": None, "chunks": ["c1"], "cancelled": None}
    def fire():
        time.sleep(0.1)
        ledger.telegram("turn off the lights please now", time.time(), [])
    threading.Thread(target=fire).start()
    t0 = time.time()
    assert ledger.wait_cancelled("k", 2.0) == "dictation"
    assert time.time() - t0 < 1.0
    t0 = time.time()
    assert ledger.wait_cancelled("nope", 0.2) is None and 0.15 < time.time() - t0 < 0.5
    ledger._reset_dictation()
