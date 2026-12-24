"""mcp/omi-speak-mcp, tool wallach_show: over real stdio against a fake dashboard and a fake omi-ingest."""
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "mcp" / "omi-speak-mcp"
LIGHTS = ["light.living_room_lights", "light.desk"]


@pytest.fixture
def show(tmp_path):
    st = {"showing": None, "calls": [], "lights": dict.fromkeys(LIGHTS, "on"), "fail": None, "stuck": False, "said": []}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def out(self, code, body=None):
            self.send_response(code); self.end_headers()
            if body is not None:
                self.wfile.write(json.dumps(body).encode())

        def do_GET(self):
            if self.path.startswith("/v1/ha/search"):
                return self.out(200, {"entities": [{"entity_id": e, "state": s} for e, s in st["lights"].items()]})
            self.out(200, {"showing": st["showing"]})

        def do_POST(self):
            b = json.loads(self.rfile.read(int(self.headers["content-length"])))
            if self.path.startswith("/v1/speak"):
                st["said"].append(b["text"])
                return self.out(202, {"id": "x"})
            st["calls"].append((self.path, b, self.headers["authorization"]))
            if st["fail"]:
                return self.out(*st["fail"])
            if not st["stuck"]:
                st["showing"] = {"camera": b.get("camera"), "panel": b.get("panel"),
                                 "title": "K2 Pro camera" if b.get("camera") else None, "secondsLeft": b["minutes"] * 60}
            self.out(200, {"showing": st["showing"]})

        def do_DELETE(self):
            st["calls"].append((self.path, "DELETE", self.headers["authorization"]))
            st["showing"] = None; self.out(204)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    (tmp_path / "tok").write_text("t0k")
    (tmp_path / "c.json").write_text(json.dumps({"ingest_url": url, "wallach_url": url, "screen_lights": LIGHTS}))

    def call(method="tools/call", name="wallach_show", **args):
        m = {"jsonrpc": "2.0", "id": 1, "method": method, "params": {"name": name, "arguments": args}}
        r = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(m) + "\n", capture_output=True, text=True, timeout=20,
                           env={"OMI_MCP_CONFIG": str(tmp_path / "c.json"), "WALLACH_TOKEN_FILE": str(tmp_path / "tok"),
                                "OMI_INGEST_TOKEN_FILE": str(tmp_path / "tok")})
        d = json.loads(r.stdout)["result"]
        return d if method != "tools/call" else (d["content"][0]["text"], d.get("isError", False))
    call.st, call.env = st, tmp_path
    yield call
    srv.shutdown()


def test_listed_with_the_other_tools(show):
    names = [t["name"] for t in show("tools/list")["tools"]]
    assert "wallach_show" in names and {"speak", "ha_call", "ha_search", "mode", "ask"} <= set(names)


def test_camera_five_minutes_by_default(show):
    text, err = show(what="K2 camera")
    assert not err and json.loads(text) == {"showing": "live video, K2 Pro camera", "seconds_left": 300,
                                            "screen": "on (its room lights are on)"}
    assert show.st["calls"] == [("/api/wallach/spotlight", {"camera": "k2", "minutes": 5}, "Bearer t0k")]


@pytest.mark.parametrize("panel", ["health", "bob", "downloads", "jellyfin", "printers", "music"])
def test_panels(show, panel):
    text, err = show(what=panel, minutes=30)
    assert not err and json.loads(text)["showing"] == f"the {panel} panel"
    assert show.st["calls"][0][1] == {"panel": panel, "minutes": 30}


@pytest.mark.parametrize("args", [
    {"what": "saturn-camera"}, {"what": "Saturn 4 Ultra"}, {"what": "saturn"}, {"what": "https://example.com"},
    {"what": "card"}, {"what": ""}, {}, {"what": "asks"}, {"what": "k2-camera", "minutes": 31},
    {"what": "k2-camera", "minutes": 0}, {"what": "k2-camera", "minutes": "nan"}, {"what": "k2-camera", "minutes": "soon"}])
def test_refused_without_any_call(show, args):
    text, err = show(**args)
    assert err and text.startswith("Not shown") and show.st["calls"] == []
    if "saturn" in str(args).lower():
        assert "two video slots" in text


def test_extra_fields_are_not_passed_on(show):
    show(what="music", title="hello", url="http://x", image="chart-cpu")
    assert show.st["calls"][0][1] == {"panel": "music", "minutes": 5}


def test_clear_and_status(show):
    assert show(what="status") == ("Nothing special is showing, just the normal page.", False)
    show(what="k2-camera")
    assert "K2 Pro camera" in show(what="status")[0]
    assert show(what="clear") == ("Cleared: the normal page is back.", False)
    assert show.st["showing"] is None


def test_failure_is_never_reported_as_showing(show):
    show.st["fail"] = (400, {"problem": "unknown camera"})
    assert show(what="k2-camera") == ("Failed: unknown camera.", True)
    show.st["fail"] = (401, None)
    assert show(what="k2-camera") == ("Failed: the dashboard answered 401.", True)
    show.st["fail"], show.st["stuck"] = None, True
    assert show(what="k2-camera")[1]


def test_screen_asleep_is_said(show):
    show.st["lights"] = dict.fromkeys(LIGHTS, "off")
    assert "asleep" in json.loads(show(what="k2-camera")[0])["screen"]
    show.st["lights"] = {LIGHTS[0]: "off", LIGHTS[1]: "unavailable"}
    assert json.loads(show(what="k2-camera")[0])["screen"].startswith("unknown")


def session(show, *calls):
    """Several calls in one server process; a number is a pause in seconds. -> the texts returned."""
    import time
    p = subprocess.Popen([sys.executable, str(SCRIPT)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                         env={"OMI_MCP_CONFIG": str(show.env / "c.json"), "WALLACH_TOKEN_FILE": str(show.env / "tok"),
                              "OMI_INGEST_TOKEN_FILE": str(show.env / "tok")})
    n = 0
    for c in calls:
        if isinstance(c, (int, float)):
            for _ in range(n): p.stdout.readline()
            n = 0; time.sleep(c); continue
        n += 1
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": n, "method": "tools/call",
                                  "params": {"name": c[0], "arguments": c[1]}}) + "\n"); p.stdin.flush()
    out = [json.loads(p.stdout.readline())["result"]["content"][0]["text"] for _ in range(n)]
    p.stdin.close(); p.wait(5)
    return out


SAY = ("speak", {"text": "Showing it now.", "device": "voice-pe-test"})
K2 = ("wallach_show", {"what": "k2-camera"})


def test_a_line_written_before_a_failed_result_is_not_spoken(show):
    out = session(show, ("wallach_show", {"what": "k2-camera", "minutes": 45}), SAY)
    assert out[1].startswith("NOT SPOKEN") and "at most 30" in out[1] and show.st["said"] == []


def test_same_step_line_is_held_when_the_screen_is_asleep_but_not_when_it_shows(show):
    session(show, K2, SAY)
    assert show.st["said"] == ["Showing it now."]
    show.st["lights"] = dict.fromkeys(LIGHTS, "off")
    assert "asleep" in session(show, K2, SAY)[1] and len(show.st["said"]) == 1


def test_after_reading_the_failure_it_may_speak(show):
    show.st["fail"] = (400, {"problem": "no"})
    session(show, K2, 0.5, ("speak", {"text": "That did not work.", "device": "voice-pe-test"}))
    assert show.st["said"] == ["That did not work."]


def test_voice_server_forces_the_caller_and_the_domains(show):
    import os
    def run(voice, name, args):
        m = {"jsonrpc": "2.0", "id": 1, "method": "tools/call" if name else "tools/list", "params": {"name": name, "arguments": args}}
        r = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(m) + "\n", capture_output=True, text=True, timeout=20,
                           env={"OMI_MCP_CONFIG": str(show.env / "c.json"), "OMI_INGEST_TOKEN_FILE": str(show.env / "tok"), **({"OMI_MCP_VOICE": "1"} if voice else {})})
        return json.loads(r.stdout)["result"]
    assert "ask" not in [t["name"] for t in run(True, None, {})["tools"]] and "ask" in [t["name"] for t in run(False, None, {})["tools"]]
    run(True, "ha_call", {"domain": "homeassistant", "service": "restart", "agent": "main", "session_key": "agent:main:main"})
    assert show.st["calls"][-1][1] == {"domain": "homeassistant", "service": "restart", "agent": "voice"}
    n = len(show.st["calls"])
    for d in ("notify", "shell_command", "rest_command", "mqtt", "automation", "hassio", "", "Notify "):
        assert run(True, "ha_call", {"domain": d, "service": "x", "agent": "main"})["isError"]
    assert run(True, "ask", {"text": "x"})["isError"] and len(show.st["calls"]) == n
