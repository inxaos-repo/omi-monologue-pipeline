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
    st = {"showing": None, "calls": [], "lights": dict.fromkeys(LIGHTS, "on"), "fail": None, "stuck": False}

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
    call.st = st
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
