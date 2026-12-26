"""The aquarium's pump and heater and the thermostat's emergency heat: never by voice, whatever the way. And the names that were mixed up."""
import json

import pytest

from omi_pipeline import haact, hawire, offvoice

PUMP, HEATER, LAMPS, HEAT = "switch.fishtank_outlet_1", "switch.fishtank_outlet_2", "switch.fishtank_outlet_3", "switch.main_house_thermostat_emergency_heat"
COPIES = ["switch.fishtank_power_strip_socket_1", "switch.fishtank_power_strip_switch_1", "switch.fishtank_power_strip_socket_2", "switch.fishtank_power_strip_switch_2"]
ALL = [PUMP, HEATER, HEAT, *COPIES]


def e(i, name, state="on", aliases=(), area=None, **a):
    return {"entity_id": i, "state": state, "attributes": {"friendly_name": name, **a}, "_aliases": list(aliases), "_area": area}


ST = [
    e(PUMP, "Aquarium Pump", aliases=["Aquarium Pump"], area="Master Bedroom"), e(HEATER, "Aquarium Heater", area="Master Bedroom"), e(LAMPS, "Aquarium Lights", area="Master Bedroom"),
    e(COPIES[0], "Aquarium Pump (cloud copy) Socket"), e(COPIES[1], "Fishtank Power Strip Switch 1"), e(COPIES[2], "Aquarium Heater (cloud copy) Socket"),
    e(COPIES[3], "Fishtank Power Strip Switch 2"), e(HEAT, "Main House Thermostat Emergency heat", "off", area="Downstairs Hallway"),
    e("climate.downstairs", "Main House Thermostat", "heat_cool", temperature=68), e("switch.outdoor_smart_plug", "Outdoor Plug", area="Outside"),
    e("light.garden_light", "Garden Light", area="Outside"), e("light.garden_light_2", "Garden Light", area="Outside"), e("light.garden_lights", "Garden Lights"),
    e("light.outside_lights", "Outside Lights", aliases=["outdoor lights"]), e("light.outside_shop_light", "Outside Shop Light", area="Outside"),
    e("light.loft_lights", "Loft Lights", entity_id=["light.loft_a", "light.loft_b"], area="The Loft"), e("light.loft_a", "Loft Overhead", area="The Loft"),
    e("light.loft_b", "Loft Wall Lights", area="The Loft"), e("switch.duck_hut", "Duck Hut", area="Yard"),
    e("group.aquarium", "Everything at the aquarium", entity_id=[PUMP, LAMPS]), e("group.house", "The house", entity_id=["group.aquarium", "light.loft_a"]),
    e("switch.night_group", "Night group", entity_id=[HEATER, "switch.duck_hut"]), e("scene.away", "Away", entity_id=["light.loft_a", HEAT]),
    e("scene.lamps", "Lamps", entity_id=[LAMPS]), e("script.holiday", "Holiday", "off"), e("script.nested", "Nested", "off"), e("script.fish_lamps", "Fish lamps", "off"),
    e("script.by_device", "By device", "off"), e("script.templated", "Templated", "off"), e("automation.too_hot", "Too hot", "on"),
]
STEPS = {
    "script.holiday": {"sequence": [{"action": "light.turn_off", "target": {"entity_id": "light.loft_a"}}, {"choose": [{"conditions": [], "sequence": [
        {"action": "switch.turn_off", "target": {"entity_id": [HEATER]}}]}]}]},
    "script.nested": {"sequence": [{"action": "script.holiday"}]},
    "script.fish_lamps": {"sequence": [{"action": "switch.turn_on", "target": {"entity_id": LAMPS}}]},
    "script.by_device": {"sequence": [{"action": "homeassistant.turn_off", "target": {"device_id": "strip"}}]},
    "script.templated": {"variables": {"x": 1}, "sequence": [{"action": "switch.turn_off", "target": {"entity_id": "{{ '" + PUMP + "' }}"}}]},
    "automation.too_hot": {"triggers": [], "actions": [{"action": "switch.turn_off", "target": {"entity_id": HEATER}}]},
}


class HA:
    """Home Assistant's websocket for the lookups, and what it was told to do."""
    calls: list = []
    down = False

    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def close(self): pass
    def ping(self, *a, **k): return True

    def command(self, m, timeout=None):
        if HA.down:
            raise OSError("no Home Assistant")
        if m["type"].endswith("/config") and "entity_id" in m:
            return {"config": STEPS.get(m["entity_id"])}
        if m["type"] == "extract_from_target":
            t = m["target"]
            return {"referenced_entities": [PUMP, HEATER, LAMPS] if t.get("device_id") == ["strip"] or t.get("area_id") == ["bedroom"] else ["switch.duck_hut"]}
        if m["type"] == "call_service":
            HA.calls.append((m["domain"], m["service"], m.get("target"), m["service_data"]))
            return {"context": {"id": f"c{len(HA.calls)}"}}
        return []


@pytest.fixture
def ha(monkeypatch, tmp_path):
    for k, v in {"OMI_HASS_URL": "http://ha.invalid", "OMI_HASS_TOKEN": "t", "OMI_HA_LOG": str(tmp_path / "ha.jsonl"), "OMI_INTAKE_DIR": str(tmp_path), "OMI_HA_WS_PERSIST": "0"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("OMI_OFF_VOICE", raising=False)
    haact.reset(); HA.calls, HA.down = [], False
    monkeypatch.setattr(hawire, "HAWS", HA)
    monkeypatch.setattr(haact, "states", lambda max_age=20.0: ST)
    monkeypatch.setattr(haact, "meta", lambda max_age=600.0: {})
    yield tmp_path / "ha.jsonl"
    haact.reset()


def say(text, device="omi-phone"):
    return haact.fast(haact.classify(text), device=device, turn_id="t", transcript=text)


@pytest.mark.parametrize("device", ["omi-phone", "omi-pendant", "voice-pe-living-room", "pinevoice", "shared", None])
@pytest.mark.parametrize("service", ["turn_on", "turn_off", "toggle"])
@pytest.mark.parametrize("entity", ALL)
def test_never_by_name(ha, device, service, entity):
    for d in ("switch", "homeassistant"):
        r = haact.call(d, service, {}, entities=[entity], device=device)
        assert r.get("off_voice") and not r["ok"] and not r.get("gated") and "send no card" in r["error"] and offvoice.LINE in r["error"]
    assert HA.calls == []


@pytest.mark.parametrize("call", [
    ("switch", "turn_off", {}, ["all"]), ("homeassistant", "turn_off", {}, ["all"]), ("homeassistant", "turn_off", {"area_id": "bedroom"}, []),
    ("switch", "turn_off", {"target": {"area_id": ["bedroom"]}}, []), ("switch", "toggle", {"device_id": "strip"}, []),
    ("switch", "turn_off", {"entity_id": f"switch.duck_hut, {PUMP.upper()}"}, []), ("homeassistant", "turn_off", {}, ["group.aquarium"]),
    ("homeassistant", "turn_on", {}, ["group.house"]), ("switch", "turn_on", {}, ["switch.night_group"]), ("scene", "turn_on", {}, ["scene.away"]),
    ("scene", "apply", {"entities": {HEATER: "on"}}, []), ("script", "turn_on", {}, ["script.holiday"]), ("script", "holiday", {}, []),
    ("script", "nested", {}, []), ("script", "by_device", {}, []), ("script", "templated", {}, []), ("homeassistant", "turn_on", {}, ["script.nested"]),
    ("automation", "trigger", {}, ["automation.too_hot"]), ("automation", "turn_off", {}, ["automation.too_hot"]), ("climate", "set_aux_heat", {"aux_heat": True}, ["climate.downstairs"]),
])
def test_never_through_something_else(ha, call):
    d, s, data, ents = call
    r = haact.call(d, s, data, entities=ents, device="omi-phone")
    assert r.get("off_voice") and HA.calls == []
    assert json.loads(ha.read_text().splitlines()[-1])["result"] == "refused: off by voice"


@pytest.mark.parametrize("entity", ALL)
def test_also_when_home_assistant_cannot_be_read(ha, monkeypatch, entity):
    def gone(max_age=20.0): raise OSError("down")
    monkeypatch.setattr(haact, "states", gone); HA.down = True
    assert haact.call("switch", "turn_off", {}, entities=[entity], device="omi-phone").get("off_voice")
    r = haact.call("switch", "turn_off", {"area_id": "bedroom"}, device="omi-phone")
    assert not r["ok"] and HA.calls == []  # unknown what is in there: not switched either


@pytest.mark.parametrize("entity", [PUMP, HEATER, HEAT])
def test_damon_in_telegram_still_can(ha, entity):
    assert haact.call("switch", "turn_off", {}, entities=[entity], agent="main")["ok"] and len(HA.calls) == 1


@pytest.mark.parametrize("text", ["turn off the aquarium pump", "turn on the aquarium heater", "turn off the fish tank pump", "switch the fishtank heater off", "turn on the emergency heat",
                                  "turn off emergency heat", "turn on the aquarium pump", "turn on the main house thermostat emergency heat"])
def test_one_short_line(ha, text):
    r = say(text); assert r["handled"] and not r["ok"] and r["spoken"] == offvoice.LINE and HA.calls == []


def test_the_lamps_and_the_pump(ha):
    r = say("turn off the aquarium lights and the aquarium pump")
    assert [c[2]["entity_id"] for c in HA.calls] == [[LAMPS]] and r["spoken"].startswith("Aquarium Lights off.") and "off by voice" in r["spoken"]


# --- what has to go on working
@pytest.mark.parametrize("text,entity", [("turn off the aquarium lights", LAMPS), ("turn off the aquarium light", LAMPS), ("turn off all the loft lights", "light.loft_lights"),
                                         ("turn off all the outside lights", "light.outside_lights"), ("turn off the outdoor lights", "light.outside_lights"),
                                         ("turn off the garden lights", "light.garden_lights"), ("turn off all of the garden lights", "light.garden_lights"),
                                         ("turn off the garden light", "light.garden_light"), ("turn off the outdoor plug", "switch.outdoor_smart_plug"),
                                         ("turn off the duck hut light", "switch.duck_hut")])
def test_names(ha, text, entity):
    r = say(text); assert r["ok"] and HA.calls[0][2]["entity_id"] == [entity] and len(HA.calls) == 1


def test_outdoor_lights_without_the_alias(ha, monkeypatch):
    """Home Assistant may be without that alias: then never the plug."""
    st = [s for s in ST if s["entity_id"] != "light.outside_lights"]
    monkeypatch.setattr(haact, "states", lambda max_age=20.0: st); say("turn off the outdoor lights"); assert not any("switch.outdoor_smart_plug" in c[2]["entity_id"] for c in HA.calls)


@pytest.mark.parametrize("text", ["turn off the thermostat", "turn on the main house thermostat", "turn off the thermostat lights"])
def test_the_thermostat_is_not_its_emergency_heat(ha, text):
    """It was the only switch with that word in its name, so it got switched. Now the agent takes it, which knows the thermostat."""
    r = say(text); assert not r["handled"] and HA.calls == []


def test_the_thermostat_works(ha):
    assert say("set the thermostat to 70")["ok"] and HA.calls[0][:2] == ("climate", "set_temperature")
    assert haact.call("climate", "set_hvac_mode", {"hvac_mode": "heat"}, entities=["climate.downstairs"], device="omi-phone")["ok"]


@pytest.mark.parametrize("call", [("scene", "turn_on", "scene.lamps"), ("script", "turn_on", "script.fish_lamps"), ("homeassistant", "turn_on", "group.nothing_of_it"), ("switch", "turn_off", LAMPS),
                                  ("light", "turn_off", "all")])
def test_no_false_refusal(ha, call):
    assert not haact.call(call[0], call[1], {}, entities=[call[2]], device="omi-phone").get("off_voice")


def test_more_of_them_by_setting(ha, monkeypatch):
    monkeypatch.setenv("OMI_OFF_VOICE", "switch.duck_hut, light.loft_a")
    assert haact.call("switch", "turn_off", {}, entities=["switch.duck_hut"], device="omi-phone").get("off_voice")
    assert haact.call("light", "turn_off", {}, entities=["light.loft_lights"], device="omi-phone").get("off_voice")  # one of its lamps
    assert haact.call("light", "turn_off", {}, entities=["light.garden_lights"], device="omi-phone")["ok"]


def test_the_whole_way_from_his_words(ha, monkeypatch):
    """One line, at once: no agent, no card."""
    from omi_pipeline import responder
    said, sent = [], []

    class Nobody:
        def ask(self, *a, **k): raise AssertionError("the agent was asked")
    monkeypatch.setattr(responder, "_say", lambda d, t, k: said.append(t) or True)
    monkeypatch.setattr(responder.voiceguard, "telegram_send", lambda m: sent.append(m) or True)
    r = responder.handle("devOff", {"question": "turn off the aquarium pump"}, Nobody())
    assert said == [offvoice.LINE] and r["kind"] == "ha" and not r["ok"] and HA.calls == [] and "APPROVAL" not in str(sent)


DRIVE = [e("light.driveway_light", "Driveway Light", area="Outside"), e("light.driveway_flood_left", "Driveway Flood Left", area="Outside"), e("switch.driveway_lantern", "Driveway Lantern Light", area="Outside")]


@pytest.mark.parametrize("text", ["turn on all the driveway lights", "turn off all driveway lights", "turn off all of the driveway lights"])
def test_all_of_them_is_not_the_one_of_that_name(ha, monkeypatch, text):
    """One was switched, and "done" was said for all. Several lights and switches: the agent sorts them out."""
    monkeypatch.setattr(haact, "states", lambda max_age=20.0: ST + DRIVE); assert not say(text)["handled"] and HA.calls == []


def test_all_of_them_when_there_are_only_lights(ha, monkeypatch):
    monkeypatch.setattr(haact, "states", lambda max_age=20.0: ST + DRIVE[:2]); say("turn off all the driveway lights"); assert sorted(HA.calls[0][2]["entity_id"]) == ["light.driveway_flood_left", "light.driveway_light"]


@pytest.mark.parametrize("text", ["turn off the driveway light", "turn off the driveway lights"])
def test_the_one_by_its_name(ha, monkeypatch, text):
    monkeypatch.setattr(haact, "states", lambda max_age=20.0: ST + DRIVE); say(text); assert HA.calls[0][2]["entity_id"] == ["light.driveway_light"]
