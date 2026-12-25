import pytest

from omi_pipeline import media, responder

POS = {
    "skip": "next", "Skip.": "next", "Hey Bob, skip this.": "next", "skip it": "next", "next": "next",
    "next track": "next", "skip this song please": "next", "can you skip this song": "next",
    "next song": "next", "pause": "pause", "pause the music": "pause", "Pause it.": "pause",
    "play": "play", "resume": "play", "resume the music": "play", "stop": "stop", "stop the music": "stop",
    "previous": "previous", "go back": "previous", "go back a song": "previous", "previous track": "previous",
    "turn it up": "volume_up", "turn it down": "volume_down", "turn the music down": "volume_down",
    "louder": "volume_up", "volume up": "volume_up", "mute": "mute", "unmute": "unmute",
    "mute it": "mute",
}


@pytest.mark.parametrize("text,cmd", POS.items())
def test_positive(text, cmd):
    assert media.classify(text) == {"cmd": cmd}


@pytest.mark.parametrize("text,lvl", [("volume 40", 40), ("Volume to 40 percent.", 40),
                                      ("set the volume to 75", 75), ("volume forty", 40),
                                      ("volume twenty five", 25)])
def test_volume_set(text, lvl):
    assert media.classify(text) == {"cmd": "volume_set", "level": lvl, **({"percent": True} if "percent" in text else {})}


@pytest.mark.parametrize("text", [
    "what's the weather", "skip the small talk and tell me what's on my calendar",
    "should I skip the gym today", "what song is this", "how do I pause my subscription",
    "next week what do I have", "play me something about the history of rome and explain it",
    "stop worrying about the deploy and tell me the status", "what's next on my list",
    "go back to what we were talking about earlier", "turn it up to eleven on the deploy work",
    "volume of the dune books", "is it paused", "", "pause for a second I need to think about this one",
])
def test_negative(text):
    assert media.classify(text) is None


P = {"entity_id": "media_player.spotify_damon", "state": "playing", "attributes": {"volume_level": 0.35}}


@pytest.mark.parametrize("cmd,svc,data", [
    ({"cmd": "next"}, "media_next_track", {}), ({"cmd": "previous"}, "media_previous_track", {}),
    ({"cmd": "pause"}, "media_pause", {}), ({"cmd": "play"}, "media_play", {}),
    ({"cmd": "stop"}, "media_stop", {}), ({"cmd": "mute"}, "volume_mute", {"is_volume_muted": True}),
    ({"cmd": "unmute"}, "volume_mute", {"is_volume_muted": False}),
    ({"cmd": "volume_set", "level": 40}, "volume_set", {"volume_level": 0.4}),
    ({"cmd": "volume_up"}, "volume_set", {"volume_level": 0.4}),
    ({"cmd": "volume_down"}, "volume_set", {"volume_level": 0.25}),
])
def test_plan(cmd, svc, data):
    s, d, spoken = media.plan(cmd, P)
    assert s == svc and d == {"entity_id": P["entity_id"], **data} and spoken


def test_resolve():
    st = [{"entity_id": "media_player.tv", "state": "playing", "last_changed": "2026-11-30T10:00"},
          {"entity_id": "media_player.kitchen", "state": "playing", "last_changed": "2026-11-30T11:00"},
          {"entity_id": "light.x", "state": "on"}]
    assert media.resolve(st, "next")["entity_id"] == "media_player.kitchen"
    assert media.resolve(st + [P], "next")["entity_id"] == P["entity_id"]
    paused = [{"entity_id": "media_player.a", "state": "paused"}]
    assert media.resolve(paused, "play")["entity_id"] == "media_player.a"
    assert media.resolve(paused, "pause") is None
    assert media.resolve([{"entity_id": "media_player.a", "state": "idle"}], "play") is None


def test_execute_and_handle(monkeypatch, tmp_path):
    calls = []

    def fake_ha(method, path, body=None):
        calls.append((method, path, body))
        return [P] if method == "GET" else []
    monkeypatch.setenv("OMI_HASS_URL", "http://ha")
    monkeypatch.setenv("OMI_HASS_TOKEN", "x")
    monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path))
    monkeypatch.setattr(media, "_ha", fake_ha)
    monkeypatch.setenv("OMI_HA_LOG", str(tmp_path / "ha.jsonl"))
    from omi_pipeline import haact, hawire

    def no_ws(*a):
        raise hawire.WSError("test: no ws")
    monkeypatch.setattr(haact, "_ws_call", no_ws)
    said = []
    monkeypatch.setattr(responder, "_say", lambda d, t, s: said.append((t, s)))
    monkeypatch.setattr(responder.voiceguard, "telegram_send", lambda t: True)

    class Boom:
        def answer(self, *a):
            raise AssertionError("backend must not be called")
    rec = responder.handle("dev", {"question": "skip this song", "chunk": 1, "detected_at": 1.0}, be=Boom())
    assert rec["kind"] == "media" and rec["service"] == "media_player.media_next_track"
    assert rec["entity"] == P["entity_id"] and rec["ok"]
    assert calls[-1] == ("POST", "/api/services/media_player/media_next_track", {"entity_id": P["entity_id"]})
    assert said == [("Skipped.", "voice-media")]
    assert responder.answers()[-1]["kind"] == "media"


def test_disabled_falls_through(monkeypatch):
    monkeypatch.setenv("OMI_MEDIA_CONTROL", "0")
    assert not media.enabled()


def test_execute_no_config(monkeypatch):
    monkeypatch.delenv("OMI_HASS_URL", raising=False)
    assert media.execute({"cmd": "next"})["ok"] is False


def test_track_and_now_playing(monkeypatch):
    from omi_pipeline import media
    assert media.track({"attributes": {"media_title": "T", "media_artist": "A"}}) == "T - A"
    assert media.track({}) is None
    monkeypatch.delenv("OMI_HASS_URL", raising=False)
    assert media.now_playing("media_player.x") == (None, None)
    monkeypatch.setenv("OMI_HASS_URL", "http://h"); monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    monkeypatch.setattr(media, "_ha", lambda m, p, b=None: {"state": "playing", "attributes": {"media_title": "X"}})
    assert media.now_playing("media_player.x") == ("playing", "X")


@pytest.mark.parametrize("t,cmd", [("Resume my Spotify?", "play"), ("resume my spotify", "play"),
                                   ("play spotify", "play"), ("pause the music", "pause"),
                                   ("skip this song", "next"), ("next track please", "next"),
                                   ("unpause", "play"), ("Play.", "play"),
                                   ("Hey Bob, pause the music on the speaker.", "pause")])
def test_grammar_possessive_app_device(t, cmd):
    from omi_pipeline import media
    assert media.classify(t) == {"cmd": cmd}


@pytest.mark.parametrize("t", ["play the album Abbey Road", "what song is this", "is it playing?", "skip back"])
def test_grammar_still_tight(t):
    from omi_pipeline import media
    assert media.classify(t) is None
