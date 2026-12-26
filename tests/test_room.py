"""Room speaker (HA Voice PE) turns. Fake agent, fake HA, no network, nothing spoken."""
import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from omi_pipeline import haact, ingest, ledger, mode, outreach, responder, room, speak, turns, voiceguard

PE, TOKEN = "voice-pe", "t0k"


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path / "intake"))
    monkeypatch.setenv("OMI_ANSWER_ENABLED", "1")
    monkeypatch.setenv("OMI_ANSWER_ACK_S", "0.2")
    monkeypatch.setenv("OMI_FOLLOWUP_OPEN", "question")
    for k in ("OMI_HASS_URL", "OMI_HASS_TOKEN", "OMI_TTS_URL"):
        monkeypatch.delenv(k, raising=False)
    room.reset()
    speak._items.clear(); speak._queues.clear()
    tg = []
    monkeypatch.setattr(voiceguard, "telegram_send", lambda text: tg.append(text) or True)
    yield tg
    room.reset()


@pytest.fixture
def srv(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_TTS_URL", "http://127.0.0.1:1/none")
    monkeypatch.setenv("OMI_TTS_PRERENDER", "0")
    s = ingest.make_server(tmp_path / "intake", "127.0.0.1", 0, token=TOKEN)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_address[1]}"
    s.shutdown()


def post(url, body, tok=TOKEN):
    r = urllib.request.Request(url, json.dumps(body).encode(), {"authorization": f"Bearer {tok}"}, method="POST")
    try:
        with urllib.request.urlopen(r, timeout=10) as x:
            return x.status, json.loads(x.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


class Gateway(responder.OpenClawAnswer):
    """The real backend class with the HTTP hop to the gateway replaced: records the hook body, then 'speaks'."""

    def __init__(self, monkeypatch, say="Rain tomorrow.", to=None, delay=0.05, base=None, ok=True):
        super().__init__(fallback=type("F", (), {"answer": lambda *a: "Fallback answer."})())
        self.bodies, self.spoken = [], []
        real = urllib.request.urlopen
        monkeypatch.setenv("OMI_OPENCLAW_HOOK_URL", "http://gateway.test")
        monkeypatch.setenv("OMI_OPENCLAW_HOOK_TOKEN", "x")

        def urlopen(req, *a, **k):
            if "gateway.test" not in getattr(req, "full_url", ""):
                return real(req, *a, **k)
            if not ok:
                raise OSError("gateway down")
            b = json.loads(req.data); self.bodies.append(b)
            dev = to or b["message"].split('device = "')[1].split('"')[0]

            def talk():
                self.spoken.append(post(f"{base}/v1/speak?device={dev}", {"text": say}) if base
                                   else speak.enqueue(dev, say))
            if say:
                threading.Timer(delay, talk).start()

            class R:
                read = staticmethod(lambda: b'{"ok": true}')
                __enter__ = lambda s: s
                __exit__ = lambda *a: None
            return R()
        monkeypatch.setattr(urllib.request, "urlopen", urlopen)


def test_local_answer_and_nothing_for_the_phone(env):
    r = room.run(PE, "What time is it?")
    assert r["text"].startswith("It's ") and r["kind"] == "fast" and not r["continue"]
    assert not speak._queues.get("omi-phone") and not speak._queues.get(PE) and env == []


def test_agent_turn_over_http(srv, monkeypatch, env):
    gw = Gateway(monkeypatch, "Rain tomorrow. Want the hourly forecast?", base=srv)
    monkeypatch.setattr(responder, "backend", lambda: gw)
    code, r = post(f"{srv}/v1/voice/text-turn", {"device": PE, "text": "What's the weather tomorrow?", "ha_conversation_id": "c1"})
    assert code == 200 and r["text"] == "Rain tomorrow. Want the hourly forecast?" and r["continue"]
    b = gw.bodies[0]
    assert b["sessionKey"] == "hook:voice:room" and b["deliver"] is True
    m = b["message"]
    assert "NOT verified" in m and "Omi pendant" not in m and f'device = "{PE}-t{r["turn_id"]}"' in m
    code, r2 = post(f"{srv}/v1/voice/text-turn", {"device": PE, "text": "Yes", "ha_conversation_id": "c1"})
    assert r2["text"] and "Bob just said" in gw.bodies[1]["message"]  # a bare 'yes' to Bob's question isn't dropped
    assert not speak._queues.get("omi-phone")


def test_next_question_knows_the_last_answer(monkeypatch):
    gw = Gateway(monkeypatch, "The capital of Peru is Lima.")
    room.run(PE, "What's the capital of Peru?", be=gw)
    assert "Just before" not in gw.bodies[0]["message"]
    room.run(PE, "How many people live there?", be=gw)
    assert 'you said: "The capital of Peru is Lima."' in gw.bodies[1]["message"]
    room._last[PE]["at"] -= 200
    room.run(PE, "Who painted the Mona Lisa?", be=gw)
    assert "Just before" not in gw.bodies[2]["message"]


def test_http_validation(srv, monkeypatch):
    u = f"{srv}/v1/voice/text-turn"
    assert post(u, {"device": PE, "text": "hi"}, tok="bad")[0] == 401
    assert post(u, {"device": "omi-phone", "text": "hi"})[0] == 400
    assert post(u, {"device": PE + "-t12345678", "text": "hi"})[0] == 400
    assert post(u, {"device": PE, "text": "  "})[0] == 400
    assert post(u, {"device": PE, "text": "x" * 501})[0] == 400
    monkeypatch.setenv("OMI_ROOM_ENABLED", "0")
    assert post(u, {"device": PE, "text": "what time is it"})[0] == 503


def test_late_answer_is_never_played(monkeypatch, env):
    gw = Gateway(monkeypatch, "Too late.", delay=0.6)
    r = room.run(PE, "Who won the 1986 world series?", be=gw, wait=0.3)
    assert r["late"] and r["text"] == room.LATE
    time.sleep(0.5)
    assert gw.spoken[0]["room"] == "late" and not any(speak._queues.values()) and env == []  # hook delivers it


def test_late_answer_does_not_land_in_the_next_turn(monkeypatch):
    slow, quick = Gateway(monkeypatch, "Old answer.", delay=0.6), None
    room.run(PE, "Who won the 1986 world series?", be=slow, wait=0.2)
    quick = Gateway(monkeypatch, "New answer.", delay=0.7)
    assert room.run(PE, "What's the capital of Peru?", be=quick, wait=3)["text"] == "New answer."


def test_late_local_answer_goes_to_telegram(env):
    class Slow:
        def answer(self, *a):
            time.sleep(0.5); return "Lima."
    assert room.run(PE, "What's the capital of Peru?", be=Slow(), wait=0.2)["late"]
    time.sleep(0.6)
    assert any("Lima." in x for x in env)


def test_wrong_device_goes_to_the_room_not_the_phone(srv, monkeypatch):
    gw = Gateway(monkeypatch, "Lima.", to="omi-phone", base=srv)
    monkeypatch.setattr(responder, "backend", lambda: gw)
    assert post(f"{srv}/v1/voice/text-turn", {"device": PE, "text": "What's the capital of Peru?"})[1]["text"] == "Lima."
    assert not speak._queues.get("omi-phone")


def test_phone_speech_untouched(srv):
    assert room.misdirected("omi-phone") is None
    assert post(f"{srv}/v1/speak?device=omi-phone", {"text": "Hello"})[0] == 202
    assert len(speak._queues["omi-phone"]) == 1
    room._turns[PE] = {"id": "1" * 8, "device": PE, "at": time.time(), "open": True, "lines": [], "agent": True}
    turns.start("omi-phone", {"question": "x"}, time.time())  # both waiting: the phone keeps its answer
    assert post(f"{srv}/v1/speak?device=omi-phone", {"text": "For the phone"})[0] == 202
    assert len(speak._queues["omi-phone"]) == 2 and not room._turns[PE]["lines"]


def test_phone_prompt_and_session_unchanged(monkeypatch):
    gw = Gateway(monkeypatch, None)
    gw.answer("What's up?", "ctx", "omi-phone")
    b = gw.bodies[0]
    assert b["sessionKey"] == "hook:voice:damon" and b["deliver"] is True and b["name"] == "Hey Bob voice"
    assert b["message"].startswith("[VOICE REQUEST] " + voiceguard.ACTION_SYSTEM) and "room" not in b["message"].lower()


@pytest.mark.parametrize("q", ["Open the garage", "Get the garage door open", "Raise the garage", "Unlock the front door",
                               "I want you to delete my calendar", "Email Sam the plan", "Text mom I'm late",
                               "Can you buy more coffee?", "Let me in, open the gate", "Turn off the alarm system"])
def test_gated_words_ask_damon(monkeypatch, env, q):
    gw = Gateway(monkeypatch)
    r = room.run(PE, q, be=gw)
    assert r["kind"] == "confirmation" and "Damon's OK" in r["text"] and gw.bodies == []
    assert len(env) == 1 and "not verified" in env[0] and q in env[0]


@pytest.mark.parametrize("q", ["Is the garage door open?", "What time does the garage open?", "Play Call Me Maybe",
                               "What do you call a baby goat?", "Did the package send?"])
def test_questions_reach_the_agent(monkeypatch, q):
    assert room.run(PE, q, be=Gateway(monkeypatch, "Sure."))["text"] == "Sure."


def test_gateway_down_uses_fallback(monkeypatch):
    assert room.run(PE, "What's the capital of Peru?", be=Gateway(monkeypatch, ok=False))["text"] == "Fallback answer."


def test_silent_mode_says_nothing(monkeypatch, env):
    mode._write({**mode._read(), "mode": "silent"})
    gw = Gateway(monkeypatch, None)
    t = time.time()
    r = room.run(PE, "What's the capital of Peru?", be=gw)
    assert r["text"] == "" and time.time() - t < 3 and "do NOT call omi__speak" in gw.bodies[0]["message"]


def test_same_words_from_phone_and_pe(monkeypatch):
    ledger.admit("omi-wake", "omi-phone", "What time is it?")
    assert room.run(PE, "what time is it")["kind"] == "duplicate"


def test_no_thanks_ends_quietly(monkeypatch):
    gw = Gateway(monkeypatch, "Want more?")
    assert room.run(PE, "What's the capital of Peru?", "c", be=gw)["continue"]
    assert room.run(PE, "no thanks", "c", be=gw)["text"] == "" and len(gw.bodies) == 1


def test_test_channel_is_silent(monkeypatch, env, tmp_path):
    gw = Gateway(monkeypatch, "Lima.")
    d = PE + "-test"
    assert room.run(d, "What's the capital of Peru?", be=gw)["text"] == "Lima."
    assert gw.bodies[0]["deliver"] is False and gw.bodies[0]["sessionKey"] == "hook:voice:roomtest"
    room.run(d, "unlock the front door", be=gw); room.run(d, "silent mode", be=gw)
    assert env == [] and mode.current() == "normal"
    assert ledger.admit("omi-wake", "omi-phone", "What's the capital of Peru?")["act"]


# --- home control from the room --------------------------------------------------------------------
ST = [{"entity_id": e, "state": "off", "attributes": {"friendly_name": n, **a}} for e, n, a in (
    ("light.office", "Office Light", {}), ("cover.garage", "Garage Door", {"device_class": "garage"}),
    ("script.x", "X", {}), ("climate.hall", "Hall", {}))]


@pytest.fixture
def ha(monkeypatch):
    monkeypatch.setenv("OMI_HASS_URL", "http://x"); monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    calls = []
    monkeypatch.setattr(haact, "states", lambda *a, **k: ST)
    monkeypatch.setattr(haact, "annotate", lambda st, m=None: st)
    monkeypatch.setattr(haact, "_default_call", lambda *a: calls.append(a) or {})
    return calls


def test_light_runs(ha):
    r = room.run(PE, "turn on the office light")
    assert r["text"] == "Office Light on." and ha == [("light", "turn_on", {}, {"entity_id": ["light.office"]})]


@pytest.mark.parametrize("d,s,e", [("light", "turn_on", "light.office"), ("climate", "set_temperature", "climate.hall"),
                                   ("homeassistant", "turn_off", "light.office"), ("timer", "start", "timer.tea")])
def test_room_may(ha, d, s, e):
    assert haact.call(d, s, {"entity_id": e}, device=PE)["ok"]


@pytest.mark.parametrize("d,s,e", [("notify", "phone", None), ("automation", "turn_off", "automation.a"), ("shell_command", "x", None),
                                   ("homeassistant", "turn_off", "automation.a"), ("homeassistant", "toggle", "cover.garage"),
                                   ("cover", "open_cover", "cover.garage"), ("lock", "unlock", "lock.a"),
                                   ("homeassistant", "restart", None), ("homeassistant", "turn_off", None)])
def test_room_may_not(ha, d, s, e):
    assert haact.call(d, s, {"entity_id": e} if e else {}, device=PE)["gated"] and ha == []


def test_same_calls_still_free_for_the_phone(ha, monkeypatch):
    from omi_pipeline import hagate
    monkeypatch.setattr(hagate, "_query", lambda m: {"config": {"actions": [{"action": "light.turn_on", "target": {"entity_id": "light.office"}}]}})
    assert haact.call("automation", "turn_off", {"entity_id": "automation.a"}, device="omi-phone")["ok"]


def test_ha_call_without_device_counts_as_room(srv, ha, monkeypatch):
    room._turns[PE] = {"id": "1" * 8, "device": PE, "at": time.time(), "open": False, "lines": [], "agent": True}
    b = {"domain": "notify", "service": "phone", "data": {"message": "hi"}, "agent": "voice"}
    assert post(f"{srv}/v1/ha/call", b)[1]["gated"]
    assert post(f"{srv}/v1/ha/call", {**b, "device": PE + "-t11111111"})[1]["gated"]
    assert post(f"{srv}/v1/ha/call", {**b, "agent": "main"})[1]["ok"]


def test_showing_something_on_the_screen_is_allowed(monkeypatch):
    gw = Gateway(monkeypatch, "The K2 camera is on Wallach.")
    for q in ("Show me the K2 camera.", "Clear the screen", "Put the K2 camera on Wallach"):
        assert room.run(PE, q, be=gw)["kind"] == "delegated"  # not held for an OK
    m = gw.bodies[0]["message"]
    assert "omi__wallach_show" in m and "print sensors" in m
    assert m.index("Wallach") < m.index("Needs Damon's OK in Telegram first")  # under "do right away"


@pytest.mark.parametrize("text,took,least", [("", 0.0, 0.95), ("", 1.2, 1.15), ("Lima.", 0.0, 0.0)])
def test_the_end_without_an_answer_is_never_too_fast(srv, monkeypatch, text, took, least):
    """2026-12-26 11:31:15: the phone had it already, the empty answer came after 17 ms, and the living room speaker blinked cyan until it was restarted."""
    monkeypatch.setattr(room, "run", lambda *a, **k: time.sleep(took) or {"text": text, "continue": False, "kind": "duplicate", "turn_id": None, "late": False})
    t = time.monotonic(); code, r = post(f"{srv}/v1/voice/text-turn", {"device": PE, "text": "Turn off the media request."})
    d = time.monotonic() - t; assert code == 200 and r["text"] == text and least <= d < least + 0.6, d
