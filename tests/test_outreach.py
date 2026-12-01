import time

import pytest

from omi_pipeline import followup, ledger, outreach, responder, speak, voiceguard


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_TELEMETRY_DIR", str(tmp_path))
    monkeypatch.setenv("OMI_DICTATION_HOLD_S", "0")
    monkeypatch.setenv("OMI_TTS_URL", "http://tts.invalid")
    followup.reset(); ledger.reset(); outreach.reset()
    outreach._archive = None
    sent = []
    monkeypatch.setattr(voiceguard, "telegram_send", lambda t: sent.append(t) or True)
    monkeypatch.setattr(outreach, "_start_ticker", lambda: None)
    monkeypatch.setattr(outreach, "quiet_hours", lambda now=None: False)
    monkeypatch.setattr(outreach, "_mode", lambda: "normal")
    monkeypatch.setattr(outreach, "busy", lambda d, now=None: None)
    yield sent
    followup.reset(); ledger.reset(); outreach.reset()


def ch(name, start, text, **kw):
    return {"name": name, "device": "phone", "start": start, "end": start + 4, "text": text,
            "transcribed_at": start + 5, "speaker": "unlabeled", "wake": False, "bob_playback": False,
            "music": False, **kw}


def test_normal_mode_speaks_and_answer_returns_to_asker(monkeypatch, tmp_path, _env):
    r = outreach.ask("Your Vault token expires tomorrow. Renew it now?", source="automation:vault", device="phone")
    assert r["status"] == "spoken" and r["surface"] == "voice"
    assert outreach.speak_meta(r["speak_id"])["buzz"] == "outreach"
    assert outreach.speak_meta(r["speak_id"])["duck"] is True  # normal outreach ducks too (OMI_OUTREACH_DUCK=1)
    pe = time.time() - 3
    fu = outreach.on_played(r["speak_id"], pe)
    assert fu and followup.state("phone")["open"]
    cs = [ch("omi-phone-20990202-111100", pe + 1, "Yes, go ahead and do that."), ch("omi-phone-20990202-111110", pe + 1.5, "")]
    monkeypatch.setattr(responder.recent, "load", lambda *a, **k: cs)
    monkeypatch.setattr(responder, "claim", lambda k, now=None: True)
    monkeypatch.setattr(responder, "enabled", lambda: True)
    handled = []
    monkeypatch.setattr(responder, "handle", lambda *a, **k: handled.append(a))
    responder.check(tmp_path, now=time.time() + 8)
    got = outreach.get(r["id"], wait=1)
    assert got["status"] == "answered" and "go ahead" in got["answer"].lower()
    assert not handled  # not a new voice-agent turn
    assert any("You said" in t for t in _env)


def test_silent_mode_goes_to_telegram(monkeypatch, _env):
    monkeypatch.setattr(outreach, "_mode", lambda: "silent")
    r = outreach.ask("Package arrived.", device="phone-silent")
    assert r["status"] == "telegram" and r["fallback"] == "silent-mode"
    assert not speak.spoken_since("phone-silent", 0) and _env


def test_quiet_hours_and_throttle(monkeypatch, _env):
    monkeypatch.setattr(outreach, "quiet_hours", lambda now=None: True)
    assert outreach.ask("FYI", device="phone")["fallback"] == "quiet-hours"
    assert outreach.ask("Fire alarm", urgency="urgent", device="phone")["status"] == "spoken"
    monkeypatch.setattr(outreach, "quiet_hours", lambda now=None: False)
    monkeypatch.setenv("OMI_OUTREACH_PER_HOUR", "1")
    assert outreach.ask("Second thing", device="phone")["fallback"] == "throttled"


def test_waits_for_quiet_moment_then_speaks(monkeypatch, _env):
    state = {"busy": "damon-speaking"}
    monkeypatch.setattr(outreach, "busy", lambda d, now=None: state["busy"])
    r = outreach.ask("Dinner reservation at 7, still on?", device="phone")
    assert r["status"] == "queued"
    state["busy"] = None
    outreach.tick()
    assert outreach.get(r["id"])["status"] == "spoken"


def test_no_answer_falls_back_once(_env):
    r = outreach.ask("Approve the PR merge?", device="phone")
    outreach.on_played(r["speak_id"], time.time() - 60)
    followup.close("phone", "test")
    outreach.tick()
    g = outreach.get(r["id"])
    assert g["status"] == "no-answer" and "no answer" in _env[-1]
    n = len(_env)
    outreach.tick()
    assert len(_env) == n  # never repeated


def test_ref_dedupe(_env):
    assert outreach.ask("Same item", device="phone", ref="x1")["status"] == "spoken"
    assert outreach.ask("Same item", device="phone", ref="x1")["status"] == "dropped"
