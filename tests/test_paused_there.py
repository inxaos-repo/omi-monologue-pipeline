""""Paused." and "Stopped." from the player he just paused. Through the real way in (HTTP for a room speaker, the responder for the phone) and Home Assistant's real
states: only its network is a stand-in, and that one behaves like the installed Music Assistant with a clip on a paused player (announcements.py, 2026-12-25)."""
import json
import threading
import time

import pytest

from omi_pipeline import aloud, clips, duck, guests, haact, halisten, media, mode, responder, room, speak, turns, where
from test_room import env, post, srv  # noqa: F401

PINE, PE, OMI = "pinevoice", "voice-pe", "omi-phone"
MA, RX = "media_player.ma", "media_player.rx"
HIS = 0.675
IGNORED = {"media_pause", "media_play", "media_play_pause", "media_next_track", "media_previous_track"}


def until(f, s=5):
    end = time.time() + s
    while not f() and time.time() < end:
        time.sleep(0.01)
    return f()


class House:
    def __init__(self):
        self.v, self.music, self.saying, self.pos, self.song, self.source, self.power = HIS, "playing", False, 61, "Under the Waves", "NETWORK", "on"
        self.log, self.lost, self.said, self.at, self.ever, self.fail, self.stuck, self.render, self.secs, self.start = [], [], [], [], [], None, False, 0.0, 0.3, 0.1
        self.spotify, self.starting = "idle", None

    def ma(self):
        return "playing" if self.saying else self.music

    def states(self):
        return [{"entity_id": MA, "state": self.ma(), "attributes": {"app_id": "music_assistant", "mass_player_type": "player", "volume_level": self.v, "media_title": self.song}},
                {"entity_id": RX, "state": self.power, "attributes": {"source": self.source, **({} if self.power == "off" else {"volume_level": self.v})}},
                {"entity_id": media.PREFERRED, "state": self.spotify, "attributes": {}}]

    def push(self):
        self.ever.append(self.music)
        for s in self.states():
            halisten.on_state({"entity_id": s["entity_id"], "new_state": s, "old_state": None})

    def call(self, domain, svc, data, target):
        self.log.append(svc)
        if svc == "volume_set":
            self.v = data["volume_level"]
        elif svc in IGNORED and self.saying:
            self.lost.append(svc)
        elif svc in ("media_pause", "media_stop"):
            if not self.stuck:
                self.music = "paused" if svc == "media_pause" else "idle"
        elif svc == "media_play":
            self.music = "playing"
        elif svc == "play_announcement":
            if self.fail == "refused":
                raise RuntimeError("no")
            if self.starting:
                self.starting()
            back, was = self.v, self.music
            self.music = "idle" if was != "playing" else was
            self.saying, self.v = True, data["announce_volume"] / 100; self.push(); time.sleep(self.start + self.secs)
            self.said.append(data["message"]); self.at.append(self.v); self.v = back; self.saying = False
            self.push()
            if self.fail == "late":
                raise haact.NotKnown("timed out")
        self.push()
        return {}

    def http(self, method, path, body=None, timeout=None):
        if path == "/api/states":
            return self.states()
        if path == "/api/tts_get_url":
            return {"path": "/api/tts_proxy/x.mp3"}
        return next((s for s in self.states() if path.endswith(s["entity_id"])), None)

    def fetch(self, path, timeout):
        time.sleep(self.render)
        return 0 if self.fail == "no clip" else 9000


@pytest.fixture
def h(monkeypatch, tmp_path, env, srv):  # noqa: F811
    (tmp_path / "intake").mkdir(exist_ok=True); h = House(); h.tg, h.url, h.ann = env, srv, []
    conf = {"Loft": {"player": MA, "volume": RX, "of": 80, "listen": 30, "before": 48, "voice": 60, "above": 3, "least": 15, "max": 0.82, "after_pause": "NETWORK"}}
    for k, v in {"OMI_ROOM_VOICE": json.dumps(conf), "OMI_TELEMETRY_DIR": str(tmp_path / "t"), "OMI_ONE_BRAIN": "*", "OMI_DUCK": "1", "OMI_HASS_URL": "http://ha", "OMI_HASS_TOKEN": "t",
                 "OMI_ALOUD_LEAD_S": "0.1", "OMI_CLIP_AFTER_S": "0.02", "OMI_PAUSED_WAIT_S": "0.3"}.items():
        monkeypatch.setenv(k, v)
    for m in (duck, aloud, where, room, clips, turns):
        getattr(m, "reset", lambda: None)()
    media._last = media._paused = None
    monkeypatch.setattr(haact, "_default_call", h.call); monkeypatch.setattr(media, "_ha", h.http); monkeypatch.setattr(media, "_fetch", h.fetch)
    monkeypatch.setitem(haact._states_cache, "states", []); monkeypatch.setitem(haact._states_cache, "t", 0.0); monkeypatch.setitem(haact._states_cache, "live", True); haact.states(0)
    monkeypatch.setattr(duck, "LOOK_S", (0.1, 0.1, 0.1, 0.1))
    monkeypatch.setattr(room, "speakers", lambda: {PINE: {"name": "Loft", "satellite": "assist_satellite.p", "player": RX}, PE: {"name": "Living room", "satellite": "assist_satellite.l"}})
    monkeypatch.setattr(room, "is_private", lambda d: not guests.on()); monkeypatch.setattr(room, "_announce", lambda s, x: h.ann.append((s, x)) or True)
    monkeypatch.setattr("omi_pipeline.outreach.quiet_hours", lambda *a: False); monkeypatch.setattr(speak, "prerender", lambda i: None); monkeypatch.setattr(speak, "managed", lambda d: False)
    yield h
    guests.set_on(False, "telegram"); until(done); [t.join(5) for t in threading.enumerate() if t.name in ("aloud", "after-the-clip")]
    for m in (duck, aloud, where, room, clips, turns):
        getattr(m, "reset", lambda: None)()
    with speak._cv:
        speak._items.clear(); speak._queues.clear()


def done():
    return not duck._dips and not duck._owed and not [t for t in threading.enumerate() if t.name in ("aloud", "room-late")]


def spoken():
    return not [t for t in threading.enumerate() if t.name in ("aloud", "room-late")]


def say(h, text, dev=PINE, wake=True, ago=1.0):
    """As bob_voice does it: the wake lowers the music, then the text comes in through HTTP."""
    if wake:
        room._woke[dev] = time.time() - ago; duck.on_wake(dev, time.time(), room.player(dev)).join(2)
    code, r = post(f"{h.url}/v1/voice/text-turn", {"device": dev, "text": text}); assert code == 200
    duck.on_turn_end(dev); return r["text"]


def phone(h, text, near=PINE):
    """The phone took the question; `near` = the room speaker that woke for it as well."""
    t0 = time.time()
    if near:
        where.note(near, "wake", t=t0 - 1)
    turns.on_wake(OMI, {"wake_ms": int((t0 - 1.5) * 1000), "question": text, "detected_at": t0}) if hasattr(turns, "on_wake") else None
    responder.handle(OMI, {"question": text, "chunk": None, "detected_at": t0, "wake_ms": int((t0 - 1.5) * 1000), "context": "", "endpoint_reason": "eou"}, None)


def queued():
    with speak._cv:
        return [speak._items[i]["text"] for q in speak._queues.values() for i in q]


def quiet_since_the_pause(h):
    return "playing" not in h.ever[h.ever.index("paused" if "paused" in h.ever else "idle"):]


@pytest.mark.parametrize("cmd,line", [("Pause my music.", "Paused."), ("Stop the music.", "Stopped.")])
def test_the_paused_player_says_it(h, cmd, line):
    assert say(h, cmd) == "" and until(done) and h.said == [line] and h.ann == [] and queued() == [] and h.tg == []
    assert quiet_since_the_pause(h) and h.v == pytest.approx(HIS) and h.at == [0.71] and (h.song, h.pos) == ("Under the Waves", 61)


def test_the_pause_does_not_wait_for_it(h):
    h.render = 0.6; t = time.time(); say(h, "Pause my music."); assert h.music == "paused" and time.time() - t < 0.5 and h.said == []; assert until(done) and h.said == ["Paused."]


def test_the_phone_heard_him(h):
    phone(h, "Pause my music."); assert until(done) and h.said == ["Paused."] and queued() == [] and h.v == pytest.approx(HIS)


def test_the_phone_alone_and_nobody_knows_where_he_is(h):
    phone(h, "Pause my music.", near=None); assert until(done) and h.said == ["Paused."] and queued() == []


def test_he_is_in_another_room(h):
    assert say(h, "Pause my music.", dev=PE) == "Paused." and until(done) and h.said == []


def test_without_the_setting_as_before(h, monkeypatch):
    c = json.loads(__import__("os").environ["OMI_ROOM_VOICE"]); c["Loft"].pop("after_pause"); monkeypatch.setenv("OMI_ROOM_VOICE", json.dumps(c))
    assert say(h, "Pause my music.") == "Paused." and until(done) and h.said == []


def test_muted_stays_where_it_was(h):
    assert say(h, "Mute the music.") == "Muted." and until(done) and h.said == []


@pytest.mark.parametrize("what", ["off", "input", "no input", "unavailable", "spotify", "silent", "guests"])
@pytest.mark.parametrize("when", ["at once", "while it renders"])
def test_never_on_a_receiver_that_is_off_or_elsewhere(h, monkeypatch, what, when):
    def change():
        if what == "off": h.power = "off"
        elif what == "input": h.source = "GAME"
        elif what == "no input": h.source = None
        elif what == "unavailable": h.power = "unavailable"
        elif what == "spotify": h.spotify = "playing"; monkeypatch.setattr(duck, "loud_of", lambda s: RX)
        elif what == "silent": monkeypatch.setattr(mode, "speech_allowed", lambda *a: False)
        else: guests.set_on(True, "telegram")
        h.push()
    if when == "at once":
        real = h.call
        monkeypatch.setattr(haact, "_default_call", lambda d, s, a, t: (real(d, s, a, t), change() if s == "media_pause" else None)[0]); out = say(h, "Pause my music.")
        assert until(spoken) and h.said == [] and h.ann == [] and out == ("" if what == "silent" and out == "" else "Paused.")
    else:
        h.render = 0.4; assert say(h, "Pause my music.") == ""; change(); assert until(spoken) and h.said == [] and len(h.ann) == (0 if what in ("silent", "guests") else 1)


@pytest.mark.parametrize("fail", ["refused", "no clip"])
def test_certainly_not_heard_the_old_speaker_says_it_once(h, fail):
    h.fail = fail; assert say(h, "Pause my music.") == "" and until(done) and until(lambda: h.ann) and h.ann == [("assist_satellite.p", "Paused.")] and h.said == [] and h.v == pytest.approx(HIS)


def test_perhaps_heard_it_is_not_said_again(h):
    h.fail = "late"; say(h, "Pause my music."); assert until(done) and h.said == ["Paused."] and h.ann == []


def test_the_phone_falls_back_once(h):
    h.fail = "refused"; phone(h, "Pause my music."); assert until(done) and until(queued) and queued() == ["Paused."] and h.said == []


def test_not_paused_is_not_said(h):
    h.stuck = True; say(h, "Pause my music."); assert until(done) and h.said == ["I sent that, but it still shows as playing."] and h.ann == [] and h.music == "playing"


@pytest.mark.parametrize("again", ["Resume.", "Resume my music."])
def test_resume_before_the_clip(h, again):
    h.render = 0.5; say(h, "Pause my music."); say(h, again); assert until(done) and "Paused." not in h.said and h.ann == [] and h.music == "playing" and h.lost == [] and h.v == pytest.approx(HIS)


@pytest.mark.parametrize("again", ["Resume.", "Resume my music."])
@pytest.mark.parametrize("dev", [PINE, "phone"])
def test_resume_during_the_clip(h, again, dev):
    h.secs = 1.0; say(h, "Pause my music."); assert until(lambda: h.saying) and haact.state_of(MA)["state"] == "paused"
    if dev == PINE: out = say(h, again); assert "already" not in out
    else: phone(h, again)
    assert until(done) and h.music == "playing" and h.lost == [] and h.said.count("Paused.") == 1 and h.v == pytest.approx(HIS) and haact.state_of(MA)["state"] == "playing"


@pytest.mark.parametrize("gap", [0, 0.01, 0.03, 0.06, 0.1, 0.15, 0.2, 0.3, 0.45, 0.6, 0.9])
def test_resume_at_any_moment_ends_with_music(h, gap):
    h.render = 0.1; say(h, "Pause my music."); time.sleep(gap); say(h, "Resume."); assert until(done) and h.music == "playing" and h.lost == [] and h.said.count("Paused.") <= 1 and h.ann == [] and h.v == pytest.approx(HIS)


def test_resume_just_after_the_clip_while_home_assistant_is_late(h):
    say(h, "Pause my music."); assert until(lambda: h.said) and until(done)
    haact.apply_state_event({"entity_id": MA, "new_state": {**h.states()[0], "state": "playing"}}); out = say(h, "Resume."); assert "already" not in out and until(done) and h.music == "playing"


def test_the_resume_that_comes_with_the_clip(h):
    """The narrowest gap: "resume" from an agent's tool at the moment the clip goes out."""
    h.starting = lambda: threading.Thread(target=haact.call, args=("media_player", "media_play"), kwargs={"entities": [MA], "path": "agent", "agent": "main"}).start()
    say(h, "Pause my music."); assert until(done) and until(lambda: h.music == "playing") and h.lost == []


def test_started_in_the_app_before_the_clip(h):
    h.render = 0.4; say(h, "Pause my music."); h.music = "playing"; h.push(); assert until(done) and h.said == [] and h.ann == [] and h.music == "playing"


@pytest.mark.parametrize("dev", [PINE, PE, "phone"])
def test_any_new_question_cancels_it(h, dev):
    h.render = 0.6; say(h, "Pause my music.", ago=3); q = "What's playing?"
    phone(h, q) if dev == "phone" else say(h, q, dev=dev, ago=0); assert until(done) and "Paused." not in h.said + [x for _, x in h.ann] + queued() and not any("Paused. " in x + " " and "🔇" in x for x in h.tg)


def test_paused_twice_it_is_said_once(h):
    h.render = 0.3; say(h, "Pause my music."); say(h, "Stop the music."); assert until(done) and h.said.count("Paused.") == 0 and h.music in ("paused", "idle")


@pytest.mark.parametrize("level", [0.3, 0.5, 0.75])
def test_after_he_changed_the_volume(h, level):
    h.v = level; h.push(); say(h, "Pause my music."); assert until(done) and h.said == ["Paused."] and h.v == pytest.approx(level) and quiet_since_the_pause(h)


def test_he_turns_the_knob_while_it_is_prepared(h):
    h.render = 0.4; say(h, "Pause my music."); time.sleep(0.05); h.v = 0.5; h.push(); assert until(done) and h.said == ["Paused."] and h.v == pytest.approx(0.5)


def test_an_answer_long_after_a_pause_does_not_go_there(h):
    say(h, "Pause my music."); until(done); h.said.clear(); assert aloud.target("Loft", "It's four.") is None and aloud.target("Loft", "Muted.") is None
    clips._stopped[MA] = (clips._stopped[MA][0], time.time() - 60); assert aloud.target("Loft", "Paused.") is None


def test_a_restart_meanwhile_leaves_no_note(h, tmp_path):
    h.render = 0.4; say(h, "Pause my music."); assert not list((tmp_path / "intake").glob("aloud-*.json")); until(done)


def test_the_phone_when_he_is_out(h, monkeypatch):
    monkeypatch.setattr(where, "_away", lambda: True); phone(h, "Pause my music.", near=None); assert until(done) and h.said == [] and queued() == ["Paused."]


def test_an_agent_paused_it(h):
    assert haact.call("media_player", "media_pause", {}, entities=[MA], path="agent", agent="main")["ok"] and aloud.target("Loft", "Paused.")["since"]


def test_the_player_goes_idle_before_the_clip(h):
    """Music Assistant ends the paused stream after 30 s; "resume" works from there as well."""
    h.render = 0.3; say(h, "Pause my music."); h.music = "idle"; h.push(); assert until(done) and h.said == ["Paused."]; say(h, "Resume."); assert until(done) and h.music == "playing" and h.pos == 61


def test_resume_between_the_last_look_and_the_clip(h, monkeypatch):
    real = duck.before_clip
    monkeypatch.setattr(duck, "before_clip", lambda *a: (real(*a), haact.call("media_player", "media_play", {}, entities=[MA], path="agent", agent="main"))[0])
    say(h, "Pause my music."); assert until(done) and h.said == [] and h.ann == [] and h.music == "playing" and "play_announcement" not in h.log
