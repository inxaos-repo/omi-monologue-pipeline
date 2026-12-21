"""Tier C #5: websocket-fed state mirror (no /api/states on the voice hot path while live)."""
from omi_pipeline import haact, media


def _setup(monkeypatch):
    haact.reset()
    calls = []

    def fake(method, path, body=None):
        calls.append(path)
        if path == "/api/states":
            return [{"entity_id": "media_player.a", "state": "paused"}, {"entity_id": "light.x", "state": "off"}]
        return {"entity_id": path.rsplit("/", 1)[-1], "state": "rest"}
    monkeypatch.setattr(media, "_ha", fake)
    return calls


def test_live_mirror_serves_from_events(monkeypatch):
    calls = _setup(monkeypatch)
    haact.set_live(True)
    haact.states(max_age=0)
    assert calls == ["/api/states"]
    haact.apply_state_event({"entity_id": "media_player.a", "new_state": {"entity_id": "media_player.a", "state": "playing"}})
    haact.apply_state_event({"entity_id": "light.new", "new_state": {"entity_id": "light.new", "state": "on"}})
    st = haact.states(max_age=0)
    assert calls == ["/api/states"]  # no refetch while live
    assert {s["entity_id"]: s["state"] for s in st} == {"media_player.a": "playing", "light.x": "off", "light.new": "on"}
    assert haact.state_of("media_player.a")["state"] == "playing" and calls == ["/api/states"]
    haact.apply_state_event({"entity_id": "light.x", "new_state": None})
    assert [s["entity_id"] for s in haact.states(max_age=0)] == ["media_player.a", "light.new"]
    assert haact.state_of("light.new")["state"] == "on"


def test_not_live_falls_back_to_rest(monkeypatch):
    calls = _setup(monkeypatch)
    haact.states(max_age=0)
    haact.states(max_age=0)
    assert calls == ["/api/states", "/api/states"]
    assert haact.state_of("light.x")["state"] == "rest"
    haact.set_live(True)
    haact.set_live(False)
    haact.states(max_age=0)
    assert calls[-1] == "/api/states"


def test_going_live_forces_resync(monkeypatch):
    calls = _setup(monkeypatch)
    haact.states()
    haact.set_live(True)
    haact.states()
    assert calls == ["/api/states", "/api/states"]


def test_vocab_refresh_is_background(monkeypatch):
    import threading
    from omi_pipeline import providers
    gate = threading.Event()
    monkeypatch.setenv("OMI_VOCAB_ASYNC", "1")
    monkeypatch.setenv("OMI_WHISPER_VOCAB_AUTO", "1")
    monkeypatch.setattr(providers, "_refresh_vocab", lambda: (gate.wait(5), providers._VOCAB.update(v="Loft")))
    providers._VOCAB.update(t=0.0, v="")
    assert providers.whisper_prompt() == ""  # returned without waiting for HA
    gate.set()
    for _ in range(50):
        if providers._VOCAB["v"]:
            break
        threading.Event().wait(0.02)
    assert "Loft" in providers.whisper_prompt()
