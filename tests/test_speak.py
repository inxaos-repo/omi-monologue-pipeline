"""Speech output path: queue -> long-poll -> streamed PCM from a fake Higgs."""
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from omi_pipeline import ingest, metrics, speak

TOKEN = "t0k"


class FakeHiggs(BaseHTTPRequestHandler):
    seen = []

    def do_POST(self):
        FakeHiggs.seen.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
        self.send_response(200)
        self.send_header("content-type", "application/octet-stream")
        self.end_headers()
        for _ in range(3):
            self.wfile.write(b"\x01\x00" * 2400)
            self.wfile.flush()

    def log_message(self, *a):
        pass


def _serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def env(tmp_path, monkeypatch):
    higgs = _serve(FakeHiggs)
    monkeypatch.setenv("OMI_TTS_URL", f"http://127.0.0.1:{higgs.server_port}/v1/audio/speech")
    metrics.reset()
    srv = ingest.make_server(tmp_path, "127.0.0.1", 0, token=TOKEN)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    higgs.shutdown()


def _req(url, method="GET", body=None, auth=True):
    h = {"authorization": f"Bearer {TOKEN}"} if auth else {}
    if body is not None:
        body = json.dumps(body).encode()
        h["content-type"] = "application/json"
    r = urllib.request.Request(url, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def test_speak_roundtrip(env):
    st, body, _ = _req(f"{env}/v1/speak?device=pixel", "POST", {"text": "Hello  boss"})
    assert st == 202
    item_id = json.loads(body)["id"]
    st, body, _ = _req(f"{env}/v1/speak/next?device=pixel&wait=1")
    assert st == 200
    item = json.loads(body)
    assert item["id"] == item_id and item["text"] == "Hello boss" and item["voice"] == "bob"
    st, audio, h = _req(env + item["audio"])
    assert st == 200 and len(audio) == 3 * 4800 and h["x-sample-rate"] == "24000"
    req = FakeHiggs.seen[-1]
    assert req["stream"] is True and req["response_format"] == "pcm" and req["voice"] == "bob"
    assert req["seed"] == 1234 and "extra_params" not in req
    st, _, _ = _req(f"{env}/v1/speak/played?device=pixel", "POST", {"id": item_id, "ttfa_ms": 400, "played_ms": 900})
    assert st == 200
    st, _, _ = _req(f"{env}/v1/speak/next?device=pixel&wait=0")
    assert st == 204


def test_speak_auth_and_validation(env):
    assert _req(f"{env}/v1/speak/test?device=p", "POST", {}, auth=False)[0] == 401
    assert _req(f"{env}/v1/speak/next?device=p&wait=0", auth=False)[0] == 401
    assert _req(f"{env}/v1/speak?device=p", "POST", {"text": ""})[0] == 400
    assert _req(f"{env}/v1/speak?device=p", "POST", {"text": "word " * 1000})[0] == 202  # shortened, not refused: test_long_speech.py
    assert _req(f"{env}/v1/speak/test?device=p", "POST", {})[0] == 202
    assert _req(f"{env}/v1/speak/next?device=other&wait=0")[0] == 204
    assert _req(f"{env}/v1/speak/next?device=p&wait=0")[0] == 200


def test_expiry(monkeypatch):
    monkeypatch.setenv("OMI_SPEAK_TTL_S", "0")
    speak.enqueue("exp", "stale")
    import time
    time.sleep(0.01)
    assert speak.next_item("exp", 0) is None


def test_pcm_stream_decodes_sse():
    import base64, io
    from omi_pipeline import speak

    pcm = bytes(range(10))
    sse = (b"event: speech.audio.delta\ndata: " + json.dumps({"type": "speech.audio.delta", "audio": base64.b64encode(pcm[:5]).decode()}).encode()
           + b"\n\nevent: speech.audio.delta\ndata: " + json.dumps({"type": "speech.audio.delta", "audio": base64.b64encode(pcm[5:]).decode()}).encode()
           + b"\n\nevent: speech.audio.done\ndata: {\"type\":\"speech.audio.done\"}\n\n")

    class R(io.BytesIO):
        headers = {"content-type": "text/event-stream; charset=utf-8"}

    out = b""
    with speak.PcmStream(R(sse)) as s:
        while c := s.read(8192):
            out += c
    assert out == pcm


def test_sampling_env(monkeypatch):
    monkeypatch.setenv("OMI_TTS_TEMPERATURE", "0.1")
    monkeypatch.setenv("OMI_TTS_TOP_P", "")
    monkeypatch.setenv("OMI_TTS_TOP_K", "junk")
    monkeypatch.setenv("OMI_TTS_SEED", "")
    assert speak.sampling() == {"extra_params": {"temperature": 0.1}}


def test_played_records_window(env, tmp_path):
    from omi_pipeline import playback
    st, body, _ = _req(f"{env}/v1/speak?device=pixel", "POST", {"text": "Hello boss"})
    item_id = json.loads(body)["id"]
    st, _, _ = _req(f"{env}/v1/speak/played?device=pixel", "POST",
                    {"id": item_id, "ttfa_ms": 400, "played_ms": 900, "started_at_ms": 1800000000000, "audio_ms": 2000})
    assert st == 200
    ws = playback.overlapping(tmp_path, "pixel", 1800000000.0, 1800000001.0)
    assert ws and ws[0]["text"] == "Hello boss" and ws[0]["end"] == 1800000002.0


def test_ha_endpoints(env, monkeypatch):
    """/v1/ha/call over HTTP: gated call refused with APPROVAL NEEDED; normal call logged as bob_main."""
    from omi_pipeline import haact
    monkeypatch.setenv("OMI_HASS_URL", "http://ha"), monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    monkeypatch.setattr(haact, "_default_call", lambda d, s, data, tgt: {"context": {"id": "ctxH"}})
    assert _req(f"{env}/v1/ha/call", "POST", {"domain": "lock", "service": "unlock"}, auth=False)[0] == 401
    st, body, _ = _req(f"{env}/v1/ha/call", "POST", {"domain": "lock", "service": "unlock", "entity_id": "lock.front", "agent": "main"})
    r = json.loads(body)
    assert st == 200 and r["gated"] and r["approval"].startswith("APPROVAL NEEDED")
    st, body, _ = _req(f"{env}/v1/ha/call", "POST", {"domain": "light", "service": "turn_off",
                                                     "entity_id": "light.office", "agent": "main"})
    assert st == 200 and json.loads(body)["context_id"] == "ctxH"
    st, body, _ = _req(f"{env}/v1/ha/actions?limit=5")
    rows = json.loads(body)["actions"]
    assert [x["source"] for x in rows] == ["bob_main", "bob_main"] and rows[0]["context_id"] == "ctxH"
