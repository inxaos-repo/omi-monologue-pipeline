import json
import time
from datetime import datetime

import pytest

from omi_pipeline import mode, responder, speak, surfaces, voiceguard

SENT = []


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path))
    monkeypatch.setenv("OMI_TELEMETRY_DIR", str(tmp_path / "tel"))
    monkeypatch.setenv("OMI_TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setenv("OMI_ANSWER_ACK_S", "0.2")
    for k in ("OMI_SURFACES_SILENT", "OMI_SURFACES_NORMAL", "OMI_DISCORD_WEBHOOK"):
        monkeypatch.delenv(k, raising=False)
    SENT.clear()
    monkeypatch.setattr(voiceguard, "telegram_send", lambda t: SENT.append(t) or True)
    yield


def _drain(dev):
    out = []
    while (it := speak.next_item(dev, 0)):
        out.append(it)
    return out


class Fake:
    def __init__(self, delay=0, text="It's sunny. Around twenty degrees."):
        self.delay, self.text, self.calls = delay, text, 0

    def answer(self, q, ctx, dev):
        self.calls += 1
        time.sleep(self.delay)
        return self.text


NOW = datetime(2026, 11, 30, 15, 0)


@pytest.mark.parametrize("text,exp", [
    ("Bob, silent mode", ("set", "silent")),
    ("Hey Bob, go quiet", ("set", "silent")),
    ("quiet mode for an hour", ("set", "silent")),
    ("text only until 9am", ("set", "silent")),
    ("Bob, back to normal", ("set", "normal")),
    ("you can talk again", ("set", "normal")),
    ("/mode silent", ("set", "silent")),
    ("/mode normal", ("set", "normal")),
    ("/mode", ("query", None)),
    ("what mode are you in", ("query", None)),
    ("/mode loud", ("error", None)),
    ("is the loft quiet right now", None),
    ("what's the weather", None),
    ("Haunt mode Silence.", ("set", "silent")),  # real Whisper transcripts 2026-11-30
    ("Excellent mode.", ("set", "silent")),
    ("Bob, silence", ("set", "silent")),
    ("shush", ("set", "silent")),
    ("Bob silent mod", ("set", "silent")),
    ("formal mode", ("set", "normal")),
    ("Bob, normal mode please", ("set", "normal")),
    ("is it quiet in the loft", None),
    ("excellent, thanks for that", None),
    ("turn on the lights", None),
    ("tell me about the quiet mode feature in my car and how it works with the radio", None),
])
def test_parse(text, exp):
    c = mode.parse(text, NOW)
    assert (c and (c["action"], c.get("mode"))) == exp if exp else c is None


def test_parse_until():
    assert mode.parse_until("for an hour", NOW) == datetime(2026, 11, 30, 16, 0).timestamp()
    assert mode.parse_until("for 20 minutes", NOW) == datetime(2026, 11, 30, 15, 20).timestamp()
    assert mode.parse_until("until 9am", NOW) == datetime(2026, 12, 1, 9, 0).timestamp()
    assert mode.parse_until("until 9 pm", NOW) == datetime(2026, 11, 30, 21, 0).timestamp()
    assert mode.parse_until("until 21:30", NOW) == datetime(2026, 11, 30, 21, 30).timestamp()
    assert mode.parse_until("whenever", NOW) is None


def test_default_and_persist(tmp_path):
    assert mode.current() == "normal" and mode.speech_allowed()
    r = mode.set_mode("silent", source="test")
    assert r["changed"] and json.loads((tmp_path / "mode.json").read_text())["mode"] == "silent"
    assert not mode.speech_allowed() and not mode.followup_allowed()
    assert "Now in silent" in SENT[-1]
    assert mode.set_mode("silent", source="test")["changed"] is False and "Already" in SENT[-1]
    ledger = list((tmp_path / "tel").glob("ledger-*.jsonl"))[0].read_text().splitlines()
    assert len(ledger) == 1 and json.loads(ledger[0])["source"] == "mode"
    with pytest.raises(ValueError):
        mode.set_mode("loud")


def test_timed_expiry_reverts_with_note():
    mode.set_mode("silent", until=time.time() + 60, source="test")
    assert mode.state(now=time.time() + 30)["mode"] == "silent"
    assert mode.state(now=time.time() + 61)["mode"] == "normal"
    assert "back to normal" in SENT[-1]


def test_silent_suppresses_every_speak_source():
    mode.set_mode("silent", source="test")
    for src in ("voice-ack", "voice-media", "voice-confirm", "voice-answer", "api", "test", "followup"):
        it = speak.enqueue("devS", "hello there", source=src)
        assert it["suppressed"]
    assert _drain("devS") == []


def test_silent_routing():
    mode.set_mode("silent", source="test")
    SENT.clear()
    speak.enqueue("devS", "digging", source="voice-ack")
    assert SENT == []  # ack dropped
    speak.enqueue("devS", "agent reply", source="api")
    assert SENT == []  # already in Telegram via the agent's own reply
    speak.enqueue("devS", "an answer", source="voice-answer")
    assert SENT == ["an answer"]


def test_silent_answer_goes_to_text_not_voice():
    mode.set_mode("silent", source="test")
    SENT.clear()
    r = responder.handle("devT", {"question": "what's the weather"}, Fake(0.5))
    time.sleep(0.1)
    assert r["kind"] == "answer" and r["spoken"] is None
    assert _drain("devT") == []  # no ack, no answer spoken
    assert any("It's sunny" in s for s in SENT)


def test_silent_action_still_confirms_in_text():
    mode.set_mode("silent", source="test")
    r = responder.handle("devU", {"question": "delete all my tasks"}, Fake())
    assert r["kind"] == "confirmation" and _drain("devU") == []


def test_voice_command_switches_and_confirms_in_text_only():
    be = Fake()
    r = responder.handle("devV", {"question": "silent mode for an hour"}, be)
    assert r["kind"] == "mode" and be.calls == 0 and mode.current() == "silent"
    assert mode.state()["until"] and _drain("devV") == []
    r = responder.handle("devV", {"question": "back to normal"}, be)
    assert mode.current() == "normal" and _drain("devV") == []  # confirmation is text, not voice
    responder.handle("devV", {"question": "what mode are you in"}, be)
    assert "normal" in SENT[-1] and _drain("devV") == []


def test_normal_mode_unchanged():
    r = responder.handle("devW", {"question": "what's the weather"}, Fake())
    time.sleep(0.1)
    assert r["kind"] == "answer" and [i["source"] for i in _drain("devW")] == ["voice-answer"]


def test_openclaw_prompt_respects_silent(monkeypatch):
    monkeypatch.setenv("OMI_OPENCLAW_HOOK_URL", "http://gw/")
    monkeypatch.setenv("OMI_OPENCLAW_HOOK_TOKEN", "t")
    seen = {}

    class R:
        status = 200
        def read(self): return b"{}"
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def fake(req, timeout=0):
        seen["body"] = json.loads(req.data)
        return R()
    monkeypatch.setattr(responder.urllib.request, "urlopen", fake)
    mode.set_mode("silent", source="test")
    try:
        responder.OpenClawAnswer().answer("what's up", "", "devX")
    except Exception:
        pass
    assert "SILENT MODE" in json.dumps(seen.get("body", {}))


# ---------------------------------------------------------------- surfaces
class Glasses(surfaces.Surface):
    kind, max_chars = "glasses", 40

    def __init__(self):
        self.got = []

    def send(self, target, text):
        self.got.append(text)
        return True


def test_surface_long_text_short_on_glasses_full_to_telegram(monkeypatch):
    g = Glasses()
    surfaces.register(g)
    try:
        monkeypatch.setenv("OMI_SURFACES_SILENT", "glasses")
        mode.set_mode("silent", source="test")
        SENT.clear()
        long = "It is sunny today. It will be around twenty degrees and calm all afternoon."
        r = surfaces.deliver(long)
        assert g.got and len(g.got[0]) <= 40 and SENT == [long]
        assert {x["target"] for x in r} == {"glasses", "telegram"}
    finally:
        surfaces.REGISTRY.pop("glasses")


def test_unavailable_surface_falls_back_to_telegram(monkeypatch):
    monkeypatch.setenv("OMI_SURFACES_SILENT", "glasses,discord")  # neither configured
    mode.set_mode("silent", source="test")
    SENT.clear()
    surfaces.deliver("hi")
    assert SENT == ["hi"]


def test_no_glasses_toggle(monkeypatch):
    g = Glasses()
    surfaces.register(g)
    try:
        monkeypatch.setenv("OMI_SURFACES_SILENT", "glasses")
        mode.set_mode("silent", source="test")
        r = mode.handle_command("Bob, no glasses", source="voice")
        assert r["action"] == "surface" and "glasses" in mode.state()["surfaces_off"]
        SENT.clear()
        surfaces.deliver("short")
        assert g.got == [] and SENT == ["short"]
        mode.set_mode("normal", source="test")
        assert "glasses" in mode.state()["surfaces_off"]  # toggle independent of mode
        mode.handle_command("glasses back on", source="voice")
        assert mode.state()["surfaces_off"] == []
        assert mode.handle_command("/surface glasses off", source="telegram")["on"] is False
    finally:
        surfaces.REGISTRY.pop("glasses")


@pytest.mark.parametrize("t,exp", [("no glasses", ("glasses", False)), ("glasses off", ("glasses", False)),
                                   ("glasses back on", ("glasses", True)), ("turn on the glasses", ("glasses", True)),
                                   ("/surface discord on", ("discord", True)), ("no idea", None)])
def test_surface_parse(t, exp):
    c = surfaces.parse(t)
    assert (c and (c["surface"], c["on"])) == exp if exp else c is None


def test_followup_window_closed_in_silent():
    from omi_pipeline import followup
    assert followup.enabled()
    mode.set_mode("silent", source="test")
    assert not followup.enabled()
