"""2026-12-24 20:08, from the speaker in the loft: "Move my music to the loft." Music Assistant played one queue on a group of three. It went through
Spotify instead, and the speaker was silent for 15 s. The states are the recorded ones; nothing is sent."""
import threading
import time

import pytest

from omi_pipeline import duck, haact, ledger, media, musicmove, responder, room, voiceguard
from test_music_move import FEED, LIST, House, go
from test_move_watch import until
from test_room import env  # noqa: F401

SP, RX, LOFT, DOWN = musicmove.SPOTIFY, musicmove.LOFT_RX, "media_player.loft_ma", "media_player.downstairs_ma"
M = ["media_player.max_ma", "media_player.living_ma", "media_player.hall_ma"]
Q = "929b4f98-be85-462e-ae1a-137a8c26a4fc"
SAT = "assist_satellite.loft"
TV = "media_player.media_room_tv_ma"
REAL_TG = responder._tg
ONKYO = "Onkyo TX-NR686 ED2853"


def ma(state, q, name, vol, kind="player", members=(), **a):
    return {"state": state, "attributes": {"app_id": "music_assistant", "mass_player_type": kind, "active_queue": q, "group_members": list(members), "friendly_name": name, "volume_level": vol, **a}}


def cast(name):
    return {"state": "playing", "attributes": {"app_id": "705D30C6", "friendly_name": name, "volume_level": 0.7, "media_content_id": f"http://ma/single/x/{Q}/y/{Q}.mp3", "media_title": "I Found You"}}


class Trace(House):
    """The recorded house. A transferred queue plays on the target and stops on the group, which its members follow."""
    def __init__(self):
        super().__init__()
        song = {"media_content_id": "library://track/2584", "media_title": "I Found You", "media_position": 27}
        self.s = {
            RX: {"state": "on", "attributes": {"source": "NETWORK", "volume_level": 0.375}}, LOFT: ma("idle", "up0009", "Loft Receiver (Music Assistant)", 0.37),
            DOWN: ma("playing", Q, "The Downstairs", 0.72, "group", M, **song), **{e: ma("playing", Q, e, 0.7, **song) for e in M},
            "media_player.max_cast": cast("Max"), "media_player.group_cast": cast("The Downstairs"), "media_player.tv": {"state": "off", "attributes": {}},
            # known to Music Assistant, but playing by itself: no queue (recorded at 20:08:28)
            TV: {"state": "playing", "attributes": {"app_id": "spotify", "source": "Spotify", "mass_player_type": "player", "active_queue": None, "group_members": [], "friendly_name": "Media Room TV",
                                                    "media_title": "I Found You", "media_content_id": "spotify:track:3XqKG7rNKxQWmtRiQsOcsI"}},
            SP: {"state": "playing", "attributes": {"source": FEED, "source_list": [*LIST], "volume_level": 1.0, "media_title": "I Found You", "media_content_id": "spotify:track:3XqKG7rNKxQWmtRiQsOcsI"}},
            SAT: {"state": "processing", "attributes": {}}}
        self.moves = True

    def group(self, state):
        for e in (DOWN, *M):
            self.s[e]["state"] = state

    def call(self, domain, svc, data, target):
        e = target["entity_id"][0]
        if domain == "assist_satellite":
            self.calls.append((e, svc, data)); return {"ok": True}
        r = super().call(domain, svc, data, target)
        if svc == "transfer_queue" and self.moves:
            src = data["source_player"]
            if src == DOWN:
                self.group("idle")
            else:
                self.s[src]["state"] = "idle"
            self.s[e]["attributes"].update(active_queue="up0009", media_title="I Found You", media_position=27)
        if e == DOWN and svc in ("media_pause", "media_play"):
            self.group("paused" if svc == "media_pause" else "playing")
        return r


@pytest.fixture
def house(monkeypatch, env, tmp_path):  # noqa: F811
    h = Trace()
    for k, v in (("OMI_VOLUME_OF", '{"%s": "%s"}' % (LOFT, RX)), ("OMI_INTAKE_DIR", str(tmp_path)), ("OMI_HASS_URL", "http://ha"), ("OMI_HASS_TOKEN", "t"), ("OMI_MEDIA_CONTROL", "1"), ("OMI_PRIVATE_DEVICES", "pinevoice,voice-pe,omi-phone"),
                 ("OMI_ONE_BRAIN", "pinevoice"), ("OMI_ROOM_SPEAKERS", '{"pinevoice": {"satellite": "%s", "name": "Loft", "player": "%s"}}' % (SAT, LOFT))):
        monkeypatch.setenv(k, v)
    for k, v in (("write", lambda r: r), ("configured", lambda: True), ("states", h.all), ("state_of", h.get), ("_default_call", h.call)):
        monkeypatch.setattr(haact, k, v)
    monkeypatch.setattr(musicmove, "_slow_call", h.call); monkeypatch.setattr(musicmove, "_default_get_state", h.get); monkeypatch.setattr(musicmove, "enabled", lambda: True)
    monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: True); monkeypatch.setattr("omi_pipeline.outreach.quiet_hours", lambda now=None: False)
    monkeypatch.setattr(ledger, "admit", lambda *a, **k: {"act": True, "reason": "new", "event_id": "e", "ref": None})
    h.tg = []; monkeypatch.setattr(voiceguard, "telegram_send", lambda t, *a, **k: h.tg.append(t) or True); monkeypatch.setattr(responder, "_tg", lambda *a, **k: True)
    duck.reset(); media.remember(None); musicmove._busy.clear(); musicmove._moving.clear(); room.reset()
    h.t = [0.0]

    def sleep(s):
        h.t[0] += s
    h.run = lambda text="Move my music to the loft.", dev="pinevoice", **k: musicmove.execute(go(text), device=dev, get_state=h.get, sleep=sleep, **k)
    h.moved = lambda: [c for c in h.calls if c[1] in ("transfer_queue", "select_source", "media_play", "play_media", "media_pause")]
    yield h
    assert until(lambda: not [t for t in threading.enumerate() if t.name.startswith(("room-pine", "fast-action"))])


# --- one queue on a group is one source
def test_the_queue_of_a_group_is_moved_with_music_assistant(house):
    r = house.run()
    assert r["ok"] and r["service"] == "music_assistant.transfer_queue" and r["spoken"] == "Music moved to the loft."
    assert house.moved() == [(LOFT, "transfer_queue", {"source_player": DOWN, "auto_play": True})]  # the group, which owns the queue; Spotify not touched
    assert house.s[RX]["attributes"]["volume_level"] == 0.375 and house.did("volume_set") == []


def test_the_receiver_stays_when_music_assistant_brings_its_own_volume(house):
    house.loud = {RX: 0.76}
    assert house.run()["ok"] and house.s[RX]["attributes"]["volume_level"] == 0.375


@pytest.mark.parametrize("sp", [("playing", FEED), ("paused", FEED), ("idle", None), ("paused", "Pixel")])
def test_whatever_spotify_says_a_playing_queue_is_moved(house, sp):
    house.s[SP]["state"], house.s[SP]["attributes"]["source"] = sp
    assert house.run()["ok"] and [c[1] for c in house.moved()] == ["transfer_queue"]


def test_really_on_a_spotify_device_it_goes_through_spotify(house):
    house.group("idle"); house.s[SP]["attributes"]["source"] = "Pixel"
    r = house.run()
    assert r["ok"] and r["service"] == "media_player.select_source" and [c[1] for c in house.moved()] == ["media_pause", "select_source", "media_play"]


def test_a_paused_queue_is_moved_too(house):
    house.group("paused"); house.s[SP]["state"] = "paused"
    assert house.run()["ok"] and house.moved()[0][1] == "transfer_queue"


@pytest.mark.parametrize("how", ["call fails", "target silent", "target gone"])
def test_a_failed_hand_over_is_said_and_spotify_is_not_tried(house, how):
    if how == "call fails":
        house.fail = {"transfer_queue"}; house.moves = False
    elif how == "target silent":
        house.dead = {LOFT}
    else:
        house.s[LOFT]["state"] = "unavailable"
    r = house.run()
    assert not r["ok"] and {c[1] for c in house.moved()} <= {"transfer_queue"} and "moved to" not in r["spoken"]
    assert r["spoken"] == {"call fails": "Music Assistant couldn't move it to the loft. It's still playing where it was.", "target silent": "Music Assistant couldn't move it to the loft. The music has stopped.",
                           "target gone": "Music Assistant can't reach the loft right now, so I left the music where it is."}[how]


def two(house):
    house.s["media_player.patio_ma"] = ma("playing", "q2", "Patio", 0.5, media_title="Other")


def test_two_queues_are_not_guessed(house):
    two(house)
    r = house.run()
    assert not r["ok"] and "2 places: The Downstairs and Patio" in r["spoken"] and "moved nothing" in r["spoken"] and house.calls == []


# --- the quick commands choose the same way
@pytest.mark.parametrize("dev", ["pinevoice", "voice-pe", "omi-phone"])
def test_quick_commands_go_to_the_group(house, dev):
    run = lambda c, **k: media.execute({"cmd": c, **k}, device=dev, room_player=LOFT if dev == "pinevoice" else None)  # noqa: E731
    assert run("next")["entity"] == run("previous")["entity"] == run("volume_down")["entity"] == run("pause")["entity"] == DOWN
    house.s[SP]["state"] = "paused"; house.s[TV]["state"] = "idle"  # with the TV on, "play" is for the TV
    assert run("play")["entity"] == DOWN
    run("pause"); house.group("off"); house.s[SP]["state"] = "idle"  # Music Assistant stopped the group after a while
    assert run("play")["entity"] == DOWN and SP not in {c[0] for c in house.calls}


@pytest.mark.parametrize("c", [{"cmd": "next"}, {"cmd": "pause"}, {"cmd": "volume_up"}, {"cmd": "volume_set", "level": 40}])
def test_quick_commands_do_not_guess_between_two_queues(house, c):
    two(house)
    r = media.execute(c, device="omi-phone")
    assert not r["ok"] and "2 places" in r["spoken"] and house.calls == []
    house.s[SP]["attributes"]["source"] = None  # also when nothing comes from Spotify
    assert not media.execute(c, device="omi-phone")["ok"] and house.calls == []


def test_in_a_room_that_plays_itself_that_one_is_meant(house):
    two(house); house.s[LOFT]["state"] = "playing"
    assert media.execute({"cmd": "next"}, device="pinevoice", room_player=LOFT)["entity"] == LOFT


def test_a_group_with_the_receiver_is_not_turned_up(house):
    house.s[DOWN]["attributes"]["group_members"].append(LOFT); house.s[LOFT] = ma("playing", Q, "Loft", 0.37)
    for c in ({"cmd": "volume_up"}, {"cmd": "volume_set", "level": 100}):
        r = media.execute(c, device="omi-phone")
        assert not r["ok"] and "Name the one" in r["spoken"] and house.calls == []
    assert media.execute({"cmd": "volume_set", "level": 40}, device="omi-phone")["ok"]


def test_a_group_is_not_dipped(house, monkeypatch):
    monkeypatch.setitem(haact._states_cache, "states", house.all()); monkeypatch.setitem(haact._states_cache, "t", time.time()); monkeypatch.setattr(duck, "_getter", house.get, raising=False)
    assert duck._playing() is None


# --- state checks instead of fixed waits
def test_spotify_is_not_waited_for_longer_than_needed(house):
    house.group("idle"); house.s[SP]["attributes"]["source"] = "Pixel"; at = {}

    def call(domain, svc, data, target):
        at[svc] = house.t[0]; return house.call(domain, svc, data, target)
    assert house.run(caller=call)["ok"] and at["media_play"] < 1  # 5 s before


def test_a_spotify_that_never_switches_is_given_up_after_the_limit(house):
    house.group("idle"); house.s[SP]["attributes"]["source"] = "Pixel"; back = lambda: house.s[SP]["attributes"].update(source="Pixel")  # noqa: E731

    def call(domain, svc, data, target):
        r = house.call(domain, svc, data, target); back(); return r
    r = house.run(caller=call)
    assert not r["ok"] and "didn't switch" in r["spoken"] and house.did("media_play") == [] and 2.5 <= house.t[0] <= 3.5


# --- the speaker answers at once
@pytest.fixture
def slow(house, monkeypatch):
    """The move itself, taking as long as `go_on` says."""
    house.go_on, real = threading.Event(), musicmove.execute
    monkeypatch.setattr(musicmove, "execute", lambda c, **k: house.go_on.wait(8) and real(c, **{**k, "sleep": lambda s: None}))
    house.say = lambda q="Move my music to the loft.": room.run("pinevoice", q)
    house.spoken = lambda: [c[2]["message"] for c in house.calls if c[1] == "announce"]

    def finish(sat="idle"):
        house.s[SAT]["state"] = sat; house.go_on.set()
        assert until(lambda: not [t for t in threading.enumerate() if t.name.startswith("room-pine")], 4)
    house.finish = finish
    yield house
    house.go_on.set()


def test_the_answer_comes_within_a_second_and_a_good_move_is_silent(slow):
    t = time.monotonic(); r = slow.say()
    assert time.monotonic() - t < 1 and r["text"] == "Moving the music to the loft." and r["kind"] == "music_move" and not r["late"] and not r["continue"]
    assert slow.moved() == []  # it has not moved yet, and nobody said so
    slow.finish()
    assert slow.moved()[0][1] == "transfer_queue" and slow.spoken() == [] and slow.tg == []


def test_a_failure_is_said_on_that_speaker_afterwards(slow, monkeypatch):
    slow.fail = {"transfer_queue"}; slow.moves = False
    slow.say(); slow.finish()
    assert slow.spoken() == ["Music Assistant couldn't move it to the loft. It's still playing where it was."] and slow.tg == []
    assert slow.did("volume_set") == [] and slow.s[RX]["attributes"]["volume_level"] == 0.375


def test_it_waits_until_the_speaker_is_quiet(slow):
    slow.fail = {"transfer_queue"}; slow.moves = False
    slow.say(); slow.s[SAT]["state"] = "responding"; slow.go_on.set(); time.sleep(0.5)
    assert slow.spoken() == []
    slow.finish()
    assert len(slow.spoken()) == 1


def test_a_failure_that_cannot_be_said_goes_to_telegram(slow, monkeypatch):
    monkeypatch.setenv("OMI_AFTER_WAIT_S", "0.3"); slow.fail = {"transfer_queue"}; slow.moves = False
    slow.say(); slow.finish("listening")
    assert slow.spoken() == [] and len(slow.tg) == 1 and "couldn't move it" in slow.tg[0]


def test_a_different_result_is_said(slow, monkeypatch):
    monkeypatch.setattr(musicmove, "execute", lambda c, **k: slow.go_on.wait(5) and {"ok": True, "note": "Playing in the loft. Only this song, though.", "spoken": "x", "source": "s"})
    slow.say(); slow.finish()
    assert slow.spoken() == ["Playing in the loft. Only this song, though."]


@pytest.mark.parametrize("r", [{"ok": True, "already": True, "spoken": "Already playing in the loft."}, {"ok": False, "stopped": True, "known": True, "spoken": "You said pause, so I didn't start it in the loft."}])
def test_what_he_knows_is_not_said_again(slow, monkeypatch, r):
    monkeypatch.setattr(musicmove, "execute", lambda c, **k: slow.go_on.wait(5) and dict(r))
    slow.say(); slow.finish()
    assert slow.spoken() == [] and slow.tg == []


def test_a_new_question_during_the_move_gets_its_own_answer(slow, monkeypatch):
    slow.fail = {"transfer_queue"}; slow.moves = False
    slow.say()
    monkeypatch.setattr(responder, "handle", lambda d, w, be=None: (time.sleep(0.4), responder._say(d, "Half past eight.", "voice-fast"), {"kind": "fast"})[2])
    got = []; t = threading.Thread(target=lambda: got.append(room.run("pinevoice", "What time is it?"))); t.start(); time.sleep(0.1)
    slow.s[SAT]["state"] = "processing"; slow.go_on.set(); t.join(3)
    assert got[0]["text"] == "Half past eight."
    slow.finish(); assert len(slow.spoken()) == 1


def test_a_quick_failure_is_the_answer_itself(house):
    two(house)
    assert "2 places" in room.run("pinevoice", "Move my music to the loft.")["text"] and house.calls == [] and house.tg == []


def test_louder_during_a_move_is_not_undone(house):
    at = []

    def sleep(s):
        if house.did("transfer_queue") and not at:
            at.append(1); media.execute({"cmd": "volume_set", "level": 45}, device="pinevoice", volume_player=RX)
    r = musicmove.execute(go("Move my music to the loft."), device="pinevoice", get_state=house.get, sleep=sleep)
    assert r["ok"] and house.s[RX]["attributes"]["volume_level"] == 0.45


def test_the_watch_still_runs_after_the_quick_answer(slow, monkeypatch):
    monkeypatch.setenv("OMI_MOVE_WATCH_S", "2"); monkeypatch.setenv("OMI_MOVE_WATCH_EVERY_S", "0.01")
    slow.say(); slow.finish(); slow.s[RX]["attributes"]["volume_level"] = 0.9
    assert until(lambda: slow.s[RX]["attributes"]["volume_level"] == 0.375)
    musicmove.end_watch()


# --- review of bf08835
@pytest.mark.parametrize("q,first", [("volume_set", 0.9), ("volume_down", None)])
def test_spotifys_level_does_not_lift_the_receivers_limit(house, q, first):
    """Spotify on the phone at 100 %, receiver at 37.5: "turn it down" made Spotify's 90 % the receiver's limit, and it went to 71."""
    house.group("idle"); house.s[TV]["state"] = "idle"; house.s[SP]["attributes"].update(source="Pixel", volume_level=1.0); house.loud = {RX: 0.9}; at = []

    def sleep(s):
        if house.did("select_source") and not at:
            at.append(1); musicmove.new_level(SP, first or 0.9)
    real = house.call

    def call(domain, svc, data, target):
        r = real(domain, svc, data, target)
        if svc == "select_source":
            sleep(0)
        return r
    r = musicmove.execute(go("Move my music to the loft."), device="pinevoice", get_state=house.get, sleep=sleep, caller=call)
    assert r["ok"] and at and house.s[RX]["attributes"]["volume_level"] == 0.375


@pytest.mark.parametrize("entity,level,was,limit", [(SP, 0.9, 0.375, 0.375), (SP, 0.2, 0.375, 0.22), (RX, 0.45, 0.375, 0.45), (RX, 1.0, 0.375, 0.475), (LOFT, 1.0, 0.375, 0.475), (RX, 0.2, 0.375, 0.2), (SP, 0.9, None, None), ("media_player.tv", 0.1, 0.375, 0.375), (RX, "x", 0.375, 0.375)])
def test_what_a_spoken_level_does_to_the_limit(house, entity, level, was, limit):
    lv = musicmove._Levels([RX], 0.7125, house.get, lambda *a: None); lv.before[RX] = was; musicmove._moving.append(lv)
    musicmove.new_level(entity, level)
    assert lv.before[RX] == (pytest.approx(limit) if limit is not None else None)


@pytest.mark.parametrize("app,src", [("spotify", "Spotify"), ("youtube", "YouTube"), (None, None)])
def test_a_tv_that_plays_by_itself_is_no_queue(house, app, src):
    house.s[TV]["attributes"].update(app_id=app, source=src)
    assert [p["entity_id"] for p in media.ma_queues(house.all(), "playing")] == [DOWN] and media.several(house.all()) is None
    assert media.execute({"cmd": "next"}, device="omi-phone")["entity"] == DOWN
    house.calls.clear(); assert house.run()["ok"] and house.moved() == [(LOFT, "transfer_queue", {"source_player": DOWN, "auto_play": True})]


def test_a_tv_alone_is_not_handed_over(house):
    house.group("idle"); house.s[SP]["state"] = "idle"; house.s[SP]["attributes"]["source"] = None
    house.run()
    assert [c[2]["source_player"] for c in house.calls if c[1] == "transfer_queue"] == [DOWN]  # the queue he left there, never the TV


def test_a_failure_is_reported_once(slow, monkeypatch):
    monkeypatch.setattr(responder, "_tg", REAL_TG); slow.fail = {"transfer_queue"}; slow.moves = False
    slow.say(); slow.finish()
    assert len(slow.spoken()) == 1 and slow.tg == []


def test_a_failure_that_cannot_be_said_is_one_telegram_message(slow, monkeypatch):
    monkeypatch.setattr(responder, "_tg", REAL_TG); monkeypatch.setenv("OMI_AFTER_WAIT_S", "0.3"); slow.fail = {"transfer_queue"}; slow.moves = False
    slow.say(); slow.finish("listening")
    assert slow.spoken() == [] and len(slow.tg) == 1 and "HTTP" not in slow.tg[0]


def test_a_failure_on_the_phone_still_has_its_record(house, monkeypatch):
    monkeypatch.setattr(responder, "_tg", REAL_TG); monkeypatch.setattr(responder, "_say", lambda *a: None); house.fail = {"transfer_queue"}; house.moves = False
    responder.handle("omi-phone", {"question": "Move my music to the loft.", "chunk": None, "detected_at": time.time(), "context": "", "endpoint_reason": "eou"}, None)
    assert len(house.tg) == 1


PATIO = "media_player.patio_ma"


@pytest.mark.parametrize("way", ["queue", "carried", "spotify"])
@pytest.mark.parametrize("what", ["pause", "stop", "agent pause", "move"])
def test_what_he_did_during_the_move_is_not_a_failure(house, monkeypatch, what, way):
    """Through the room, with the real Telegram line: he paused it, stopped it or sent it elsewhere just after it was handed over."""
    monkeypatch.setattr(responder, "_tg", REAL_TG); monkeypatch.setenv("OMI_ACTION_SPEAK_WAIT_S", "0.02")
    house.s[PATIO] = ma("idle", "q9", "Patio", 0.5); house.s[TV]["state"] = "idle"; began, done = {"queue": "transfer_queue", "carried": "play_media", "spotify": "media_play"}[way], []
    if way != "queue":
        house.group("idle"); house.s[SP]["attributes"]["source"] = "Pixel"; monkeypatch.setattr(musicmove, "playlist_uri", lambda n: None)
    if way == "carried":
        house.s[SP]["attributes"]["source_list"] = ["Pixel"]
    second, real = [], musicmove.execute

    def sleep(s):
        time.sleep(0.005)
        if not house.did(began) or done:
            return
        done.append(1)
        if what == "move":
            second.append(real(go("Move my music to the patio."), device="omi-phone", get_state=house.get, sleep=lambda s: None))
        elif what == "agent pause":
            haact.call("media_player", "media_pause", {}, entities=[SP if way == "spotify" else LOFT], device="omi-phone")
        else:
            media.execute({"cmd": what}, device="omi-phone")
        for e in (SP, LOFT):
            house.s[e]["state"] = "paused"
    got = []

    def execute(c, **k):
        got.append(real(c, **{**k, "sleep": sleep})); return got[-1]
    monkeypatch.setattr(responder.musicmove, "execute", execute)
    house.s[SAT]["state"] = "idle"
    room.run("pinevoice", "Move my music to the loft.")
    assert until(lambda: got and not [t for t in threading.enumerate() if t.name.startswith("room-pine")], 5)
    assert done and got[0]["known"] and not got[0]["ok"] and [c for c in house.calls if c[1] == "announce"] == []
    assert house.tg == [] and (what != "move" or second)


def test_a_skip_during_the_move_does_not_hide_a_failure(house):
    house.dead = {LOFT}
    r = musicmove.execute(go("Move my music to the loft."), device="pinevoice", get_state=house.get, sleep=lambda s: musicmove.heard("media_next_track"))
    assert not r["ok"] and not r.get("known") and "couldn't move it" in r["spoken"]


@pytest.fixture
def ha_http(monkeypatch, env):  # noqa: F811
    """A Home Assistant that answers an announcement when it has been said."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from omi_pipeline import hawire
    box = type("B", (), {"asked": [], "takes": 0.0, "code": 200, "tg": env})()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def do_POST(self):
            box.asked.append(self.rfile.read(int(self.headers["content-length"]))); time.sleep(box.takes)
            try:
                self.send_response(box.code); self.send_header("content-length", "2"); self.end_headers(); self.wfile.write(b"[]")
            except OSError:
                pass
    s = ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
    monkeypatch.setenv("OMI_HASS_URL", f"http://127.0.0.1:{s.server_address[1]}"); monkeypatch.setenv("OMI_HASS_TOKEN", "t"); monkeypatch.setenv("OMI_PRIVATE_DEVICES", "voice-pe"); monkeypatch.setenv("OMI_ROOM_SATELLITE", "assist_satellite.x")
    monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: True); monkeypatch.setattr("omi_pipeline.outreach.quiet_hours", lambda now=None: False); room.reset()

    def down(*a):
        raise hawire.WSError("no socket")
    monkeypatch.setattr(haact, "_ws_call", down)
    yield box
    s.shutdown()


def test_a_long_announcement_is_said_once_and_not_sent_too(ha_http):
    ha_http.takes = 8.5  # longer than the 5 s and 8 s of an ordinary call
    how = room.late("voice-pe", "A long message.", *([30] if room.late.__defaults__ else []))
    assert how == "speaker"
    assert len(ha_http.asked) == 1 and ha_http.tg == []


def test_no_answer_at_all_is_unknown_and_not_both(ha_http, monkeypatch):
    monkeypatch.setenv("OMI_MOVE_CALL_S", "0.4"); ha_http.takes = 1.0
    assert room.late("voice-pe", "Done.") == "unknown" and len(ha_http.asked) == 1 and ha_http.tg == []


def test_a_refusal_goes_to_telegram_once(ha_http):
    ha_http.code = 500
    assert room.late("voice-pe", "Done.") == "telegram" and len(ha_http.asked) == 1 and len(ha_http.tg) == 1


@pytest.mark.parametrize("code,sent", [(200, 0), (500, 1)])
def test_a_caller_is_not_kept_waiting(ha_http, code, sent):
    ha_http.takes, ha_http.code = 0.6, code
    t = time.monotonic()
    assert room.late("voice-pe", "Done.", wait=0.1) == "speaking" and time.monotonic() - t < 0.5
    assert until(lambda: not [t for t in threading.enumerate() if t.name == "room-late"]) and len(ha_http.asked) == 1 and len(ha_http.tg) == sent


def test_the_old_move_does_not_end_the_dip_of_a_new_question(slow, monkeypatch):
    monkeypatch.setattr(musicmove, "execute", lambda c, **k: slow.go_on.wait(5) and {"ok": True, "spoken": "x", "source": "s"}); ended = []
    monkeypatch.setattr(duck, "on_turn_end", lambda d: ended.append(d))
    slow.say(); ended.clear()  # its own end is over; now he says the wake word again and the music is down
    slow.finish()
    assert ended == []


def test_a_turn_that_was_not_acknowledged_still_ends_its_dip(house, monkeypatch):
    ended = []; monkeypatch.setattr(duck, "on_turn_end", lambda d: ended.append(d))
    room.run("pinevoice", "Pause my music."); ended.clear()
    room.on_satellite({"entity_id": SAT, "new_state": {"state": "responding"}}); assert ended == []  # the answer is being said
    room.on_satellite({"entity_id": SAT, "new_state": {"state": "idle"}}); assert ended == ["pinevoice"]
