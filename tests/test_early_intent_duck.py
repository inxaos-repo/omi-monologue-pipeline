"""Server-side end-of-turn on a complete fast command (OMI_EARLY_INTENT_ENDPOINT) + ducking (OMI_DUCK)."""
import json
import time

import pytest

from omi_pipeline import duck, haact, recent as R, responder, turns

T0 = 1_800_000_000.0


def ch(i, text, size=2):
    s = T0 + size * i
    return {"name": f"c{i}", "device": "d", "start": s, "end": s + size, "text": text,
            "transcribed_at": s + size + 0.4, "music": False, "wake": R.has_wake(text)}


def wake(*texts, pending=False):
    w = R.find_wake([ch(i, t) for i, t in enumerate(texts)])
    return {**w, "_pending": pending}


@pytest.mark.parametrize("q", ["pause my spotify", "resume my Spotify.", "next song"])
def test_complete_command_endpoints(q):
    fi = responder.fast_intent(wake("Hey Bob, " + q))
    assert fi and fi["kind"] == "media"


def test_waits_while_later_chunk_in_asr():
    assert responder.fast_intent(wake("Hey Bob, pause my spotify", pending=True)) is None
    assert responder.fast_intent(wake("Hey Bob, pause my spotify", pending=False))


def test_pending_ignored_when_disabled(monkeypatch):
    monkeypatch.setenv("OMI_EARLY_INTENT_ENDPOINT", "0")
    assert responder.fast_intent(wake("Hey Bob, pause my spotify", pending=True))


@pytest.mark.parametrize("cont", ["and then turn on the kitchen lights", "then tell me the weather",
                                  "and also what's on my calendar"])
def test_longer_request_not_cut(cont):
    assert responder.fast_intent(wake("Hey Bob, pause my spotify", cont)) is None


def test_trailing_noise_still_endpoints():
    fi = responder.fast_intent(wake("Hey Bob, skip this track", "I keep on running through the night"))
    assert fi and fi["question"].lower().startswith("skip this track")


def test_hold_skipped_for_early_intent(monkeypatch):
    monkeypatch.setenv("OMI_DICTATION_HOLD_S", "0.5")
    assert responder._hold_s({"endpoint_reason": "fast_intent", "early_intent": True}) == 0.0
    assert responder._hold_s({"endpoint_reason": "fast_intent"}) == 0.5


def _chunk(arch, dev, start, end, text, **kw):
    name = time.strftime(f"omi-{dev}-%Y%m%d-%H%M%S", time.localtime(start))
    (arch / f"{name}.chunk.json").write_text(json.dumps(
        {"device": dev, "start": start, "end": end, "transcript": text, **kw}))


def test_no_double_dispatch_on_late_chunk_and_eou(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_ANSWER_ENABLED", "1")
    monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path))
    calls = []
    monkeypatch.setattr(responder, "handle", lambda d, w, be=None: calls.append(w.get("question")))
    arch = tmp_path / "archive"; arch.mkdir()
    now = time.time()
    _chunk(arch, "devX", now - 6, now - 4, "Hey Bob, pause my spotify.")
    s1 = responder.check(arch, now=now)
    assert len(s1) == 1 and s1[0]["endpoint_reason"] == "fast_intent" and s1[0].get("early_intent")
    _chunk(arch, "devX", now - 4, now - 2, "", eou=True)  # phone eou arrives after we dispatched
    _chunk(arch, "devX", now - 2, now - 0.5, "thanks")
    assert responder.check(arch, now=now + 1) == []
    assert responder.check(arch, now=now + 5) == []
    time.sleep(0.05)
    assert len(calls) == 1


# --- ducking -------------------------------------------------------------------------------------
class HA:
    def __init__(self, state="playing", vol=0.5):
        self.s = {"entity_id": "media_player.spotify_damon", "state": state,
                  "attributes": {"volume_level": vol}, "last_changed": "x"}
        self.calls = []

    def get(self, eid):
        return dict(self.s, attributes=dict(self.s["attributes"]))

    def call(self, domain, service, data, target):
        self.calls.append((service, data.get("volume_level")))
        if service == "volume_set":
            self.s["attributes"]["volume_level"] = data["volume_level"]
        return {"context": {"id": f"ctx{len(self.calls)}"}}


@pytest.fixture
def ha(monkeypatch, tmp_path):
    monkeypatch.setenv("OMI_DUCK", "1")
    monkeypatch.setenv("OMI_TELEMETRY_DIR", str(tmp_path))
    monkeypatch.setenv("OMI_HASS_URL", "http://ha")
    monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    h = HA()
    duck.reset(); haact.reset()
    duck._getter, duck._caller = h.get, h.call
    yield h
    duck.reset()


def test_duck_and_restore(ha):
    duck.on_wake("d", 111).join(2)
    assert ha.calls == [("volume_set", 0.1)] and duck.ducked("d")["orig"] == 0.5
    assert duck.on_wake("d", 111) is None  # one duck per wake
    assert duck.restore("d") and ha.calls[-1] == ("volume_set", 0.5)
    assert duck.ducked("d") is None and not duck.restore("d")


def test_not_playing_no_duck(ha):
    ha.s["state"] = "paused"
    duck.on_wake("d", 1).join(2)
    assert ha.calls == [] and duck.ducked("d") is None


def test_disabled(ha, monkeypatch):
    monkeypatch.setenv("OMI_DUCK", "0")
    assert duck.on_wake("d", 1) is None and ha.calls == []


def test_pause_restores_volume_only(ha):
    duck.on_wake("d", 2).join(2)
    ha.s["state"] = "paused"  # the turn paused it
    assert duck.restore("d")
    assert [c[0] for c in ha.calls] == ["volume_set", "volume_set"]  # never media_play


def test_volume_changed_not_overwritten(ha):
    duck.on_wake("d", 3).join(2)
    ha.s["attributes"]["volume_level"] = 0.7  # command / someone set the volume
    assert not duck.restore("d") and len(ha.calls) == 1


def test_release_for_volume_restores_first(ha):
    duck.on_wake("d", 4).join(2)
    duck.release_for_volume("d")
    assert ha.s["attributes"]["volume_level"] == 0.5 and duck.ducked("d") is None


def test_timeout_restores(ha, monkeypatch):
    monkeypatch.setenv("OMI_DUCK_MAX_S", "0.1")
    duck.on_wake("d", 5).join(2)
    time.sleep(0.4)
    assert ha.s["attributes"]["volume_level"] == 0.5


def test_turn_close_restores(ha):
    duck.on_wake("dev9", 6).join(2)
    turns.start("dev9", {"detected_at": time.time(), "chunk": "c"}, time.time())
    turns.end("dev9", "test")
    for _ in range(40):
        if ha.s["attributes"]["volume_level"] == 0.5:
            break
        time.sleep(0.05)
    assert ha.s["attributes"]["volume_level"] == 0.5
