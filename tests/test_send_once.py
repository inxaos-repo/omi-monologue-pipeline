"""2026-12-25 14:06: an announcement was sent to Home Assistant twice, 5 s apart, because it answers only when the clip has been played, and Damon heard it twice.
A stand-in Home Assistant that answers late, never, or no, and counts what it gets over both ways in."""
import base64
import hashlib
import http.client
import json
import struct
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from omi_pipeline import garage, haact, hawire, media
from test_send_mcp import mcp_tool  # noqa: F401


class HA:
    def __init__(self):
        self.ws, self.rest, self.delay, self.mode, self.ws_up = [], [], 0.0, "ok", True
        me = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a): pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0); me.rest.append((self.path, json.loads(self.rfile.read(n) or b"{}")))
                time.sleep(me.delay)
                b = b"[]"; self.send_response(500 if me.mode == "refuse" else 200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

            def do_GET(self):
                self.close_connection = True
                if not me.ws_up:
                    self.send_response(503); self.send_header("Content-Length", "0"); self.end_headers(); return
                k = base64.b64encode(hashlib.sha1((self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
                self.wfile.write(f"HTTP/1.1 101 x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {k}\r\n\r\n".encode())
                self.out({"type": "auth_required"})
                try:
                    while True:
                        m = self.take()
                        if m["type"] == "auth":
                            self.out({"type": "auth_ok"}); continue
                        if m["type"] == "ping":
                            self.out({"id": m["id"], "type": "pong"}); continue
                        me.ws.append(f"{m['domain']}.{m['service']}")
                        if me.mode == "hang up":
                            return
                        if me.mode == "chatter":
                            for _ in range(30):
                                time.sleep(0.05); self.out({"id": 999, "type": "event"})
                        time.sleep(me.delay)
                        self.out({"id": m["id"], "type": "result", "success": me.mode != "refuse", **({"error": {"code": "x", "message": "no"}} if me.mode == "refuse" else {"result": {"context": {"id": "c1"}}})})
                except (OSError, struct.error, IndexError):
                    pass

            def out(self, o):
                b = json.dumps(o).encode(); self.wfile.write(bytes([0x81]) + (bytes([len(b)]) if len(b) < 126 else bytes([126]) + struct.pack("!H", len(b))) + b); self.wfile.flush()

            def take(self):
                h = self.rfile.read(2); n = h[1] & 127
                if n == 126:
                    n = struct.unpack("!H", self.rfile.read(2))[0]
                k = self.rfile.read(4); return json.loads(bytes(c ^ k[i % 4] for i, c in enumerate(self.rfile.read(n))))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H); self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def got(self):
        return len(self.ws) + len(self.rest)


@pytest.fixture
def ha(monkeypatch, tmp_path):
    h = HA(); monkeypatch.setenv("OMI_HASS_URL", f"http://127.0.0.1:{h.srv.server_port}"); monkeypatch.setenv("OMI_HASS_TOKEN", "t"); monkeypatch.setenv("OMI_TELEMETRY_DIR", str(tmp_path))
    monkeypatch.setenv("OMI_HASS_TIMEOUT_S", "0.3"); monkeypatch.setenv("OMI_HASS_SLOW_S", "1.5"); monkeypatch.setattr(haact, "states", lambda *a, **k: []); haact._ws_drop()
    yield h
    haact._ws_drop(); h.srv.shutdown()


ANNOUNCE = ("music_assistant", "play_announcement", {"url": "http://x/a.mp3"})
ANY = [ANNOUNCE, ("media_player", "media_next_track", {}), ("media_player", "volume_up", {}), ("light", "toggle", {}), ("switch", "turn_on", {})]


@pytest.mark.parametrize("d,s,data", ANY)
@pytest.mark.parametrize("persist", ["1", "0"])
def test_never_sent_twice_when_the_answer_is_late(ha, monkeypatch, d, s, data, persist):
    monkeypatch.setenv("OMI_HA_WS_PERSIST", persist); ha.delay = 2.5
    r = haact.call(d, s, dict(data), entities=["x.y"], agent="main"); time.sleep(0.3)
    assert ha.got == 1 and r["unknown"] and r["sent"] and not r["ok"] and r["error"].startswith("SENT, RESULT UNKNOWN") and "Don't send it again" in r["error"]


def test_a_blocking_service_gets_the_time_it_needs(ha):
    ha.delay = 0.9; r = haact.call(*ANNOUNCE, entities=["media_player.y"], agent="main"); assert r["ok"] and r["context_id"] == "c1" and ha.got == 1


def test_an_announcement_does_not_hold_up_another_player(ha):
    ha.delay = 1.0; t = threading.Thread(target=haact.call, args=ANNOUNCE, kwargs={"entities": ["media_player.y"], "agent": "main"}); t.start(); time.sleep(0.2)
    ha.delay = 0; t0 = time.time(); assert haact.call("media_player", "media_pause", {}, entities=["media_player.z"], agent="main")["ok"] and time.time() - t0 < 0.3; t.join()


def test_on_the_same_player_it_goes_after_it(ha):
    """Music Assistant would throw it away and say it worked: test_during_a_clip.py."""
    ha.delay = 1.0; t = threading.Thread(target=haact.call, args=ANNOUNCE, kwargs={"entities": ["media_player.y"], "agent": "main"}); t.start(); time.sleep(0.2)
    ha.delay = 0; t0 = time.time(); assert haact.call("media_player", "media_pause", {}, entities=["media_player.y"], agent="main")["ok"] and time.time() - t0 > 0.7 and not t.is_alive()


@pytest.mark.parametrize("mode,unknown", [("hang up", True), ("refuse", None), ("chatter", True)])
def test_hung_up_refused_or_only_other_news(ha, mode, unknown):
    haact._ws_conn(5.0)  # connected before the clock runs: a slow test machine must not take the other way, which is right when nothing was sent
    ha.mode = mode; r = haact.call("light", "toggle", {}, entities=["light.a"], agent="main"); assert ha.got == 1 and not r["ok"] and r.get("unknown") == unknown
    ha.mode = "ok"; assert haact.call("light", "toggle", {}, entities=["light.a"], agent="main")["ok"] and ha.got == 2  # and the next one works


def test_never_sent_goes_the_other_way_once(ha):
    ha.ws_up = False; assert haact.call("light", "toggle", {}, entities=["light.a"], agent="main")["ok"] and len(ha.rest) == 1 and not ha.ws


@pytest.mark.parametrize("d,s,data", ANY)
def test_the_other_way_is_not_repeated_either(ha, d, s, data):
    ha.ws_up = False; ha.delay = 2.5; r = haact.call(d, s, dict(data), entities=["x.y"], agent="main"); assert r["unknown"] and len(ha.rest) == 1


def test_the_other_way_refused_is_a_plain_failure(ha):
    ha.ws_up = False; ha.mode = "refuse"; r = haact.call("light", "toggle", {}, entities=["light.a"], agent="main"); assert not r["ok"] and "unknown" not in r and len(ha.rest) == 1


def test_not_reachable_at_all_is_a_plain_failure(ha, monkeypatch):
    monkeypatch.setenv("OMI_HASS_URL", "http://127.0.0.1:9"); r = haact.call("light", "toggle", {}, entities=["light.a"], agent="main"); assert not r["ok"] and "unknown" not in r


def test_a_quick_command_says_what_is_known(ha, monkeypatch):
    ha.delay = 2.5; p = {"entity_id": "media_player.a", "state": "playing", "attributes": {}}
    monkeypatch.setattr(media, "resolve", lambda *a, **k: p); r = media.execute({"cmd": "media_next_track"}); assert ha.got == 1 and "sent that" in r["spoken"]


def test_the_tool_passes_it_on_as_no_error(mcp_tool):
    mod, box = mcp_tool; box["r"] = {"ok": False, "sent": True, "unknown": True, "error": haact.SENT}
    assert mod.ha_tool("ha_call", {"domain": "light", "service": "toggle"}) == (haact.SENT, False)
    box["r"] = TimeoutError("timed out"); text, err = mod.ha_tool("ha_call", {"domain": "light", "service": "toggle"}); assert not err and text.startswith("SENT, RESULT UNKNOWN")


@pytest.mark.parametrize("name,words", [("ha_call", "SENT, RESULT UNKNOWN"), ("music_move", "STILL RUNNING")])
@pytest.mark.parametrize("err", [ConnectionResetError("reset"), http.client.RemoteDisconnected("gone"), http.client.IncompleteRead(b"{"), BrokenPipeError()])
def test_the_tool_when_the_connection_breaks(mcp_tool, err, name, words):
    mod, box = mcp_tool; box["r"] = err; text, bad = mod.ha_tool(name, {"domain": "light", "service": "toggle", "target": "loft"}); assert text.startswith(words) and not bad


def test_the_tool_when_nothing_was_reached(mcp_tool):
    mod, box = mcp_tool; box["r"] = urllib.error.URLError(ConnectionRefusedError())
    with pytest.raises(urllib.error.URLError):  # the caller says that it failed
        mod.ha_tool("ha_call", {"domain": "light", "service": "toggle"})


@pytest.mark.parametrize("after,ok,words", [([("opening", 40), ("open", 100)], True, "is open"), ([("closed", 0)], False, "did not move"), ([("opening", 20), ("closing", 10)], False, "reversed"),
                                            ([("unavailable", None)], False, "command was sent"), ([("opening", 50)], False, "still opening")])
def test_the_garage_door_tells_when_home_assistant_does_not(after, ok, words):
    """A stand-in door."""
    seen, t, last = iter([("closed", 0), *after]), [0.0], [None]

    def read(e):
        last[0] = next(seen, last[0]); return last[0]
    r = garage.move("open_cover", "cover.x", lambda: {"ok": False, "sent": True, "unknown": True, "error": haact.SENT}, read=read, sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
    assert r["ok"] == ok and words in r["message"] and "failed" not in r["message"] and not {"unknown", "sent", "error"} & set(r)


def test_a_refused_garage_door_is_a_failure():
    r = garage.move("open_cover", "cover.x", lambda: {"ok": False, "error": "no"}, read=lambda e: ("closed", 0), sleep=lambda s: None); assert "failed" in r["message"]
