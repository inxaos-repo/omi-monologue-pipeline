"""The old prompts: no Telegram copy of what was spoken or done; real replies still go through."""
import pytest

from omi_pipeline import mode, responder, room
from test_room import Gateway, env, post, srv  # noqa: F401

PE = "voice-pe"


@pytest.fixture(autouse=True)
def old(monkeypatch, env):  # noqa: F811
    monkeypatch.setenv("OMI_ONE_BRAIN", "")
    monkeypatch.setenv("OMI_ROOM_WAIT_S", "0.1")


@pytest.mark.parametrize("dev", [PE, "voice-pe-test", "omi-phone"])
def test_a_recap_is_never_asked_for(dev):
    p = responder.OpenClawAnswer().prompt("Which planet is the largest?", "", dev)
    assert "nothing else: NO_REPLY" in p and "Glad to hear it" in p and "APPROVAL NEEDED" in p and "failed or wasn't done" in p
    for old in ("full answer", "one-line text reply", "Your normal reply"):
        assert old not in p


@pytest.mark.parametrize("dev", [PE, "omi-phone"])
def test_silent_mode_wants_the_answer_in_text(monkeypatch, dev):
    monkeypatch.setattr(mode, "speech_allowed", lambda: False)
    p = responder.OpenClawAnswer().prompt("Which planet is the largest?", "", dev)
    assert "Write it in full" in p and "NO_REPLY" not in p


def test_private_answers_are_looked_up_or_said_not_to_be():
    b = responder.OpenClawAnswer()
    real, test = b.prompt("What was my last email about?", "", PE), b.prompt("What was my last email about?", "", "voice-pe-test")
    for p in (real, test):
        assert "FIRST call memory_search" in p and "You have no mailbox" in p and "never for \"not found\"" in p and "I couldn't find that" in p
    assert "goes to main Bob (step 6)" in real and "sessions_send" in real
    assert "did not find it" in test and "never use sessions_send" in test and "goes to main Bob" not in test


def test_real_replies_still_reach_telegram(monkeypatch):
    for dev, deliver in ((PE, True), ("omi-phone", True), ("voice-pe-test", False)):
        gw = Gateway(monkeypatch, say=None)
        gw.answer("Which planet is the largest?", "", dev)
        assert gw.bodies[-1]["deliver"] is deliver
        if deliver:
            assert gw.bodies[-1]["channel"] == "telegram"


def test_the_last_thing_read_after_speaking_is_the_rule(srv):  # noqa: F811
    code, r = post(f"{srv}/v1/speak?device=omi-phone", {"text": "Jupiter."})
    assert code == 202 and r["chars"] == 8 and "output exactly NO_REPLY now" in r["next"] and r["next"].startswith("If you are answering a [ROOM SPEAKER")
