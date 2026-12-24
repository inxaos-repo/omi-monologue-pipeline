"""Every way a call could open the garage, unlock or disarm is gated. Fake HA only: nothing is ever called."""
import json

import pytest

from omi_pipeline import haact, hagate, hawire

G = "cover.main_house_garage_door"


def st(eid, name="", **a):
    return {"entity_id": eid, "state": "off", "attributes": {"friendly_name": name or eid.split(".")[1], **a}}


STATES = [
    st(G, "Main House Garage Door", device_class="garage"), st("cover.big_door", "Big Door", device_class="garage"),
    st("cover.blinds", "Bedroom Blinds"), st("lock.hall", "Hall Bolt"), st("alarm_control_panel.home", "Home"),
    st("light.office"), st("light.garage_lights"), st("switch.garage_lights"), st("switch.garage_zigbee_plug"),
    st("switch.garage_door_relay"), st("button.x1", "Garage Opener"), st("media_player.spotify"),
    st("group.doors", entity_id=[G]), st("group.outer", entity_id=["group.doors", "light.office"]),
    st("group.lamps", entity_id=["light.office"]), st("cover.all_covers", entity_id=["cover.blinds", G]),
    st("scene.leave", entity_id=["light.office", G]), st("scene.bolts", entity_id=["lock.hall"]),
    st("scene.movie", entity_id=["light.office"]), st("scene.hue"), st("scene.open_the_garage"),
    *[st(f"script.{n}") for n in ("garage", "nested", "lamps", "sweep", "tmpl", "dev", "devlock", "scn", "choose", "wipe",
                                  "loop", "bp", "bp_ok", "mqtt", "notify", "closer", "broken", "svc_tmpl")],
    st("automation.leave"), st("automation.lights"),
]
OPEN = {"action": "cover.open_cover", "target": {"entity_id": G}}
SCRIPTS = {
    "script.garage": [OPEN],
    "script.nested": [{"action": "script.garage"}],
    "script.lamps": [{"service": "light.turn_on", "entity_id": "light.office"}],
    "script.sweep": [{"repeat": {"for_each": ["garage"], "sequence": [
        {"action": "light.turn_off", "target": {"area_id": "{{ repeat.item }}"}}]}}],
    "script.tmpl": [{"action": "homeassistant.toggle", "target": {"entity_id": "{{ x }}"}}],
    "script.dev": [{"device_id": "d1", "domain": "cover", "type": "open", "entity_id": G}],
    "script.devlock": [{"device_id": "d2", "domain": "lock", "type": "unlock", "entity_id": "lock.hall"}],
    "script.scn": [{"scene": "scene.leave"}],
    "script.choose": [{"choose": [{"conditions": [], "sequence": [{"parallel": [{"if": [], "then": [OPEN]}]}]}]}],
    "script.wipe": [{"action": "recorder.purge"}],
    "script.loop": [{"action": "script.loop"}],
    "script.mqtt": [{"action": "mqtt.publish", "data": {"topic": "garage_door/set", "payload": "open"}}],
    "script.notify": [{"action": "notify.phone", "data": {"message": "The garage door is open",
                                                         "data": {"actions": [{"action": "OPEN_GARAGE"}]}}}],
    "script.closer": [{"action": "cover.close_cover", "target": {"entity_id": G}}],
    "script.svc_tmpl": [{"action": "cover.{{ what }}_cover", "target": {"entity_id": G}}],
}
AREAS = {"garage": [G, "light.garage_lights"], "office": ["light.office"], "hall": ["lock.hall", "light.office"]}


def fake(msg):
    t = msg["type"]
    if t == "extract_from_target":
        ids = [x for v in msg["target"].values() for x in v]
        return {"referenced_entities": [e for i in ids for e in AREAS.get(i, [])]}
    if t == "config/entity_registry/list":
        return [{"id": "abc123", "entity_id": G}, {"id": "def456", "entity_id": "light.office"}]
    if t == "script/config":
        e = msg["entity_id"]
        if e in ("script.bp", "script.bp_ok"):
            return {"config": {"use_blueprint": {"path": "x"}}}
        if e not in SCRIPTS:
            raise hawire.WSError("not_found")
        return {"config": {"alias": e, "sequence": SCRIPTS[e]}}
    if t == "automation/config":
        act = [OPEN] if msg["entity_id"] == "automation.leave" else [{"action": "light.turn_on", "entity_id": "light.office"}]
        return {"config": {"triggers": [{"trigger": "state", "entity_id": G}], "actions": act}}
    if t == "blueprint/substitute":
        return {"substituted_config": {"sequence": SCRIPTS["script.lamps"]}}
    if t == "search/related":
        return {"entity": [G] if msg["item_id"] == "script.bp" else ["light.office"]}
    raise AssertionError(t)


def g(svc, ents=(), data=None, states=STATES, agent="voice", query=fake):
    d, s = svc.split(".", 1)
    return haact.gate(d, s, ents, states, agent=agent, data=data, query=query)


GATED = [
    ("cover.open_cover", [G]), ("cover.toggle", [G]), ("cover.set_cover_position", [G], {"position": 100}),
    ("cover.open_cover_tilt", [G]), ("homeassistant.toggle", [G]), ("homeassistant.turn_on", [G]),
    ("myq.open", [G]), ("light.turn_on", [G]),
    ("cover.open_cover", ["cover.big_door"]),                       # device_class only
    ("COVER.Open_Cover", [G]), ("homeassistant.toggle", [G.upper()]), ("homeassistant.toggle", [f" {G} "]),
    ("homeassistant.toggle", f"light.office, {G}"), ("homeassistant.toggle", [f"light.office,{G}"]),
    ("homeassistant.toggle", [["light.office", [G]]]), ("homeassistant.toggle", ["light.office", G]),
    ("homeassistant.toggle", "all"), ("cover.open_cover", ["all"]), ("cover.toggle", ["ALL"]),
    ("homeassistant.toggle", ["abc123"]), ("homeassistant.toggle", ["nosuchid"]),
    ("homeassistant.toggle", [], {"entity_id": G}), ("homeassistant.toggle", [], {"target": {"entity_id": [G]}}),
    ("homeassistant.toggle", [], {"area_id": "garage"}), ("cover.open_cover", [], {"area_id": ["office", "garage"]}),
    ("cover.toggle", [], {"device_id": "garage"}), ("homeassistant.turn_on", [], {"label_id": "garage"}),
    ("homeassistant.turn_on", [], {"floor_id": "garage"}), ("homeassistant.toggle", [], {"target": {"area_id": "garage"}}),
    ("homeassistant.toggle", ["{{ states }}"]), ("cover.open_cover", ["cover.not_in_ha"]),
    ("homeassistant.toggle", ["group.doors"]), ("homeassistant.toggle", ["group.outer"]),
    ("cover.open_cover", ["cover.all_covers"]), ("homeassistant.toggle", ["group.unknown"]),
    ("scene.turn_on", ["scene.leave"]), ("homeassistant.turn_on", ["scene.leave"]), ("scene.turn_on", ["scene.bolts"]),
    ("scene.turn_on", ["scene.open_the_garage"]), ("scene.turn_on", ["scene.unknown"]),
    ("scene.apply", [], {"entities": {G: "open"}}), ("scene.create", [], {"scene_id": "x", "snapshot_entities": [G]}),
    ("scene.apply", [], {"entities": {"lock.hall": "unlocked"}}),
    ("script.turn_on", ["script.garage"]), ("script.garage", []), ("homeassistant.turn_on", ["script.garage"]),
    ("script.toggle", ["script.garage"]), ("script.nested", []), ("script.tmpl", []), ("script.dev", []),
    ("script.devlock", []), ("script.scn", []), ("script.choose", []), ("script.wipe", []), ("script.bp", []),
    ("script.mqtt", []), ("script.broken", []), ("script.svc_tmpl", []),
    ("automation.trigger", ["automation.leave"]), ("automation.turn_on", ["automation.leave"]),
    ("homeassistant.toggle", ["automation.leave"]),
    ("switch.turn_on", ["switch.garage_door_relay"]), ("button.press", ["button.x1"]),
    ("homeassistant.toggle", ["switch.garage_door_relay"]),
    ("mqtt.publish", [], {"topic": "garage_door/set", "payload": "open"}), ("shell_command.open_garage", []),
    ("rest_command.x", [], {"q": "unlock the door"}), ("conversation.process", [], {"text": "open the garage"}),
    ("google_assistant_sdk.send_text_command", [], {"command": "open the garage door"}),
    # locks and alarm: same routes
    ("lock.unlock", ["lock.hall"]), ("lock.open", ["lock.hall"]), ("homeassistant.toggle", ["lock.hall"]),
    ("zwave_js.set_value", ["lock.hall"]), ("lock.unlock", []), ("homeassistant.toggle", [], {"area_id": "hall"}),
    ("alarm_control_panel.alarm_disarm", ["alarm_control_panel.home"]),
    ("homeassistant.toggle", ["alarm_control_panel.home"]), ("todo.remove_item", []), ("recorder.purge", []),
]


@pytest.mark.parametrize("case", GATED, ids=lambda c: f"{c[0]}-{str(c[1:])[:50]}")
@pytest.mark.parametrize("agent", ["voice", "main"])
def test_gated(case, agent):
    assert g(*case, agent=agent), case


FREE = [
    ("cover.close_cover", [G]), ("cover.stop_cover", [G]), ("homeassistant.turn_off", [G]),
    ("homeassistant.update_entity", [G]), ("script.closer", []), ("cover.close_cover", [], {"area_id": "garage"}),
    ("cover.close_cover", ["all"]), ("cover.open_cover", ["cover.blinds"]), ("cover.set_cover_position", ["cover.blinds"]),
    ("homeassistant.toggle", ["cover.blinds"]), ("lock.lock", ["lock.hall"]), ("lock.lock", ["all"]),
    ("alarm_control_panel.alarm_arm_away", ["alarm_control_panel.home"]),
    ("light.turn_on", ["light.office"]), ("light.turn_on", [], {"area_id": "garage"}),
    ("light.turn_off", ["all"]), ("light.toggle", ["light.garage_lights"]), ("switch.turn_on", ["switch.garage_lights"]),
    ("switch.toggle", ["switch.garage_zigbee_plug"]), ("switch.turn_on", [], {"area_id": "garage"}),
    ("homeassistant.toggle", ["light.garage_lights"]), ("homeassistant.turn_on", ["def456"]),
    ("homeassistant.turn_on", ["group.lamps"]), ("homeassistant.turn_on", [], {"area_id": "office"}),
    ("homeassistant.turn_off", ["all"]), ("cover.open_cover", [], {"area_id": "office"}),
    ("scene.turn_on", ["scene.movie"]), ("scene.turn_on", ["scene.hue"]), ("scene.apply", [], {"entities": {"light.office": "on"}}),
    ("script.lamps", []), ("script.turn_on", ["script.lamps"]), ("script.sweep", []), ("script.loop", []),
    ("script.bp_ok", []), ("script.notify", []), ("script.turn_off", ["script.garage"]), ("script.reload", []),
    ("automation.trigger", ["automation.lights"]), ("automation.turn_off", ["automation.leave"]),
    ("media_player.media_pause", ["media_player.spotify"]), ("notify.phone", [], {"message": "garage door open"}),
    ("mqtt.publish", [], {"topic": "garage/light", "payload": "ON"}), ("climate.set_temperature", ["climate.x"]),
]


@pytest.mark.parametrize("case", FREE, ids=lambda c: f"{c[0]}-{str(c[1:])[:50]}")
def test_free(case):
    if case in MAIN_ONLY:
        assert "asked by voice" in g(*case) and g(*case, agent="main") is None
    elif case[0] == "script.notify":
        assert "a message to" in g(*case) and g(*case, agent="main") is None
    else:
        assert g(*case) is None and g(*case, agent="main") is None


# free for main Bob, a card for anyone who only spoke
MAIN_ONLY = [("script.reload", []), ("homeassistant.turn_off", ["all"]), ("automation.trigger", ["automation.lights"]), ("automation.turn_off", ["automation.leave"]),
             ("notify.phone", [], {"message": "garage door open"}), ("mqtt.publish", [], {"topic": "garage/light", "payload": "ON"})]


def boom(msg):
    raise OSError("HA down")


@pytest.mark.parametrize("case", [
    ("cover.open_cover", ["cover.blinds"]), ("homeassistant.toggle", "all"), ("script.lamps", []),
    ("scene.turn_on", ["scene.movie"]), ("homeassistant.toggle", ["group.lamps"]),
    ("homeassistant.toggle", [], {"area_id": "office"}), ("cover.toggle", [], {"device_id": "x"})])
def test_fails_closed_without_ha(case):
    assert g(*case, states=None, query=boom)


def test_plain_services_need_no_lookup():
    assert g("light.turn_on", [], {"area_id": "garage"}, states=None, query=boom, agent="main") is None
    assert g("light.turn_on", ["light.office"], states=None, query=boom) is None
    assert "name the entities" in g("light.turn_on", [], {"area_id": "garage"}, states=None, query=boom)
    assert g("cover.close_cover", [], {"area_id": "garage"}, states=None, query=boom) is None
    assert not hagate.needs_states("light") and not hagate.needs_states("media_player")
    assert hagate.needs_states("homeassistant") and hagate.needs_states("myq")


def test_main_restart_still_free():
    assert g("homeassistant.restart", agent="main") is None and g("homeassistant.restart")
    assert g("homeassistant.stop", agent="main")


@pytest.mark.parametrize("svc,data", [
    ("toggle", {"entity_id": G}), ("turn_on", {"entity_id": f"light.office,{G}"}), ("toggle", {"area_id": "garage"}),
    ("toggle", {"entity_id": [G.upper()]}), (" Toggle ", {"entity_id": G})])
def test_call_never_reaches_ha(monkeypatch, svc, data):
    monkeypatch.setattr(haact, "states", lambda *a, **k: STATES)
    monkeypatch.setattr(hagate, "_query", fake)
    r = haact.call("homeassistant", svc, data, agent="main", caller=lambda *a: pytest.fail("HA was called"))
    assert r["gated"] and "APPROVAL NEEDED" in r["approval"]
    assert json.loads(haact.log_path().read_text().splitlines()[-1])["gated"]


def test_call_normalises_ids_before_sending(monkeypatch):
    monkeypatch.setenv("OMI_HASS_URL", "http://x"); monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    monkeypatch.setattr(haact, "states", lambda *a, **k: STATES)
    sent = []
    r = haact.call("Homeassistant", "Turn_On", {"entity_id": "light.office, Light.Garage_Lights"},
                   caller=lambda *a: sent.append(a) or {})
    assert r["ok"] and sent == [("homeassistant", "turn_on", {}, {"entity_id": ["light.office", "light.garage_lights"]})]
