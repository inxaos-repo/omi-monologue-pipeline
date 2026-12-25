"""Guest mode goes on while Bob's list is on a screen."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from omi_pipeline import guests, mode, screens
from test_room import env  # noqa: F401


@pytest.fixture
def dash(monkeypatch, env):  # noqa: F811
    st = {"wallach": {}, "ecaz": {}, "deleted": [], "down": 0, "stuck": False, "auth": set()}

    class H(BaseHTTPRequestHandler):
        def _do(self):
            s = parse_qs(urlparse(self.path).query)["screen"][0]; st["auth"].add(self.headers["Authorization"])
            if st["down"]:
                st["down"] -= 1; self.send_response(503); self.end_headers(); return
            if self.command == "DELETE":
                st["deleted"].append(s)
                if not st["stuck"]:
                    st[s] = {}
            b = json.dumps({**({"showing": st[s]} if st[s] else {}), "screen": st.get("other") or s, "online": True}).encode(); self.send_response(200); self.end_headers(); self.wfile.write(b)
        do_GET = do_DELETE = _do

        def log_message(self, *a): pass
    srv = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("OMI_SCREENS_URL", f"http://127.0.0.1:{srv.server_port}"); monkeypatch.setenv("OMI_SCREENS_TOKEN", "tok"); monkeypatch.setenv("OMI_ONE_BRAIN", "*")
    real = screens._run; monkeypatch.setattr(screens, "_run", lambda: real((0, 0.05, 0.05, 0.05)))
    st["tg"] = env

    def on(how="set"):
        guests.set_on(True, "voice") if how == "set" else mode.command("guest mode on", "voice")
        for t in threading.enumerate():
            if t.name == "clear-lists":
                t.join(5)
    st["on"] = on
    yield st
    guests.set_on(False, "telegram"); srv.shutdown()


@pytest.mark.parametrize("screen", ["wallach", "ecaz"])
def test_the_list_goes_and_nothing_is_said_about_it(dash, screen):
    dash[screen] = {"list": True, "title": "x"}; dash["on"](); assert dash["deleted"] == [screen] and dash["tg"] == [] and dash["auth"] == {"Bearer tok"}


@pytest.mark.parametrize("what", [{}, {"panel": "downloads"}, {"camera": "k2"}, {"observer": True}, {"list": False, "panel": "seerr"}])
def test_anything_else_stays(dash, what):
    dash["wallach"] = what; dash["on"](); assert dash["deleted"] == []


def test_a_short_outage(dash):
    dash["down"] = 2; dash["ecaz"] = {"list": True}; dash["on"](); assert dash["deleted"] == ["ecaz"] and dash["tg"] == []


@pytest.mark.parametrize("how", ["down", "stuck"])
def test_one_that_cannot_be_cleared_is_reported_once(dash, how):
    dash["wallach"] = {"list": True}; dash[how] = 99 if how == "down" else True; dash["on"]()
    assert len(dash["tg"]) == 1 and "couldn't check or clear your list on Wallach" in dash["tg"][0]


def test_an_answer_about_something_else_is_no_all_clear(dash):
    dash["other"] = "x"; dash["on"](); assert len(dash["tg"]) == 1


def test_turning_it_off_clears_nothing(dash):
    dash["wallach"] = {"list": True}; guests.set_on(False, "telegram"); assert dash["deleted"] == [] and not [t for t in threading.enumerate() if t.name == "clear-lists"]


def test_guest_mode_goes_on_without_the_setting_or_the_dashboard(dash, monkeypatch, capsys):
    monkeypatch.delenv("OMI_SCREENS_TOKEN"); assert guests.set_on(True, "voice") and "stays until its time is up" in capsys.readouterr().out
