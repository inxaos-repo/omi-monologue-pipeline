"""Which screen: the one in the speaker's room, unless one is named. Real MCP server, real omi-ingest, a fake dashboard as agreed with the page side."""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from omi_pipeline import haact, hagate, responder, room
from test_room import TOKEN, Gateway, env, srv  # noqa: F401

SCRIPT = Path(__file__).parents[1] / "mcp" / "omi-speak-mcp"
PE, PINE, PHONE = "voice-pe-t1a2b3c4d", "pinevoice-t1a2b3c4d", "omi-phone"


def setup(mp, pine):
    mp.setenv("OMI_ONE_BRAIN", "*"); mp.setenv("OMI_PRIVATE_DEVICES", "omi-phone,voice-pe,pinevoice")
    mp.setenv("OMI_ROOM_SPEAKERS", json.dumps({"voice-pe": {"screen": "wallach"}, "pinevoice": {"satellite": "assist_satellite.p", "name": "PineVoice", "screen": pine}}))


@pytest.fixture
def dash(srv, tmp_path, monkeypatch):  # noqa: F811
    st = {"wallach": None, "ecaz": None, "online": {"wallach": True, "ecaz": True}, "new": True, "calls": [], "vanish": False}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def go(self):
            q = parse_qs(urlparse(self.path).query).get("screen", [None])[0]
            named, sc = (q, q or "wallach") if st["new"] else (None, "wallach")  # an old dashboard ignores the parameter
            b = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"null")
            code = 200
            if self.command != "GET":
                st["calls"].append((self.command, q, b))
                if b and b.get("camera") and sc == "ecaz":
                    return self.out(400, {"problem": "ecaz does not show cameras"})
                if self.command == "POST" and named and (not st["online"][sc] or st["vanish"]):
                    return self.out(409, {"problem": f"{sc} is offline"})
                st[sc] = None if self.command == "DELETE" else {"camera": b.get("camera"), "panel": b.get("panel"), "list": b.get("list"), "title": "K2 Pro camera" if b.get("camera") else None, "secondsLeft": b["minutes"] * 60}
            self.out(code, {"showing": st[sc], **({"screen": sc, "online": st["online"][sc]} if st["new"] else {})})

        def out(self, c, o):
            d = json.dumps(o).encode(); self.send_response(c); self.send_header("content-length", str(len(d))); self.end_headers(); self.wfile.write(d)
        do_GET = do_POST = do_DELETE = go

    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    (tmp_path / "tok").write_text(TOKEN)
    (tmp_path / "c.json").write_text(json.dumps({"ingest_url": srv, "wallach_url": f"http://127.0.0.1:{s.server_address[1]}"}))
    setup(monkeypatch, "wallach")

    def show(what, device=None, voice=True, **a):
        m = {"id": 1, "method": "tools/call", "params": {"name": "wallach_show", "arguments": {"what": what, **({"device": device} if device else {}), **a}}}
        r = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(m) + "\n", capture_output=True, text=True, timeout=20,
                           env={"PATH": os.environ["PATH"], "OMI_MCP_CONFIG": str(show.conf), "WALLACH_TOKEN_FILE": str(tmp_path / "tok"), "OMI_INGEST_TOKEN_FILE": str(tmp_path / "tok"), **({"OMI_MCP_VOICE": "1"} if voice else {})})
        d = json.loads(r.stdout)["result"]
        return d["content"][0]["text"], d.get("isError", False)
    show.st, show.conf, show.mp = st, tmp_path / "c.json", monkeypatch
    yield show
    s.shutdown()


def where(dash):
    return {k: (dash.st[k] or {}).get("panel") or (dash.st[k] or {}).get("camera") for k in ("wallach", "ecaz")}


def test_today_both_house_speakers_and_the_phone_mean_wallach(dash):
    for dev in (PE, PINE, PHONE, "kitchen-pi"):
        text, err = dash("downloads", dev)
        assert not err and json.loads(text)["on"] == "Wallach" and where(dash) == {"wallach": "downloads", "ecaz": None}
        assert dash("clear", dev)[0] == "Cleared: the normal page is back on Wallach." and where(dash)["wallach"] is None


def test_after_the_move_pinevoice_means_ecaz(dash):
    setup(dash.mp, "ecaz")
    assert json.loads(dash("health", PINE)[0])["on"] == "the Loft screen" and where(dash) == {"wallach": None, "ecaz": "health"}
    dash("downloads", PE)
    assert where(dash) == {"wallach": "downloads", "ecaz": "health"}
    dash("clear", PINE)  # "clear it" follows the same rule
    assert where(dash) == {"wallach": "downloads", "ecaz": None}
    assert "just the normal page" in dash("status", PINE)[0] and "downloads" in dash("status", PE)[0]


def test_a_named_screen_wins(dash):
    setup(dash.mp, "ecaz")
    assert json.loads(dash("k2-camera", PINE, screen="Wallach")[0])["on"] == "Wallach" and where(dash) == {"wallach": "k2", "ecaz": None}
    dash("house", PE, screen="ecaz"); assert where(dash)["ecaz"] == "house"
    dash("clear", PE, screen="ecaz"); assert where(dash) == {"wallach": "k2", "ecaz": None}
    text, err = dash("health", PE, screen="arrakis")
    assert err and "no screen called arrakis" in text


def test_no_cameras_on_the_loft_screen(dash):
    setup(dash.mp, "ecaz")
    for a in ({"device": PINE}, {"device": PE, "screen": "ecaz"}):
        text, err = dash("k2-camera", **a)
        assert err and "the Loft screen doesn't show cameras" in text
    assert dash.st["calls"] == [] and "two video slots" in dash("saturn-camera", PINE)[0]


def test_a_panel_the_screen_does_not_have(dash):
    setup(dash.mp, "ecaz")
    assert "has no printers panel" in dash("printers", PINE)[0] and "has no house panel" in dash("house", PE)[0] and dash.st["calls"] == []


@pytest.mark.parametrize("what", ["health", "clear", "status"])
def test_offline_is_said_and_the_other_screen_is_left_alone(dash, what):
    setup(dash.mp, "ecaz")
    for off, dev, say in (("ecaz", PINE, "the Loft screen is offline"), ("wallach", PE, "Wallach is offline")):
        dash.st["online"] = {"wallach": off != "wallach", "ecaz": off != "ecaz"}
        text, err = dash(what, dev)
        assert err and say in text and "don't use another screen" in text and dash.st["calls"] == [] and where(dash) == {"wallach": None, "ecaz": None}


def test_offline_between_the_question_and_the_show(dash):
    dash.st["vanish"] = True
    assert "Wallach is offline" in dash("health", PE)[0]


def test_dashboard_from_before_the_second_screen(dash):
    dash.st["new"] = False
    setup(dash.mp, "ecaz")
    text, err = dash("health", PINE)  # it would have shown it on Wallach
    assert err and "isn't connected to the dashboard yet" in text and dash.st["calls"] == []
    assert not dash("health", PE)[1] and dash.st["calls"] == [("POST", None, {"panel": "health", "minutes": 5})]  # exactly today's call


def test_never_a_guess(dash):
    text, err = dash("health")
    assert err and "pass device" in text and dash.st["calls"] == []
    dash.conf.write_text(json.dumps({**json.loads(dash.conf.read_text()), "ingest_url": "http://127.0.0.1:1"}))
    text, err = dash("health", PINE)
    assert err and "could not find out which screen" in text and dash.st["calls"] == []
    setup(dash.mp, "eczz")


def test_a_typo_in_the_setting_shows_nothing(dash):
    setup(dash.mp, "eczz")
    assert "no screen called eczz" in dash("health", PINE)[0] and dash.st["calls"] == []


def test_main_bob_calls_as_before(dash):
    assert not dash("health", voice=False)[1] and where(dash)["wallach"] == "health"


def test_the_prompt_names_the_screen_of_the_room(monkeypatch, env):  # noqa: F811
    b = responder.OpenClawAnswer()
    for pine in ("wallach", "ecaz"):
        setup(monkeypatch, pine)
        assert "Screen in this room: Wallach." in b.prompt("Show the downloads", "", PE) and f"Screen in this room: {pine.capitalize()}." in b.prompt("Show the downloads", "", PINE)
        for dev in (PHONE, "kitchen-pi"):
            assert "Screen in this room" not in b.prompt("Show the downloads", "", dev) and room.screen(dev) is None
    monkeypatch.setenv("OMI_ONE_BRAIN", "")
    assert "omi__wallach_show with device=" in b.prompt("Show the downloads", "", PE)


# --- one automation with a templated step that someone has looked at ----------------------------------
KNOWN = "rest_command.screen_{{ want }}"


@pytest.mark.parametrize("eid,step,free", [
    ("automation.screen", {"action": KNOWN}, True),
    ("automation.other", {"action": KNOWN}, False),                                  # the same text elsewhere
    ("automation.screen", {"action": "rest_command.{{ want }}"}, False),             # another text there
    ("automation.screen", {"action": KNOWN + " "}, False),
    ("automation.screen", [{"action": KNOWN}, {"action": "lock.unlock", "target": {"entity_id": "lock.x"}}], False),
    ("automation.screen", [{"action": KNOWN}, {"action": "{{ x }}"}], False),
    ("automation.screen", [{"action": KNOWN}, {"action": "script.inner"}], False)])  # not inherited by what it calls
def test_a_known_template_counts_for_one_automation_and_one_text(monkeypatch, env, eid, step, free):  # noqa: F811
    monkeypatch.setenv("OMI_KNOWN_TEMPLATES", json.dumps({"automation.screen": [KNOWN]}))
    st = [{"entity_id": e, "state": "on", "attributes": {}} for e in (eid, "script.inner", "lock.x")]
    query = lambda m: {"config": {"actions": step} if m["type"] == "automation/config" else {"sequence": [{"action": KNOWN}]}}  # noqa: E731
    r = hagate.check("automation", "turn_off", [eid], st, {}, query=query, voice=True, private=True)
    assert (r is None) is free, r


def test_no_or_a_broken_setting_trusts_no_template(monkeypatch):
    for v in ("", "[1", "[]", '{"automation.screen": null}'):
        monkeypatch.setenv("OMI_KNOWN_TEMPLATES", v)
        assert not hagate.known_template("automation.screen", KNOWN)


LOFT = ["light.loft_a", "light.loft_b", "light.desk?", "timer.awake?"]


@pytest.fixture
def lit(dash, monkeypatch):
    now = {}
    monkeypatch.setattr(haact, "configured", lambda: True)
    monkeypatch.setattr(haact, "search", lambda q, domain=None, **k: [{"entity_id": e, "state": s} for e, s in now.items() if e.startswith(domain + ".")])
    dash.conf.write_text(json.dumps({**json.loads(dash.conf.read_text()), "screen_lights": {"wallach": ["light.living"], "ecaz": LOFT}}))
    setup(dash.mp, "ecaz")

    def ask(what="health", device=PINE, **states):
        now.clear(); now.update({k.replace("__", "."): v for k, v in states.items()})
        return json.loads(dash(what, device)[0])["screen"]
    return ask


def test_the_loft_screen_is_not_called_on_when_its_lights_are_off(lit):
    off = {"light__loft_a": "off", "light__loft_b": "off", "light__living": "on"}
    assert lit(**off, light__desk="off", timer__awake="idle").startswith("asleep") and "Loft light" in lit(**off)
    assert lit(**off, light__desk="unavailable", timer__awake="unavailable").startswith("asleep")  # a dead plug says nothing
    assert lit(**off, light__desk="on").startswith("on") and lit(**{**off, "light__loft_b": "on"}).startswith("on")
    assert lit(**{**off, "light__loft_b": "unavailable"}).startswith("unknown") and lit().startswith("unknown")
    assert "Observer" in lit(**off, timer__awake="active")  # a panel over it


def test_each_screen_has_its_own_lights(lit, dash):
    assert lit(device=PE, light__living="off", light__loft_a="on").startswith("asleep") and lit(device=PE, light__living="on").startswith("on")
    c = json.loads(dash.conf.read_text()); dash.conf.write_text(json.dumps({**c, "screen_lights": ["light.living"]}))  # the list of today is Wallach's
    assert lit(device=PE, light__living="on").startswith("on") and lit(light__living="on").startswith("unknown")


def test_the_observer_has_its_name_and_keeps_only_the_loft_screen_on(lit, dash):
    off = {"light__loft_a": "off", "light__loft_b": "off", "light__living": "off"}
    dash.st["ecaz"] = dash.st["wallach"] = {"observer": True, "secondsLeft": 600}
    r = json.loads(dash("status", PINE)[0])
    assert r["showing"] == "the Observer (the tabletop camera)" and r["screen"].startswith("on")
    assert lit("status", **off).startswith("on") and lit("status", PE, **off).startswith("asleep")


# --- "show me your list"
@pytest.mark.parametrize("dev,screen,on", [(PE, "wallach", "Wallach"), (PINE, "ecaz", "the Loft screen")])
def test_the_list_on_the_screen_of_the_room(dash, dev, screen, on):
    setup(dash.mp, "ecaz"); text, err = dash("list", dev); r = json.loads(text)
    assert not err and r["showing"] == "your list" and r["on"] == on and r["seconds_left"] == 600
    assert [b for m, q, b in dash.st["calls"]] == [{"list": True, "minutes": 10.0}]  # nothing of the list itself: the dashboard's copy has no private items
    assert dash.st["ecaz" if screen == "wallach" else "wallach"] is None
    assert json.loads(dash("status", dev)[0])["showing"] == "your list" and dash("clear", dev)[0].startswith("Cleared")


@pytest.mark.parametrize("dev,on", [(PE, True), (PINE, True), ("kitchen-pi", True), ("kitchen-pi", False)])
@pytest.mark.parametrize("named", [None, "wallach", "ecaz"])
def test_a_shared_speaker_never_shows_the_list(dash, dev, on, named):
    from omi_pipeline import guests
    setup(dash.mp, "ecaz"); guests.set_on(on, "telegram"); text, err = dash("list", dev, **({"screen": named} if named else {}))
    guests.set_on(False, "telegram"); assert err and "can't show that here" in text and dash.st["calls"] == []


def test_guests_do_not_change_the_other_pages_or_his_phone(dash):
    from omi_pipeline import guests
    guests.set_on(True, "telegram"); a, b = dash("downloads", PE), dash("list", PHONE, screen="wallach"); guests.set_on(False, "telegram")
    assert not a[1] and not b[1]


def test_the_list_needs_the_speaker_and_an_answer_about_it(dash):
    assert "pass device" in dash("list", screen="wallach")[0] and not dash("list", voice=False, screen="wallach")[1]
    c = json.loads(dash.conf.read_text()); dash.conf.write_text(json.dumps({**c, "ingest_url": "http://127.0.0.1:9"})); dash.st["calls"].clear()
    assert "can't show that here" in dash("list", PE)[0] and dash.st["calls"] == []


@pytest.mark.parametrize("dev", [PHONE])
def test_the_list_from_an_unknown_room_asks_which_screen(dash, dev):
    text, err = dash("list", dev); assert err and "Ask: on Wallach" in text and dash.st["calls"] == []
    assert json.loads(dash("my list", dev, screen="ecaz")[0])["on"] == "the Loft screen"


@pytest.mark.parametrize("m,ok", [(60, True), (61, False), (0, False), (45, True)])
def test_how_long_the_list_stays(dash, m, ok):
    text, err = dash("list", PE, minutes=m); assert err != ok and (ok or "at most 60" in text)
    assert dash("downloads", PE, minutes=45)[1]


def test_the_list_that_did_not_come_up(dash):
    dash.st["online"]["wallach"] = False; assert "offline" in dash("list", PE)[0]
