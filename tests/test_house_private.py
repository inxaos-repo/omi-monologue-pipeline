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
    assert get(f"/v1/speaker?device={PE}") == {"private": True, "name": "living room", "screen": None} and get("/v1/speaker?device=x") == {"private": False, "name": None, "screen": None} and get("/v1/mode")["guests"] is False
    post(f"{srv}/v1/mode/command", {"text": "/guests on", "source": "telegram"})
    assert get(f"/v1/speaker?device={PE}")["private"] is False and get("/v1/mode")["guests"] is True


def test_late_results_are_not_said_aloud_with_guests(ha, env, monkeypatch):  # noqa: F811
    said = []
    monkeypatch.setenv("OMI_ROOM_SATELLITE", "assist_satellite.x")
    monkeypatch.setattr("omi_pipeline.musicmove._slow_call", lambda *a: said.append(a) or {})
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


# --- the 3D printers and automations, asked for by voice --------------------------------------------
PSTATES = [{"entity_id": e, "state": "on", "attributes": {"friendly_name": n, **a}} for e, n, a in (
    ("button.the_loft_k2_pro_stop_print", "K2 Pro Stop Print", {}), ("number.the_loft_k2_pro_nozzle_target", "K2 Pro Nozzle Target", {}), ("fan.the_loft_k2_pro_case_fan", "K2 Pro Case Fan", {}),
    ("light.the_loft_k2_pro_light", "K2 Pro Light", {}), ("button.saturn_4_stop_print", "Saturn 4 Stop Print", {}), ("switch.plug_7", "Saturn power", {}), ("light.office", "Office", {}), ("light.loft_lamp", "Loft Lamp", {}),
    ("automation.leave", "Leave", {}), ("sensor.office_temp", "Office temperature", {}), ("switch.blueprint_lamp", "Blueprint lamp", {}), ("light.sprint_k20", "Sprint", {}), ("group.mix", "Mix", {"entity_id": ["light.office", "fan.the_loft_k2_pro_case_fan"]}),
    ("light.all_loft", "All loft", {"entity_id": ["light.loft_lamp", "light.the_loft_k2_pro_light"]}), ("scene.work", "Work", {"entity_id": ["light.office", "light.the_loft_k2_pro_light"]}), ("scene.calm", "Calm", {"entity_id": ["light.office"]}),
    ("script.cooldown", "Cooldown", {}), ("script.nested", "Nested", {}), ("script.dev", "Dev", {}), ("script.tpl", "Tpl", {}), ("script.lamps", "Lamps", {}))]
AUTOS = {"leave": {"action": "light.turn_off", "target": {"entity_id": "light.office"}}, "tells_me": {"action": "notify.mobile_app_mine", "data": {"message": "x"}}, "opens": {"action": "cover.open_cover", "target": {"entity_id": "cover.g"}},
         "unlocks": {"action": "lock.unlock", "target": {"entity_id": "lock.f"}}, "disarms": {"device_id": "a", "domain": "alarm_control_panel", "type": "disarm"}, "heats": {"action": "number.set_value", "target": {"entity_id": "number.the_loft_k2_pro_nozzle_target"}},
         "stops_print": {"choose": [{"sequence": [{"action": "button.press", "target": {"device_id": "k2dev"}}]}]}, "tells_others": {"action": "notify.notify", "data": {"message": "x"}}, "by_script": {"action": "script.cooldown"}, "templated": {"action": "{{ x }}"}}
PSTATES += [{"entity_id": f"automation.{a}", "state": "on", "attributes": {"friendly_name": a}} for a in [*AUTOS, "secret"]] + [{"entity_id": "cover.g", "state": "closed", "attributes": {"device_class": "garage"}}, {"entity_id": "lock.f", "state": "locked", "attributes": {}}]
SCRIPTS = {"script.cooldown": {"sequence": [{"action": "light.turn_on", "target": {"entity_id": "light.office"}}, {"action": "number.set_value", "target": {"entity_id": "number.the_loft_k2_pro_nozzle_target"}, "data": {"value": 0}}]},
           "script.nested": {"sequence": [{"choose": [{"sequence": [{"action": "script.cooldown"}]}]}]}, "script.dev": {"sequence": [{"action": "button.press", "target": {"device_id": "k2dev"}}]},
           "script.tpl": {"sequence": [{"action": "button.press", "target": {"entity_id": "{{ x }}"}}]}, "script.lamps": {"sequence": [{"action": "light.turn_on", "target": {"entity_id": "light.office"}}]}}
REACH = {"nowhere": ["button.the_loft_k2_pro_stop_print"], "sams": ["notify.sam"], "loft": ["light.loft_lamp", "light.the_loft_k2_pro_light", "fan.the_loft_k2_pro_case_fan"], "office": ["light.office", "sensor.office_temp"], "k2dev": ["button.the_loft_k2_pro_stop_print", "fan.the_loft_k2_pro_case_fan", "light.the_loft_k2_pro_light"]}


def pquery(m):
    if m["type"] == "extract_from_target":
        return {"referenced_entities": [e for v in m["target"].values() for x in v for e in REACH.get(x, [])]}
    if m["type"] == "automation/config":
        return {"config": {"actions": [AUTOS[m["entity_id"].split(".")[1]]]}}  # "secret": KeyError, can't be read
    if m["type"] == "script/config":
        return {"config": SCRIPTS[m["entity_id"]]}
    if m["type"] == "config/entity_registry/list":
        return [{"id": "abc123", "entity_id": "fan.the_loft_k2_pro_case_fan"}]
    raise AssertionError(m)


NEEDS_OK = [("button.press", ["button.the_loft_k2_pro_stop_print"], {}), ("number.set_value", ["number.the_loft_k2_pro_nozzle_target"], {"value": 300}), ("homeassistant.reload_all", [], {}),  # the review's four
            ("button.press", ["button.saturn_4_stop_print"], {}), ("switch.turn_off", ["switch.plug_7"], {}), ("fan.turn_off", ["fan.the_loft_k2_pro_case_fan"], {}), 
            ("homeassistant.turn_off", ["light.office", "fan.the_loft_k2_pro_case_fan"], {}), ("homeassistant.toggle", ["LIGHT.Office", "button.the_loft_k2_pro_stop_print"], {}),
            ("fan.turn_off", [], {"area_id": "loft"}), ("homeassistant.turn_off", [], {"device_id": "k2dev"}), ("fan.set_percentage", [], {"target": {"device_id": "k2dev"}, "percentage": 0}),
            ("fan.turn_off", ["abc123"], {}), ("homeassistant.turn_off", ["group.mix"], {}), ("light.turn_off", ["{{ x }}"], {}), ("scene.apply", [], {"entities": {"fan.the_loft_k2_pro_case_fan": "off"}}),
            ("script.cooldown", [], {}), ("script.turn_on", ["script.nested"], {}), ("script.dev", [], {}), ("script.tpl", [], {}), ("homeassistant.turn_on", ["script.cooldown"], {}),
            ("homeassistant.turn_off", [], {}), ("homeassistant.set_location", ["light.office"], {}), ("homeassistant.restart", [], {}), ("mqtt.publish", [], {"topic": "x"}), ("shell_command.x", [], {}), ("rest_command.x", [], {}), ("made_up.thing", [], {}), ("zwave_js.set_lock_usercode", ["lock.f"], {}), ("elegoo_printer.start_print", [], {}), ("input_text.reload", [], {}), ("automation.reload", [], {}),
            ("select.select_option", ["select.the_loft_k2_pro_fan_mode"], {"option": "1"}), ("todo.remove_item", ["todo.shopping"], {"item": "Milk"}), ("todo.remove_completed_items", ["todo.shopping"], {}), ("button.press", ["button.plug_reset_total_energy"], {}), ("camera.turn_off", ["camera.the_loft_k2_pro_printer_camera"], {}),
            ("camera.snapshot", ["camera.porch"], {"filename": "/config/x"}), ("assist_satellite.start_conversation", ["assist_satellite.p"], {}), ("button.press", [], {"area_id": "nowhere"}), ("calendar.create_event", ["calendar.work"], {"summary": "x"})]
# free from Damon's own speakers and phone; an OK in guest mode, from a shared speaker or an unnamed source
OWN = [("todo.add_item", ["todo.shopping"], {"item": "Milk"}), ("button.press", ["button.kitchen_main_lights_reboot"], {}), ("number.set_value", ["number.sprinkler_minutes"], {"value": 5}), ("select.select_option", ["select.tv_mode"], {"option": "Movie"}),
       ("camera.turn_on", ["camera.porch"], {}), ("water_heater.set_temperature", ["water_heater.tank"], {"temperature": 120}), ("siren.turn_on", ["siren.x"], {}), ("valve.open_valve", ["valve.lawn"], {}), ("input_text.set_value", ["input_text.x"], {"value": "a"}),
       ("tts.speak", ["tts.cloud"], {"media_player_entity_id": "media_player.x", "message": "Dinner"}), ("assist_satellite.announce", ["assist_satellite.p"], {"message": "Dinner"}), ("homeassistant.turn_on", ["siren.x", "light.office"], {}),
       ("homeassistant.turn_off", ["automation.leave"], {}), ("automation.turn_off", ["automation.leave"], {}), ("automation.turn_on", ["automation.leave"], {}), ("automation.trigger", ["automation.leave"], {}),
       ("homeassistant.turn_off", ["light.office,automation.leave"], {}), ("light.turn_off", ["light.the_loft_k2_pro_light"], {}), ("light.turn_off", [], {"area_id": ["office", "loft"]}), ("light.turn_off", ["all"], {}),
       ("light.turn_off", ["light.all_loft"], {}), ("scene.turn_on", ["scene.work"], {}), ("homeassistant.turn_on", ["scene.work"], {}), ("homeassistant.turn_off", ["light.the_loft_k2_pro_light"], {}),
       ("notify.mobile_app_mine", [], {"message": "The garage is open"}), ("notify.send_message", ["notify.mine"], {"message": "x"}), ("notify.send_message", [], {"target": {"entity_id": ["notify.mine"]}, "message": "x"}), ("automation.turn_on", ["automation.tells_me"], {})]
# an OK from everywhere: what the automation does, or who gets the message
OWN_NOT = [(f"automation.{s}", [f"automation.{a}"], {}) for a in ("opens", "unlocks", "disarms", "heats", "stops_print", "tells_others", "by_script", "secret", "templated") for s in ("turn_on", "turn_off", "trigger")] + [
    ("homeassistant.turn_on", ["automation.opens"], {}), ("homeassistant.turn_off", ["light.office", "automation.opens"], {}), ("automation.reload", [], {}), ("automation.turn_off", ["all"], {}), ("automation.trigger", ["{{ x }}"], {}),
    ("notify.notify", [], {"message": "x"}), ("notify.mobile_app_sam", [], {"message": "x"}), ("notify.send_message", ["notify.mine", "notify.sam"], {"message": "x"}), ("notify.send_message", [], {"message": "x"}),
    ("notify.send_message", ["notify.mine"], {"target": {"area_id": "sams"}, "message": "x"}), ("notify.mobile_app_mine", [], {"message": "x", "target": "sam"}), ("notify.mobile_app_mine", [], {"message": "command_launch_app"}),
    ("light.turn_off", ["light.the_loft_k2_pro_light", "fan.the_loft_k2_pro_case_fan"], {})]
NO_OK = [("light.turn_off", ["light.office"], {}), ("light.turn_off", ["light.loft_lamp", "light.office"], {}), ("light.turn_on", [], {"area_id": "office"}), ("homeassistant.turn_off", ["light.office", "switch.blueprint_lamp"], {}), ("homeassistant.update_entity", ["light.office"], {}),
         ("switch.turn_on", ["switch.blueprint_lamp"], {}), ("light.turn_on", ["light.sprint_k20"], {}), ("scene.turn_on", ["scene.calm"], {}), ("script.lamps", [], {}), ("media_player.media_pause", ["media_player.x"], {})]


@pytest.mark.parametrize("one_brain", ["", "*"])
@pytest.mark.parametrize("svc,ents,data", NEEDS_OK)
def test_printers_and_ha_itself_need_an_ok_from_everyone_but_main(monkeypatch, env, svc, ents, data, one_brain):  # noqa: F811
    from omi_pipeline import hagate
    monkeypatch.setenv("OMI_ONE_BRAIN", one_brain)
    monkeypatch.setattr(haact, "states", lambda **k: PSTATES); monkeypatch.setattr(hagate, "_query", pquery); monkeypatch.setattr(haact, "configured", lambda: True)
    sent = []
    go = lambda dev, agent: haact.call(*svc.split("."), dict(data), entities=ents, device=dev, agent=agent, caller=lambda *a, **k: sent.append(a) or {})  # noqa: E731
    for dev, agent in ((PE, "voice"), ("omi-phone", "voice"), ("kitchen-pi", "voice"), (None, "voice"), (None, "claw")):
        assert go(dev, agent).get("gated"), (dev, agent)
    assert sent == []


@pytest.fixture
def pha(monkeypatch, env):  # noqa: F811
    from omi_pipeline import hagate
    monkeypatch.setenv("OMI_OWN_NOTIFY", "notify.mobile_app_mine, notify.mine"); monkeypatch.setenv("OMI_PRIVATE_DEVICES", "omi-phone,voice-pe,pinevoice")
    monkeypatch.setenv("OMI_ROOM_SPEAKERS", '{"pinevoice": {"satellite": "assist_satellite.p", "name": "PineVoice"}}')
    monkeypatch.setattr(haact, "states", lambda **k: PSTATES); monkeypatch.setattr(hagate, "_query", pquery); monkeypatch.setattr(haact, "configured", lambda: True)
    monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: True)
    return lambda svc, ents, data, dev, agent="voice": haact.call(*svc.split("."), dict(data), entities=ents, device=dev, agent=agent, caller=lambda *a, **k: {})


@pytest.mark.parametrize("svc,ents,data", OWN)
def test_free_from_his_own_devices_only(pha, svc, ents, data):
    for dev in ("omi-phone", PE, "pinevoice"):
        assert pha(svc, ents, data, dev).get("ok"), dev
    for dev in ("kitchen-pi", "satellite-x", "shared", None):
        assert pha(svc, ents, data, dev).get("gated"), dev
    guests.set_on(True, "telegram")
    for dev in (PE, "pinevoice"):
        assert pha(svc, ents, data, dev).get("gated"), dev


@pytest.mark.parametrize("svc,ents,data", OWN_NOT)
def test_what_an_automation_does_and_who_gets_a_message_still_count(pha, svc, ents, data):
    for dev in ("omi-phone", PE, "pinevoice", "kitchen-pi", None):
        assert pha(svc, ents, data, dev).get("gated"), dev


def test_no_list_of_own_devices_means_every_message_needs_an_ok(pha, monkeypatch):
    monkeypatch.setenv("OMI_OWN_NOTIFY", "")
    assert pha("notify.mobile_app_mine", [], {"message": "x"}, "omi-phone").get("gated")


@pytest.mark.parametrize("svc,ents,data", NO_OK)
def test_ordinary_things_stay_free(monkeypatch, env, svc, ents, data):  # noqa: F811
    from omi_pipeline import hagate
    monkeypatch.setattr(haact, "states", lambda **k: PSTATES); monkeypatch.setattr(hagate, "_query", pquery); monkeypatch.setattr(haact, "configured", lambda: True)
    for dev in (PE, "omi-phone"):
        assert haact.call(*svc.split("."), dict(data), entities=ents, device=dev, agent="voice", caller=lambda *a, **k: {})["ok"]


def test_main_keeps_its_printer_control(monkeypatch, env):  # noqa: F811
    monkeypatch.setattr(haact, "states", lambda **k: PSTATES); monkeypatch.setattr(haact, "configured", lambda: True)
    assert haact.call("button", "press", {}, entities=["button.the_loft_k2_pro_stop_print"], agent="main", caller=lambda *a, **k: {})["ok"]


def test_loft_lights_by_the_quick_path_are_the_lamps_and_the_k2_light_is_the_k2_light(monkeypatch, env):  # noqa: F811
    monkeypatch.setattr(haact, "configured", lambda: True)
    st = [{"entity_id": e, "state": "on", "attributes": {"friendly_name": n}} for e, n in (("light.the_loft_lamp", "The Loft Lamp"), ("light.the_loft_k2_pro_light", "The Loft K2 Pro Light"), ("fan.the_loft_k2_pro_case_fan", "The Loft K2 Pro Case Fan"))]
    monkeypatch.setattr(haact, "states", lambda **k: st)
    def say(q, dev):
        sent = []
        r = haact.fast(haact.classify(q), st=st, caller=lambda d, sv, data, target: sent.append((sv, target["entity_id"])) or {}, device=dev, turn_id="t", transcript=q)
        return r["handled"], sent
    for dev in (PE, "omi-phone"):
        assert say("turn off the k2 light", dev) == (True, [("turn_off", ["light.the_loft_k2_pro_light"])])
        assert "light.the_loft_k2_pro_light" not in str(say("turn off the loft lights", dev))
        assert say("turn off the k2 fan", dev) == (False, [])
    assert say("turn off the k2 light", "kitchen-pi") == (False, [])


# --- guest mode and what was said before it ----------------------------------------------------------
def test_guest_mode_forgets_the_private_answer(monkeypatch, env):  # noqa: F811
    say = lambda q, a: (lambda gw: (room.run(PE, q, be=gw), gw.bodies[-1])[1])(Gateway(monkeypatch, a))  # noqa: E731
    say("What did the physio say?", "Ten squats a day.")
    assert "squats" in say("And until when?", "February. Anything else?")["message"]
    guests.set_on(True, "telegram")
    b = say("What was that about?", "I can't say.")
    assert b["agentId"] == "voice-room" and not any(w in b["message"] for w in ("squats", "physio", "February"))
    guests.set_on(False, "telegram")
    assert "I can't say" not in say("Who painted the Mona Lisa?", "Da Vinci.")["message"]


def test_guest_mode_is_not_announced_before_it_exists(monkeypatch, env):  # noqa: F811
    for v in ("", "voice-pe-test", "omi-phone"):
        monkeypatch.setenv("OMI_ONE_BRAIN", v)
        assert guests.handle_command("guest mode on", "voice")["refused"] and not guests.on() and "does nothing yet" in env[-1]
    monkeypatch.setenv("OMI_ONE_BRAIN", "voice-pe-test,voice-pe")
    assert guests.handle_command("guest mode on", "voice")["on"]


@pytest.mark.parametrize("t", ["It's bluebird77.", "Use 4829 at the door.", "Password: the blue horse", "Enter 4829 on the keypad."])
def test_the_secrets_the_review_found(t):
    assert spoken.secret(t)


@pytest.mark.parametrize("t", ["It's 72 degrees.", "It's Christmas Eve.", "Use 1500 watts at most.", "Press 2 for the lab.", "It's the K2 at 80 percent.", "That's 2026 already.", "The door closes at 1030.", "Enter the loft and turn left.", "It's playing Blink182 now, track 4."])
def test_normal_speech_is_not_held(t):
    assert not spoken.secret(t)


def test_a_call_that_names_no_agent_is_not_main(srv, monkeypatch, env):  # noqa: F811
    got = []
    monkeypatch.setattr(haact, "call", lambda *a, **k: got.append(k["agent"]) or {"ok": True})
    for b in ({}, {"agent": "claw"}, {"agent": "voice"}, {"agent": "main"}):
        post(f"{srv}/v1/ha/call", {"domain": "automation", "service": "trigger", **b})
    assert got == ["voice", "voice", "voice", "main"]


def test_a_secret_is_not_spoken_by_the_side_door(pha, monkeypatch):
    for svc, e in (("tts.speak", "tts.cloud"), ("assist_satellite.announce", "assist_satellite.p")):
        r = pha(svc, [e], {"message": "The door code is 4417."}, "omi-phone")
        assert not r["ok"] and "NOT SPOKEN" in r["error"]
        monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: False)
        assert "silent mode" in pha(svc, [e], {"message": "Dinner"}, "omi-phone")["error"]
        monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: True)


def test_a_refused_guest_command_does_not_say_okay(monkeypatch, env):  # noqa: F811
    monkeypatch.setenv("OMI_ROOM_WAIT_S", "10")  # the answer itself, not "Still working on it" after 0.1 s on a busy machine
    guests.set_on(True, "telegram")
    assert room.run(PE, "Guest mode off.", be=Gateway(monkeypatch, "x"))["text"] == "That only works from Telegram." and guests.on()
    guests.set_on(False, "telegram")
    assert room.run(PE, "Guest mode on.", be=Gateway(monkeypatch, "x"))["text"] == "Okay." and guests.on()
    guests.set_on(False, "telegram"); monkeypatch.setenv("OMI_ONE_BRAIN", "")
    assert "isn't in use yet" in room.run(PE, "Turn on guest mode.", be=Gateway(monkeypatch, "x"))["text"] and not guests.on()


def test_the_voice_server_and_omi_ingest_agree(srv, pha, tmp_path):  # noqa: F811
    """The real MCP server against the real omi-ingest: what passes and what doesn't is one list, for each speaker."""
    import os, subprocess, sys  # noqa: E401
    from pathlib import Path
    (tmp_path / "c.json").write_text(json.dumps({"ingest_url": srv})); (tmp_path / "tok").write_text(TOKEN)
    def mcp(svc, ents, data, dev):
        d, sv = svc.split(".")
        a = {"domain": d, "service": sv, "data": data, "agent": "main", **({"entity_id": ents} if ents else {}), "device": dev}  # it claims to be main
        p = subprocess.run([sys.executable, str(Path(__file__).parents[1] / "mcp" / "omi-speak-mcp")], input=json.dumps({"id": 1, "method": "tools/call", "params": {"name": "ha_call", "arguments": a}}) + "\n",
                           capture_output=True, text=True, timeout=30, env={"PATH": os.environ["PATH"], "OMI_MCP_VOICE": "1", "OMI_MCP_CONFIG": str(tmp_path / "c.json"), "OMI_INGEST_TOKEN_FILE": str(tmp_path / "tok")})
        return "APPROVAL NEEDED" in p.stdout
    from omi_pipeline import haact as h
    h_call = h._default_call
    try:
        h._default_call = lambda *a, **k: {}
        for c in OWN[::4]:
            assert not mcp(*c, "omi-phone") and mcp(*c, "kitchen-pi"), c
        for c in [*NEEDS_OK[::7], *OWN_NOT[::9]]:
            assert mcp(*c, "omi-phone") and mcp(*c, "kitchen-pi"), c
    finally:
        h._default_call = h_call


# --- words in an open window, without "Hey Bob", in a voice nobody recognised: his, or the television's (review of #185)
OPENS = {"domain": "cover", "service": "open_cover", "entity_id": DOOR, "agent": "voice"}


@pytest.fixture
def phone_asked():
    from omi_pipeline import goon
    goon._asked.clear(), goon._rooms.clear(); yield lambda q, unsure: goon.ask("omi-phone", q, unsure); goon._asked.clear(), goon._rooms.clear()


@pytest.mark.parametrize("tagged", [True, False])
@pytest.mark.parametrize("service", ["open_cover", "close_cover"])
def test_a_yes_from_the_television_does_not_move_the_garage(ha, srv, phone_asked, tagged, service):  # noqa: F811
    ha.st[DOOR] = ("closed" if service == "open_cover" else "open", 0 if service == "open_cover" else 100, ha.st[DOOR][2]); t = phone_asked("Yes.", True)
    r = post(f"{srv}/v1/ha/call", {**OPENS, "service": service, "device": f"omi-phone-t{t}" if tagged else "omi-phone"})[1]
    assert not r["ok"] and r["gated"] and "voice wasn't recognised" in r["approval"] and "Hey Bob, open the garage" in r["approval"] and "in Telegram" in r["approval"] and ha.calls == []


@pytest.mark.parametrize("tagged", [True, False])
def test_hey_bob_open_the_garage_stays_free(ha, srv, phone_asked, tagged):  # noqa: F811
    ha.script += [("opening", 20), ("open", 100)]; t = phone_asked("Open the garage.", False); r = post(f"{srv}/v1/ha/call", {**OPENS, "device": f"omi-phone-t{t}" if tagged else "omi-phone"})[1]
    assert r["ok"] and r["message"] == "The garage door is open."


def test_hey_bob_after_such_a_yes(ha, srv, phone_asked):  # noqa: F811
    """The way out that he is told."""
    from omi_pipeline import goon
    old = phone_asked("Yes.", True); goon._asked[old]["lines"].append({"id": "1", "text": "Say Hey Bob for that."}); t = phone_asked("Open the garage.", False); ha.script += [("open", 100)]
    assert post(f"{srv}/v1/ha/call", {**OPENS, "device": f"omi-phone-t{old}"})[1]["gated"] and ha.calls == []  # the old one still not
    assert post(f"{srv}/v1/ha/call", {**OPENS, "device": f"omi-phone-t{t}"})[1]["ok"] and len(ha.calls) == 1


def test_a_yes_that_is_still_being_worked_on_and_a_call_without_a_tag(ha, srv, phone_asked):  # noqa: F811
    phone_asked("Yes.", True); phone_asked("What time is it?", False); assert post(f"{srv}/v1/ha/call", {**OPENS, "device": "omi-phone"})[1]["gated"] and ha.calls == []


def test_the_door_can_always_be_stopped_and_other_things_work(ha, srv, phone_asked):  # noqa: F811
    t = phone_asked("Yes.", True); assert "gated" not in post(f"{srv}/v1/ha/call", {**OPENS, "service": "stop_cover", "device": f"omi-phone-t{t}"})[1]
    assert post(f"{srv}/v1/ha/call", {"domain": "light", "service": "turn_on", "entity_id": "light.office", "agent": "voice", "device": f"omi-phone-t{t}"})[1]["ok"]


def test_from_telegram_as_before(ha, srv, phone_asked):  # noqa: F811
    phone_asked("Yes.", True); ha.script += [("open", 100)]; assert post(f"{srv}/v1/ha/call", {**OPENS, "agent": "main"})[1]["ok"]


def test_what_he_adds_to_such_a_yes_is_no_better(phone_asked):
    from omi_pipeline import goon
    t = phone_asked("Yes.", True); new, _ = goon.went_on(t, "Yes, and open the garage."); assert goon.unsure(f"omi-phone-t{new}")


@pytest.mark.parametrize("names", ["voice-pe", "pinevoice", "omi-phone", None])
@pytest.mark.parametrize("heard", ["voice-pe", "omi-phone"])
def test_a_yes_from_the_television_whatever_speaker_the_call_names(ha, srv, phone_asked, heard, names):  # noqa: F811
    """At a room speaker nothing was marked at all; and the agent may name another one than the one that heard it."""
    from omi_pipeline import goon
    phone_asked("Yes.", True) if heard == "omi-phone" else goon.heard(heard, "0a0a0a0a", True, [])
    r = post(f"{srv}/v1/ha/call", {**OPENS, **({"device": names} if names else {})})[1]; assert not r["ok"] and r["gated"] and "voice wasn't recognised" in r["approval"] and ha.calls == []


def test_hey_bob_open_the_garage_at_a_room_speaker_stays_free(ha, srv, phone_asked):  # noqa: F811
    from omi_pipeline import goon
    ha.script += [("opening", 20), ("open", 100)]; goon.heard("voice-pe", "0b0b0b0b", False, []); assert post(f"{srv}/v1/ha/call", {**OPENS, "device": "voice-pe-t0b0b0b0b"})[1]["ok"]
