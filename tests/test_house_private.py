"""House speakers are Damon's: guest mode, the secrets block, the garage door, and requests that reach the agent. Fake HA over HTTP."""
import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from omi_pipeline import garage, guests, haact, room, spoken
from test_room import TOKEN, Gateway, env, post, srv  # noqa: F401

PE, DOOR = "voice-pe", "cover.ratgdo_door"


@pytest.fixture(autouse=True)
def one(monkeypatch, env):  # noqa: F811
    monkeypatch.setenv("OMI_ONE_BRAIN", "*")
    monkeypatch.setenv("OMI_ROOM_WAIT_S", "0.1")


@pytest.fixture
def ha(monkeypatch, env):  # noqa: F811
    """A door that follows `script`: the states it shows on each read after a service call."""
    st = {DOOR: ("closed", 0, {"device_class": "garage"}), "cover.other_garage": ("closed", 0, {"device_class": "garage"}), "cover.side_gate": ("closed", 0, {"device_class": "gate"}),
          "lock.front": ("locked", None, {}), "alarm_control_panel.home": ("armed_home", None, {}), "light.office": ("off", None, {}),
          "group.doors": ("off", None, {"entity_id": [DOOR]}), "script.open_up": ("off", None, {}), "scene.arrive": ("x", None, {"entity_id": [DOOR]})}
    calls, script = [], []

    def ent(e):
        s, p, a = st[e]
        return {"entity_id": e, "state": s, "attributes": {"friendly_name": e.split(".")[1], **a, **({"current_position": p} if p is not None else {})}}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def out(self, o, c=200):
            b = json.dumps(o).encode(); self.send_response(c); self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)

        def do_GET(self):
            if self.path == "/api/states":
                return self.out([ent(e) for e in st])
            if self.path.startswith("/api/states/"):
                e = self.path.split("/")[-1]
                if calls and script and e == DOOR:
                    s, p = script.pop(0); st[DOOR] = (s, p, st[DOOR][2])
                return self.out(ent(e)) if e in st else self.out({}, 404)
            self.out({}, 404)

        def do_POST(self):
            b = json.loads(self.rfile.read(int(self.headers["content-length"])) or b"{}")
            if "/api/services/" in self.path:
                calls.append((self.path.split("/services/")[1], b)); return self.out([])
            self.out({}, 404)

    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    monkeypatch.setenv("OMI_HASS_URL", f"http://127.0.0.1:{s.server_address[1]}"); monkeypatch.setenv("OMI_HASS_TOKEN", "x")
    monkeypatch.setenv("OMI_GARAGE_DOORS", DOOR); monkeypatch.setenv("OMI_GARAGE_WAIT_S", "0.3")
    real = garage.move
    monkeypatch.setattr(garage, "move", lambda sv, e, send: real(sv, e, send, sleep=lambda _: __import__("threading").Event().wait(0.02)))
    call = lambda sv="open_cover", e=DOOR, dom="cover", dev=PE, agent="voice", **d: haact.call(dom, sv, d, entities=e if isinstance(e, list) else [e], device=dev, agent=agent)  # noqa: E731
    call.calls, call.script, call.st = calls, script, st
    yield call
    s.shutdown()


@pytest.mark.parametrize("dev,agent", [(PE, "voice"), ("voice-pe-t1a2b3c4d", "voice"), ("omi-phone", "voice"), (None, "main")])
def test_door_opens_and_closes_without_an_ok_and_tells_the_real_state(ha, dev, agent):
    ha.script += [("opening", 20), ("opening", 70), ("open", 100)]
    r = ha(dev=dev, agent=agent)
    assert r["ok"] and r["message"] == "The garage door is open." and ha.calls == [("cover/open_cover", {"entity_id": DOOR})]
    ha.script += [("closing", 50), ("closed", 0)]
    r = ha("close_cover", dev=dev, agent=agent)
    assert r["ok"] and r["message"] == "The garage door is closed." and len(ha.calls) == 2


@pytest.mark.parametrize("start,service,script,say", [
    (("open", 100), "close_cover", [("closing", 60), ("opening", 70)], "reversed"),
    (("open", 100), "close_cover", [("closing", 60), ("open", 100)], "is open"),
    (("closed", 0), "open_cover", [], "did not move"),
    (("closed", 0), "open_cover", [("opening", 30), ("open", 40)], "at 40 percent"),
    (("closed", 0), "open_cover", [("opening", 30)] * 99, "still opening"),
    (("closed", 0), "open_cover", [("opening", 30), ("unavailable", None)], "unknown")])
def test_a_door_that_does_not_get_there_is_never_reported_as_done(ha, start, service, script, say):
    ha.st[DOOR] = (*start, {"device_class": "garage"}); ha.script += script
    r = ha(service)
    assert not r["ok"] and say in r["message"] and len(ha.calls) == 1


def test_offline_already_there_and_stop(ha):
    ha.st[DOOR] = ("unavailable", None, {})
    assert "offline" in ha()["message"] and ha.calls == []
    ha.st[DOOR] = ("closed", 0, {})
    assert "already closed" in ha("close_cover")["message"] and ha.calls == []


BAD = [("toggle", DOOR, "cover", {}), ("set_cover_position", DOOR, "cover", {"position": 100}), ("open_cover", [DOOR, "cover.side_gate"], "cover", {}), ("open_cover", "cover.other_garage", "cover", {}),
       ("open_cover", "cover.side_gate", "cover", {}), ("open_cover", DOOR, "cover", {"area_id": "x"}), ("open_cover", [], "cover", {"entity_id": "all"}), ("turn_on", DOOR, "homeassistant", {}),
       ("toggle", "group.doors", "homeassistant", {}), ("turn_on", "group.doors", "homeassistant", {}), ("turn_on", "scene.arrive", "scene", {}), ("unlock", "lock.front", "lock", {}), ("open", "lock.front", "lock", {}),
       ("alarm_disarm", "alarm_control_panel.home", "alarm_control_panel", {}), ("open_cover", f"{DOOR},lock.front", "cover", {}), ("turn_on", "script.open_up", "script", {})]


@pytest.mark.parametrize("sv,e,dom,d", BAD)
def test_everything_near_it_still_needs_an_ok(ha, sv, e, dom, d):
    r = haact.call(dom, sv, d, entities=e if isinstance(e, list) else [e], device=PE, agent="voice")
    assert r.get("gated") and "APPROVAL NEEDED" in r["approval"] and ha.calls == []


def test_empty_list_guests_and_shared_speakers_keep_the_gate(ha, monkeypatch):
    for dev in ("kitchen-pi", "shared", None):
        assert ha(dev=dev).get("gated"), dev
    guests.set_on(True, "telegram")
    for dev, agent in ((PE, "voice"), ("omi-phone", "voice"), (None, "main")):
        assert ha(dev=dev, agent=agent).get("gated")
    guests.set_on(False, "telegram")
    monkeypatch.setenv("OMI_GARAGE_DOORS", "")
    assert ha().get("gated") and ha.calls == []


def test_guest_mode_is_one_switch_and_voice_cannot_end_it(env):  # noqa: F811
    assert room.agent(PE) == room.agent("voice-pe-test") == room.agent("omi-phone") == "voice" and room.agent("kitchen-pi") == "voice-room"
    assert guests.handle_command("Bob, guest mode on.", "voice")["on"] and "Guest mode is on" in env[-1]
    assert room.agent(PE) == "voice-room" and room.agent("omi-phone") == "voice" and not room.is_private(PE)
    assert guests.handle_command("guest mode off", "voice")["on"] and "only be turned off from Telegram" in env[-1]
    assert not guests.handle_command("/guests off", "telegram")["on"] and room.is_private(PE)
    for t in ("the guest mode light is broken", "we have guests", "lights off", ""):
        assert guests.handle_command(t, "voice") is None
    guests._path().write_text("{broken")
    assert guests.on()


def test_guest_mode_over_http(srv):  # noqa: F811
    get = lambda p: json.loads(urllib.request.urlopen(urllib.request.Request(srv + p, headers={"authorization": f"Bearer {TOKEN}"})).read())  # noqa: E731
    assert get(f"/v1/speaker?device={PE}") == {"private": True, "name": "living room"} and get("/v1/speaker?device=x") == {"private": False, "name": None} and get("/v1/mode")["guests"] is False
    post(f"{srv}/v1/mode/command", {"text": "/guests on", "source": "telegram"})
    assert get(f"/v1/speaker?device={PE}")["private"] is False and get("/v1/mode")["guests"] is True


def test_late_results_are_not_said_aloud_with_guests(ha, env, monkeypatch):  # noqa: F811
    said = []
    monkeypatch.setenv("OMI_ROOM_SATELLITE", "assist_satellite.x")
    monkeypatch.setattr(haact, "_default_call", lambda *a: said.append(a) or {"ok": True})
    monkeypatch.setattr("omi_pipeline.outreach." + next(n for n in dir(__import__("omi_pipeline.outreach", fromlist=["x"])) if "quiet" in n.lower() and callable(getattr(__import__("omi_pipeline.outreach", fromlist=["x"]), n))), lambda *a, **k: False)
    assert room.late(PE, "Private.") == "speaker"
    guests.set_on(True, "telegram")
    assert room.late(PE, "Private.") == "telegram" and len(said) == 1


@pytest.mark.parametrize("t", ["Your wifi password is hunter2.", "The door code is 4417.", "Your code is 482913", "The code is four eight two nine.", "4417 is the safe code.", "The PIN: 9921", "Password reads tr0ub4dor",
                               "The API key is sk-ant-abc123def456", "Use ghp_abcdefghij1234567890", "It's aB3dE5fG7hI9jK1lM", "Your verification code from the bank is 55 12 90", "The gate code is one two three four"])
def test_secrets_are_never_spoken_on_any_speaker(srv, t, monkeypatch):  # noqa: F811
    for dev in (PE, "omi-phone", "kitchen-pi"):
        assert post(f"{srv}/v1/speak?device={dev}", {"text": t})[1].get("refused") == "secret"
    monkeypatch.setenv("OMI_SPEAK_SECRETS", "1")
    assert not spoken.secret(t)


@pytest.mark.parametrize("t", ["I've put that in Telegram.", "The wifi password is in Telegram.", "Your password was changed yesterday.", "The token is expired.", "It cost $42,318.", "Your heart rate was 112 this morning.",
                               "Sam's email says he's running late.", "18,204 photos checked, 37 duplicates.", "Dentist is saved for Friday, January 8 at 10.", "The ZIP code is 98101.", "The K2 is 80 percent done with 2 hours left.",
                               "The garage door is open.", "Error code 404.", "The Space Needle is 605 feet tall and opened in 1962.", "Your balance is 12000 dollars."])
def test_private_but_not_secret_is_spoken(t):
    assert not spoken.secret(t)


@pytest.mark.parametrize("q", ["Put dentist on my calendar for January eighth at ten.", "Open the garage door.", "Close the garage.", "Add milk to my shopping list.", "Delete the old photo in the Photos folder.", "Email Sam that I'm late.",
                               "What did I note about the safe?"])
def test_requests_reach_the_agent_and_its_tools_decide(monkeypatch, env, q):  # noqa: F811
    for dev in (PE, "omi-phone"):
        gw = Gateway(monkeypatch, "Okay.")
        if dev == PE:
            assert room.run(dev, q, be=gw)["kind"] == "delegated"
        else:
            gw.answer(q, "", dev)
        assert gw.bodies[-1]["agentId"] == "voice" and "Heard by: Damon" in gw.bodies[-1]["message"] and "verified: no" in gw.bodies[-1]["message"]
    assert env == []


def test_the_old_word_filter_still_holds_when_off(monkeypatch, env):  # noqa: F811
    monkeypatch.setenv("OMI_ONE_BRAIN", "")
    gw = Gateway(monkeypatch, "Okay.")
    assert room.run(PE, "Open the garage door.", be=gw)["kind"] == "confirmation" and gw.bodies == []


@pytest.mark.parametrize("q", ["Close the garage door.", "Open the garage door.", "Close the ratgdo door", "Open the ratgdo door", "Stop the garage door"])
def test_the_quick_path_leaves_the_door_to_the_tool_that_checks_it(ha, monkeypatch, q):
    ha.st[DOOR] = ("open", 100, {"device_class": "garage", "friendly_name": "Garage Door"})
    gw = Gateway(monkeypatch, "Okay.")
    room.run(PE, q, be=gw)
    assert ha.calls == [] and len(gw.bodies) == 1


def test_no_telegram_copy_when_simply_done(monkeypatch, env):  # noqa: F811
    from omi_pipeline import responder
    assert not responder._tg(PE, "x", done=True) and env == [] and responder._tg(PE, "failed") and len(env) == 1
    monkeypatch.setenv("OMI_ONE_BRAIN", "")
    assert responder._tg(PE, "x", done=True)


def test_a_slow_answer_is_announced_as_still_coming(monkeypatch, env):  # noqa: F811
    r = room.run(PE, "Open the garage door.", be=Gateway(monkeypatch, say=None))
    assert r["late"] and r["text"].startswith("Still working on it")
