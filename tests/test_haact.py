import json

import pytest

from omi_pipeline import haact, halisten, ledger, responder

STATES = [
    {"entity_id": "light.office", "state": "off", "attributes": {"friendly_name": "Office Light"}},
    {"entity_id": "light.kitchen_main", "state": "on", "attributes": {"friendly_name": "Kitchen Main", "brightness": 128}},
    {"entity_id": "light.kitchen_island", "state": "on", "attributes": {"friendly_name": "Kitchen Island"}},
    {"entity_id": "switch.porch", "state": "off", "attributes": {"friendly_name": "Porch Switch"}},
    {"entity_id": "climate.hallway", "state": "heat", "attributes": {"friendly_name": "Hallway", "temperature": 68}},
    {"entity_id": "scene.movie_night", "state": "scening", "attributes": {"friendly_name": "Movie Night"}},
    {"entity_id": "cover.bedroom_blinds", "state": "open", "attributes": {"friendly_name": "Bedroom Blinds", "current_position": 100}},
    {"entity_id": "cover.garage_door", "state": "closed", "attributes": {"friendly_name": "Garage Door", "device_class": "garage"}},
    {"entity_id": "lock.front_door", "state": "locked", "attributes": {"friendly_name": "Front Door"}},
    {"entity_id": "light.bed_left", "state": "off", "attributes": {"friendly_name": "Bed Left"}},
    {"entity_id": "switch.bed_heater", "state": "off", "attributes": {"friendly_name": "Bed Heater"}},
]


class Caller:
    def __init__(self):
        self.calls = []

    def __call__(self, domain, service, data, target):
        self.calls.append((domain, service, data, target))
        return {"context": {"id": f"ctx{len(self.calls)}", "parent_id": None, "user_id": "tokenuser"}}


@pytest.mark.parametrize("text,action,target", [
    ("Hey Bob, turn off the office light", "turn_off", "office light"),
    ("turn the kitchen lights on", "turn_on", "kitchen lights"),
    ("switch on the porch", "turn_on", "porch"),
    ("set the kitchen lights to 40%", "brightness", "kitchen lights"),
    ("set the thermostat to 70", "temperature", ""),
    ("activate movie night", "scene", "movie night"),
    ("set the bedroom blinds to 50 percent", "cover_position", "bedroom blinds"),
    ("close the bedroom blinds", "cover_position", "bedroom blinds"),
])
def test_classify(text, action, target):
    c = haact.classify(text)
    assert c and c["action"] == action and c["target"].strip() == target


@pytest.mark.parametrize("text", ["what's the weather", "turn off the lights in ten minutes",
                                  "why is the office light on", "remind me to call mom", ""])
def test_classify_not_home_control(text):
    assert haact.classify(text) is None


def test_resolve_single_and_group_and_ambiguous():
    assert haact.resolve({"action": "turn_off", "target": "office light"}, STATES) == (["light.office"], None)
    ents, _ = haact.resolve({"action": "turn_off", "target": "kitchen lights"}, STATES)
    assert sorted(ents) == ["light.kitchen_island", "light.kitchen_main"]
    ents, why = haact.resolve({"action": "turn_on", "target": "bed"}, STATES)  # light + switch: don't guess
    assert ents is None and "ambiguous" in why
    assert haact.resolve({"action": "turn_on", "target": "toaster"}, STATES)[1].startswith("no entity")
    assert haact.resolve({"action": "temperature", "target": "", "value": 70}, STATES) == (["climate.hallway"], None)


def test_gate():
    assert haact.gate("lock", "unlock", ["lock.front_door"])
    assert haact.gate("alarm_control_panel", "alarm_disarm", ["alarm_control_panel.home"])
    assert haact.gate("cover", "open_cover", ["cover.garage_door"], STATES)
    assert haact.gate("cover", "open_cover", ["cover.x"], [{"entity_id": "cover.x", "attributes": {"device_class": "garage"}}])
    assert haact.gate("todo", "remove_item", [])
    assert haact.gate("recorder", "purge", [])
    assert not haact.gate("cover", "close_cover", ["cover.garage_door"], STATES)
    assert not haact.gate("cover", "open_cover", ["cover.bedroom_blinds"], STATES)
    assert not haact.gate("light", "turn_on", ["light.office"])
    assert not haact.gate("lock", "lock", ["lock.front_door"])


def test_fast_executes_and_logs(monkeypatch):
    monkeypatch.setenv("OMI_HASS_URL", "http://ha"), monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    c = Caller()
    r = haact.fast(haact.classify("turn on the office light"), device="d1", turn_id="T1",
                   transcript="turn on the office light", caller=c, st=STATES)
    assert r["handled"] and r["ok"] and r["spoken"] == "Office Light on." and r["context_id"] == "ctx1"
    assert c.calls == [("light", "turn_on", {}, {"entity_id": ["light.office"]})]
    line = json.loads(haact.log_path().read_text().splitlines()[-1])
    assert line["source"] == "bob_voice_fast" and line["path"] == "fast" and line["turn_id"] == "T1"
    assert line["transcript"] == "turn on the office light" and line["context_id"] == "ctx1"
    assert haact.is_bob("ctx1")["source"] == "bob_voice_fast"


def test_fast_already_done_does_not_call(monkeypatch):
    monkeypatch.setenv("OMI_HASS_URL", "http://ha"), monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    c = Caller()
    r = haact.fast(haact.classify("turn off the office light"), device="d1", turn_id="T2",
                   transcript="x", caller=c, st=STATES)
    assert r["handled"] and r["already"] == "already off" and r["spoken"] == "Office Light is already off."
    assert c.calls == []
    assert any(r.get("reason") == "already-done" for r in ledger.recent())


def test_fast_fallbacks(monkeypatch):
    monkeypatch.setenv("OMI_HASS_URL", "http://ha"), monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    c = Caller()
    r = haact.fast(haact.classify("turn on the bed"), device="d", turn_id="T", transcript="", caller=c, st=STATES)
    assert not r["handled"] and "ambiguous" in r["fallback_reason"]
    r = haact.fast({"action": "cover_position", "target": "garage door", "value": 100}, device="d", turn_id="T",
                   transcript="", caller=c, st=STATES)
    assert not r["handled"] and r["fallback_reason"] == "gated"
    assert c.calls == []


def test_call_gated_returns_approval_and_logs(monkeypatch):
    monkeypatch.setenv("OMI_HASS_URL", "http://ha"), monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    c = Caller()
    r = haact.call("lock", "unlock", {"entity_id": "lock.front_door"}, agent="main", caller=c)
    assert r["gated"] and r["approval"].startswith("APPROVAL NEEDED: lock.unlock")
    assert c.calls == []
    line = json.loads(haact.log_path().read_text().splitlines()[-1])
    assert line["source"] == "bob_main" and line["result"].startswith("refused")


def test_agent_call_sources(monkeypatch):
    monkeypatch.setenv("OMI_HASS_URL", "http://ha"), monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    c = Caller()
    haact.call("light", "turn_on", {"entity_id": "light.office"}, agent="voice", turn_id="T9", caller=c)
    haact.call("light", "turn_off", {"entity_id": "light.office"}, agent="main", caller=c)
    rows = haact.recent(5)
    assert [r["source"] for r in rows] == ["bob_main", "bob_voice_agent"]
    assert "Main Bob: light.turn_off on light.office" in haact.summary_line(rows[0])


def _ev(et, data, cid="c1", uid=None, pid=None):
    return {"event_type": et, "data": data, "context": {"id": cid, "user_id": uid, "parent_id": pid}}


def test_listener_classification(monkeypatch):
    monkeypatch.setenv("OMI_HASS_URL", "http://ha"), monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    cl = halisten.Classifier(token_user="tok", users={"u2": "Kid"}, window=10)
    svc = {"domain": "light", "service": "turn_on", "service_data": {"entity_id": "light.office"}}
    # Bob's own call is already in the log -> listener skips it (no duplicate line)
    haact.call("light", "turn_on", {"entity_id": "light.office"}, agent="voice", caller=lambda *a: {"context": {"id": "bobctx"}})
    assert cl.on_event(_ev("call_service", svc, "bobctx", "tok")) is None
    r = cl.on_event(_ev("call_service", svc, "c2", "tok"))
    assert r["source"] == "bob_other" and r["entities"] == ["light.office"]
    r = cl.on_event(_ev("call_service", {**svc, "service_data": {}, "target": {"entity_id": ["light.x"]}}, "c3", "u2"))
    assert r["source"] == "ha_user" and r["user"] == "Kid" and r["path"] == "ha_direct" and r["entities"] == ["light.x"]
    assert cl.on_event(_ev("call_service", svc, "c4")) is None          # plain automation: not logged
    cl.on_event(_ev("automation_triggered", {"name": "x", "source": "sentence 'movie time'"}, "auto1"), now=100)
    r = cl.on_event(_ev("call_service", svc, "auto1"), now=101)
    assert r["source"] == "ha_voice_automation"
    cl.on_event(_ev("state_changed", {"entity_id": "assist_satellite.kitchen", "new_state": {"state": "processing"}}), now=200)
    r = cl.on_event(_ev("call_service", svc, "c5"), now=203)
    assert r["source"] == "voice_satellite" and r["device"] == "assist_satellite.kitchen"
    assert cl.on_event(_ev("call_service", svc, "c6"), now=230) is None
    assert cl.on_event(_ev("call_service", {"domain": "system_log", "service": "write"}, "c7", "u2")) is None


@pytest.mark.parametrize("own,parent", [("auto2", None), ("step", "auto2")])
def test_an_automation_during_a_voice_turn_is_not_the_speakers(own, parent):
    """2026-12-26 10:27:55: motion switched the Loft lights on while he talked to the PineVoice, and the log said that it had done that."""
    cl = halisten.Classifier(token_user="tok", users={}, window=10); svc = {"domain": "light", "service": "turn_on", "service_data": {"entity_id": "light.loft_lights"}}
    cl.on_event(_ev("state_changed", {"entity_id": "assist_satellite.pinevoice", "new_state": {"state": "listening"}}), now=100)
    cl.on_event(_ev("automation_triggered", {"name": "Loft lights", "source": "state of binary_sensor.loft_motion"}, "auto2"), now=102)
    assert cl.on_event(_ev("call_service", svc, own, pid=parent), now=102) is None
    r = cl.on_event(_ev("call_service", svc, "said"), now=103); assert r["source"] == "voice_satellite" and r["device"] == "assist_satellite.pinevoice"


def test_write_dedupes_by_context():
    haact.write({"source": "ha_user", "context_id": "dup"})
    haact.write({"source": "ha_user", "context_id": "dup"})
    assert len(haact.log_path().read_text().splitlines()) == 1


def test_already_done():
    assert haact.state_holds("turn_off", ["light.office"], STATES) == "already off"
    assert haact.state_holds("turn_on", ["light.office"], STATES) is None
    assert haact.state_holds("turn_on", ["light.kitchen_main"], STATES, {"brightness_pct": 50}) == "already on"
    assert haact.state_holds("turn_on", ["light.kitchen_main"], STATES, {"brightness_pct": 90}) is None
    assert haact.state_holds("set_temperature", ["climate.hallway"], STATES, {"temperature": 68}) == "already set"
    assert haact.state_holds("turn_off", ["light.missing"], STATES) is None


# --- responder integration ------------------------------------------------------------------------
class NoAgent:
    def __init__(self):
        self.asked = []

    def answer(self, q, ctx, device):
        self.asked.append((q, ctx))
        return "ok"


def test_responder_fast_path_no_agent(monkeypatch, tmp_path):
    monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path / "intake"))
    monkeypatch.setenv("OMI_HASS_URL", "http://ha"), monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    c = Caller()
    monkeypatch.setattr(haact, "states", lambda max_age=20.0: STATES)
    monkeypatch.setattr(haact, "_default_call", c)
    said = []
    monkeypatch.setattr(responder, "_say", lambda d, t, k: said.append(t) or True)
    monkeypatch.setattr(responder.voiceguard, "telegram_send", lambda m: True)
    be = NoAgent()
    r = responder.handle("devH", {"question": "turn on the office light"}, be)
    assert r["kind"] == "ha" and r["ok"] and said == ["Office Light on."] and be.asked == []
    assert r["answer_latency_s"] < 1.5
    assert json.loads(haact.log_path().read_text().splitlines()[-1])["source"] == "bob_voice_fast"


def test_responder_fallback_goes_to_agent_with_reason(monkeypatch, tmp_path):
    monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path / "intake"))
    monkeypatch.setenv("OMI_HASS_URL", "http://ha"), monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    monkeypatch.setattr(haact, "states", lambda max_age=20.0: STATES)
    monkeypatch.setattr(responder, "_say", lambda d, t, k: True)
    monkeypatch.setattr(responder.voiceguard, "telegram_send", lambda m: True)
    be = NoAgent()
    r = responder.handle("devI", {"question": "turn on the bed"}, be)
    assert be.asked and "omi__ha_call" in be.asked[0][1] and "ambiguous" in be.asked[0][1]
    assert "ambiguous" in r["ha_fallback"]


def test_gate_restart_by_agent():
    assert haact.gate("homeassistant", "restart", [], agent="main") is None
    assert haact.gate("homeassistant", "reload_all", [], agent="main") is None
    assert haact.gate("homeassistant", "restart", [], agent="voice")
    assert haact.gate("homeassistant", "restart", [])
    assert haact.gate("homeassistant", "stop", [], agent="main")
    assert haact.gate("lock", "unlock", ["lock.front_door"], agent="main")
    assert haact.gate("alarm_control_panel", "alarm_disarm", ["alarm_control_panel.home"], agent="main")
    assert haact.gate("recorder", "purge", [], agent="main")
    assert haact.gate("recorder", "purge_entities", [], agent="main")
    st = [{"entity_id": "cover.garage_door", "attributes": {"device_class": "garage"}}]
    assert haact.gate("cover", "open_cover", ["cover.garage_door"], st, agent="main")


def test_call_main_restart_not_gated_but_logged(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_HA_LOG", str(tmp_path / "log.jsonl"))
    monkeypatch.setattr(haact, "configured", lambda: False)
    r = haact.call("homeassistant", "restart", agent="main")
    assert not r.get("gated")
    r = haact.call("homeassistant", "restart", agent="voice")
    assert r["gated"] and "APPROVAL NEEDED" in r["approval"]
    r = haact.call("lock", "unlock", entities=["lock.front_door"], agent="main")
    assert r["gated"]
