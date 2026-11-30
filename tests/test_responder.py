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
