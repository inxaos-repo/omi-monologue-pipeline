import json
import time

import pytest

from omi_pipeline import responder, speak, voiceguard


@pytest.mark.parametrize("q", [
    "what's the weather tomorrow", "what did I add to the shopping list", "when is my dentist appointment",
    "can you tell me what time it is", "how many tasks are open", "is the garage door closed",
    "tell me about the next session", "who won the game last night",
])
def test_reads(q):
    assert voiceguard.classify(q) == "read"


@pytest.mark.parametrize("q", [
    "add milk to the shopping list", "delete the reminder", "buy more coffee", "send Sarah a message",
    "can you email the landlord", "please turn off the lights", "go ahead and merge the PR",
    "remind me to call mom", "could you order a pizza", "text Joe I'm late", "restart the cluster",
])
def test_actions(q):
    assert voiceguard.classify(q) == "action"


def test_shape_long():
    spoken, details = responder.shape("One. Two. Three. Four.")
    assert spoken == "One. Two." and "Four." in details
    spoken, details = responder.shape("Short answer.\n---DETAILS---\nmore")
    assert spoken == "Short answer." and details == "more"
    assert responder.shape("Just this.") == ("Just this.", None)


class Fake:
    def __init__(self, delay, text="It's sunny. Around twenty degrees."):
        self.delay, self.text, self.calls = delay, text, 0

    def answer(self, q, ctx, dev):
        self.calls += 1
        time.sleep(self.delay)
        return self.text


def _drain(dev):
    out = []
    while (it := speak.next_item(dev, 0)):
        out.append(it)
    return out


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path))
    monkeypatch.delenv("OMI_TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setenv("OMI_ANSWER_ACK_S", "0.2")
    yield


def test_action_never_reaches_backend(tmp_path):
    be = Fake(0)
    r = responder.handle("devA", {"question": "delete all my tasks", "chunk": "c"}, be)
    assert r["kind"] == "confirmation" and be.calls == 0
    assert voiceguard.confirmations()[-1]["question"] == "delete all my tasks"
    assert [i["source"] for i in _drain("devA")] == ["voice-confirm"]


def test_fast_answer_no_ack():
    r = responder.handle("devB", {"question": "what's the weather"}, Fake(0))
    assert r["kind"] == "answer" and not r.get("ack")
    assert [i["source"] for i in _drain("devB")] == ["voice-answer"]


def test_slow_answer_acks_first():
    r = responder.handle("devC", {"question": "what's the weather"}, Fake(0.5))
    assert r["ack"]
    assert [i["source"] for i in _drain("devC")] == ["voice-ack", "voice-answer"]


def test_check_dedupes(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_ANSWER_ENABLED", "1")
    arch = tmp_path / "archive"
    arch.mkdir()
    now = time.time()
    name = time.strftime("omi-devD-%Y%m%d-%H%M%S", time.localtime(now - 10))
    (arch / f"{name}.chunk.json").write_text(json.dumps(
        {"device": "devD", "start": now - 10, "end": now - 6, "transcript": "Hey Bob, what time is it?"}))
    be = Fake(0)
    assert responder.check(arch, now=now, be=be) == []  # just transcribed: quiet window open
    assert len(responder.check(arch, now=now + 5, be=be)) == 1
    assert responder.check(arch, now=now + 6, be=be) == []


def test_disabled_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("OMI_ANSWER_ENABLED", raising=False)
    assert responder.check(tmp_path) == []


class _Resp:
    def __init__(self, body=b'{"ok": true, "runId": "r1"}'):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _oc_env(monkeypatch):
    monkeypatch.setenv("OMI_OPENCLAW_HOOK_URL", "http://gw:18789/")
    monkeypatch.setenv("OMI_OPENCLAW_HOOK_TOKEN", "t")


def test_openclaw_payload(monkeypatch):
    _oc_env(monkeypatch)
    seen = {}

    def fake(req, timeout=None):
        seen["url"], seen["body"], seen["auth"] = req.full_url, json.loads(req.data), req.headers["Authorization"]
        return _Resp()
    monkeypatch.setattr(responder.urllib.request, "urlopen", fake)
    fb = Fake(0)
    assert responder.OpenClawAnswer(fallback=fb).answer("what's on today", "ctx", "omi-phone") is None
    b = seen["body"]
    assert seen["url"] == "http://gw:18789/hooks/agent" and seen["auth"] == "Bearer t"
    assert b["agentId"] == "voice" and b["sessionKey"] == "hook:voice:damon" and b["sessionMode"] == "persistent"
    assert b["deliver"] is True and b["channel"] == "telegram" and b["to"] == "321403065"
    assert "omi__speak" in b["message"] and "curl" in b["message"]  # "never curl"
    assert "agent:main:telegram:direct:321403065" in b["message"] and "sessions_history" in b["message"]
    assert "Never act" in b["message"] and fb.calls == 0


@pytest.mark.parametrize("err", ["http", "url", "notok"])
def test_openclaw_falls_back(monkeypatch, err):
    import urllib.error
    _oc_env(monkeypatch)

    def fake(req, timeout=None):
        if err == "http":
            raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, None)
        if err == "url":
            raise urllib.error.URLError("refused")
        return _Resp(b'{"ok": false, "error": "nope"}')
    monkeypatch.setattr(responder.urllib.request, "urlopen", fake)
    fb = Fake(0, "Fallback answer.")
    assert responder.OpenClawAnswer(fallback=fb).answer("q", "", "d") == "Fallback answer."
    assert fb.calls == 1


class Delegating:
    def __init__(self, speak_after=None):
        self.speak_after = speak_after

    def answer(self, q, ctx, dev):
        if self.speak_after is not None:
            def later():
                time.sleep(self.speak_after)
                speak.enqueue(dev, "Agent answer.", source="api")
            import threading
            threading.Thread(target=later, daemon=True).start()
        return None


def test_delegated_digging_when_silent():
    dev = "oc-silent"
    _drain(dev)
    rec = responder.handle(dev, {"question": "what's the weather", "chunk": "c", "detected_at": 1}, Delegating())
    assert rec["kind"] == "delegated" and rec.get("ack")
    assert [i["source"] for i in _drain(dev)] == ["voice-ack"]


def test_delegated_no_digging_when_agent_spoke():
    dev = "oc-fast"
    _drain(dev)
    rec = responder.handle(dev, {"question": "what's the weather", "chunk": "c", "detected_at": 2},
                           Delegating(speak_after=0.05))
    assert rec["kind"] == "delegated" and not rec.get("ack")
    assert [i["text"] for i in _drain(dev)] == ["Agent answer."]


def _chunk(arch, dev, now, text, ago_end, **kw):
    name = time.strftime(f"omi-{dev}-%Y%m%d-%H%M%S", time.localtime(now - ago_end - 4))
    (arch / f"{name}.chunk.json").write_text(json.dumps(
        {"device": dev, "start": now - ago_end - 4, "end": now - ago_end, "transcript": text, **kw}))


def test_early_ack_once_then_answer(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_ANSWER_ENABLED", "1")
    arch = tmp_path / "archive"; arch.mkdir()
    dev = "devE"; _drain(dev)
    now = time.time()
    _chunk(arch, dev, now, "Hey Bob, what time is it?", 0)
    be = Fake(0.5)
    assert responder.check(arch, now=now + 0.5, be=be) == [] and _drain(dev) == []
    assert responder.check(arch, now=now + 2, be=be) == []
    assert [i["source"] for i in _drain(dev)] == ["voice-ack"]
    assert responder.check(arch, now=now + 3, be=be) == [] and _drain(dev) == []  # one ack per wake
    assert len(responder.check(arch, now=now + 5, be=be)) == 1
    time.sleep(0.8)
    assert [i["source"] for i in _drain(dev)] == ["voice-answer"]  # no second digging line
    assert responder.answers()[-1]["early_ack"]


def test_no_early_ack_when_endpoint_already_done(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_ANSWER_ENABLED", "1")
    arch = tmp_path / "archive"; arch.mkdir()
    dev = "devF"; _drain(dev)
    now = time.time()
    _chunk(arch, dev, now, "Hey Bob, what's the weather?", 0)
    assert len(responder.check(arch, now=now + 5, be=Fake(0))) == 1  # answered at first look
    time.sleep(0.3)
    assert [i["source"] for i in _drain(dev)] == ["voice-answer"]
    assert responder.check(arch, now=now + 6, be=Fake(0)) == [] and _drain(dev) == []
