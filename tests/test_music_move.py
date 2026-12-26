"""2026-12-24, 15:25 to 15:32: three music requests that failed. A fake house with the states of that afternoon; nothing is sent."""
import time
from datetime import datetime, timezone

import pytest

from omi_pipeline import duck, haact, ledger, media, musicmove, recent, responder, room
from test_room import env  # noqa: F401

SP, RX, LOFT, DOWN = musicmove.SPOTIFY, musicmove.LOFT_RX, "media_player.loft_ma", "media_player.downstairs_ma"
K1, K2 = "media_player.hall", "media_player.living"
TRACK, FEED = "spotify:track:0wZjB0HHNKNpK8e33jrs6S", "Music Assistant Playback"
LIST = ["Media Room", "Onkyo TX-NR686 ED2853", "Pixel"]
go = musicmove.classify


class House:
    def __init__(self):
        def e(state, **a):
            return {"state": state, "attributes": a}
        self.s = {SP: e("paused", source="Pixel", source_list=list(LIST), media_content_id=TRACK, media_title="Forever", media_playlist="Daily Mix 2", media_position=100, media_duration=258, volume_level=1.0),
                  RX: e("on", volume_level=0.7), LOFT: e("idle", app_id="music_assistant", mass_player_type="player", friendly_name="Loft Receiver", volume_level=0.7),
                  DOWN: e("off", mass_player_type="group", friendly_name="The Downstairs", group_members=[K1, K2]),
                  K1: e("idle", app_id="music_assistant", mass_player_type="player", friendly_name="Hall", volume_level=0.63), K2: e("idle", app_id="music_assistant", mass_player_type="player", friendly_name="Living", volume_level=0.6)}
        self.calls, self.fail, self.dead, self.loud, self.keeps = [], {}, set(), {}, False

    def get(self, e):
        return {"entity_id": e, "state": self.s[e]["state"], "attributes": dict(self.s[e]["attributes"])} if e in self.s else None

    def all(self, **k):
        return [self.get(e) for e in self.s]

    def call(self, domain, svc, data, target):
        e = target["entity_id"][0]
        self.calls.append((e, svc, data))
        if (svc, data.get("media_type")) in self.fail or svc in self.fail:
            raise OSError("HTTP Error 500: Internal Server Error")
        a = self.s[e]["attributes"]
        if svc == "volume_set":
            a["volume_level"] = data["volume_level"]
        elif svc == "select_source":
            a["source"] = data["source"]
        elif svc in ("media_pause", "media_stop"):
            self.s[e]["state"] = "paused" if svc == "media_pause" else "idle"
        elif svc in ("media_play", "play_media", "transfer_queue") and e not in self.dead:
            self.s[e]["state"] = "playing"
            for x, v in self.loud.items():
                self.s[x]["attributes"]["volume_level"] = v
            if svc == "play_media":
                a.update(app_id="music_assistant", media_title="Forever")
                if not self.keeps:
                    self.s[SP]["state"] = "playing"; self.s[SP]["attributes"]["source"] = FEED
        return {}

    def did(self, *svc):
        return [(e, s) for e, s, _ in self.calls if not svc or s in svc]


@pytest.fixture
def house(monkeypatch, env, tmp_path):  # noqa: F811
    h = House()
    monkeypatch.setenv("OMI_VOLUME_OF", '{"%s": "%s"}' % (LOFT, RX)); monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path)); monkeypatch.setenv("OMI_HASS_URL", "http://ha"); monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    for k, v in (("write", lambda r: r), ("configured", lambda: True), ("states", h.all), ("state_of", h.get), ("_default_call", h.call)):
        monkeypatch.setattr(haact, k, v)
    monkeypatch.setattr(musicmove, "_slow_call", h.call); monkeypatch.setattr(musicmove, "playlist_uri", lambda n: "library://playlist/83" if n == "Daily Mix 2" else None)
    duck.reset(); media.remember(None); musicmove._busy.clear()
    h.run = lambda text, **k: musicmove.execute(go(text), device="omi-phone", get_state=h.get, sleep=lambda s: None, **k)
    return h


# --- 1. a target Spotify can't see
def test_resume_on_a_group_spotify_cannot_see_goes_through_music_assistant(house):
    r = house.run("resume my music on the downstairs.")
    assert r["ok"] and r["spoken"] == "Playing downstairs, through Music Assistant." and "note" not in r
    assert house.calls[0] == (DOWN, "play_media", {"media_id": "library://playlist/83", "media_type": "playlist", "enqueue": "replace", "start_item": TRACK.split(":")[-1]})
    assert house.calls[1] == (DOWN, "media_seek", {"seek_position": 100.0}) and len(house.calls) == 2


@pytest.mark.parametrize("name", ["The Downstairs", "The Downstairs | Music Assistant"])
def test_the_group_under_either_name_goes_through_spotify(house, name):
    """Its name lost the suffix when the Spotify Connect plugin changed at 13:47."""
    house.s[SP]["attributes"]["source_list"].append(name)
    r = house.run("move my music to the downstairs")
    assert r["ok"] and r["source"] == name and house.did() == [(SP, "select_source"), (SP, "media_play")]


@pytest.mark.parametrize("case", ["no playlist", "not in the library", "song not in it", "library unreadable"])
def test_only_the_song_is_said_so(house, monkeypatch, case):
    if case == "no playlist":
        house.s[SP]["attributes"]["media_playlist"] = None
    elif case == "not in the library":
        house.s[SP]["attributes"]["media_playlist"] = "Someone's list"
    elif case == "song not in it":
        house.fail = {("play_media", "playlist")}
    else:
        monkeypatch.setattr(musicmove, "playlist_uri", lambda n: 1 / 0)
    r = house.run("move the music to downstairs")
    assert r["ok"] and r["carried"] == "track" and r["note"] == r["spoken"] and "Only this song" in r["note"]
    assert [c for c in house.calls if c[1] == "play_media"][-1][2]["media_id"] == TRACK


def test_a_start_that_fails_is_not_called_moved_and_the_old_place_plays_on(house):
    house.s[SP]["state"] = "playing"; house.dead = {DOWN}
    r = house.run("move the music to downstairs")
    assert not r["ok"] and "few minutes" in r["spoken"] and r["spoken"].endswith("It's still playing where it was.") and "moved" not in r["spoken"].lower()
    assert house.s[SP]["state"] == "playing" and house.did("media_pause") == [] and house.calls[-1][:2] == (DOWN, "media_stop")


def test_playing_for_a_moment_does_not_count(house):
    seen = []

    def get(e):
        s = house.get(e)
        if e == DOWN and s["state"] == "playing":
            seen.append(1)
            if len(seen) % 2 == 0:
                return {**s, "state": "idle"}
        return s
    r = musicmove.execute(go("move the music to downstairs"), device="omi-phone", get_state=get, sleep=lambda s: None)
    assert not r["ok"]


def test_the_old_place_is_stopped_if_it_plays_on(house):
    house.s[SP]["state"] = "playing"; house.keeps = True
    house.s[SP]["attributes"]["media_position_updated_at"] = datetime.fromtimestamp(time.time() - 20, timezone.utc).isoformat()
    r = house.run("move the music to downstairs")
    assert r["ok"] and house.did("media_pause") == [(SP, "media_pause")]
    assert 119 <= [c[2]["seek_position"] for c in house.calls if c[1] == "media_seek"][0] <= 122


def test_a_seek_that_fails_is_said(house):
    house.fail = {"media_seek"}
    assert house.run("move the music to downstairs")["note"].endswith("from the beginning of the song.")
    house.fail = {}; house.s[DOWN]["state"] = "idle"; house.s[SP] = {**house.s[SP], "state": "paused"}; house.s[SP]["attributes"].update(source="Pixel", media_position=4); house.calls.clear()
    assert "note" not in house.run("move the music to downstairs") and house.did("media_seek") == []


def test_nothing_to_carry_and_no_such_player(house):
    house.s[SP] = {"state": "idle", "attributes": {"source_list": LIST}}
    r = house.run("resume my music on the downstairs")
    assert not r["ok"] and "Name a song or a playlist" in r["spoken"]
    house.s[SP]["state"] = "paused"; house.s[DOWN]["state"] = "unavailable"
    r = house.run("resume my music on the downstairs")
    assert not r["ok"] and r["spoken"] == "I can't reach downstairs from Spotify, and Music Assistant doesn't have it right now." and house.calls == []


def test_music_assistants_own_queue_is_handed_over(house):
    house.s[LOFT]["state"] = "playing"; house.s[SP]["state"] = "playing"; house.s[SP]["attributes"]["source"] = FEED
    r = house.run("move the music to downstairs")
    assert r["ok"] and house.calls == [(DOWN, "transfer_queue", {"source_player": LOFT, "auto_play": True})]
    house.calls.clear(); house.s[DOWN]["state"] = "off"
    assert house.run("move the music to the loft")["already"] and house.calls == []


def test_the_same_request_twice_starts_once(house):
    inner = []

    def call(*a):
        if a[1] == "play_media":
            inner.append(house.run("resume my music on the downstairs"))
        return house.call(*a)
    r = house.run("resume my music on the downstairs", caller=call)
    assert r["ok"] and inner[0]["already"] and len(house.did("play_media")) == 1


def test_spotify_that_switches_but_does_not_play_is_not_moved(house):
    house.dead = {SP}
    r = house.run("move the music to the loft")
    assert not r["ok"] and r["spoken"] == "Spotify wouldn't start in the loft. Say play, or start it in the app."


# --- loudness
@pytest.mark.parametrize("was,after,end", [(0.7, 0.95, 0.7), (0.3, 0.8, 0.3), (0.79, 0.79, 0.79), (0.79, 1.0, 0.79), (0.5, 0.2, 0.5), (0.5, 0.45, 0.5), (0.4, 0.4, 0.4)])
def test_a_move_to_the_loft_keeps_the_level_it_has_there(house, was, after, end):
    house.s[RX]["attributes"]["volume_level"] = was; house.loud = {RX: after}
    assert house.run("move the music to the loft")["ok"]
    assert house.s[RX]["attributes"]["volume_level"] == end


def test_an_unknown_level_is_never_raised(house):
    house.s[RX]["attributes"]["volume_level"] = None
    for after, end in ((0.3, 0.3), (0.9, 0.7125)):
        house.s[RX]["attributes"]["volume_level"] = None; house.s[SP]["state"] = "paused"; house.loud = {RX: after}
        assert house.run("move the music to the loft")["ok"] and house.s[RX]["attributes"]["volume_level"] == end


def test_a_group_is_not_louder_than_before(house):
    house.loud = {K1: 1.0, K2: 0.3}
    assert house.run("move the music to downstairs")["ok"]
    assert (house.s[K1]["attributes"]["volume_level"], house.s[K2]["attributes"]["volume_level"]) == (0.63, 0.3)


def test_the_loud_moment_of_1532_does_not_happen(house):
    """Receiver at 50, Spotify brought it to 76, and it stayed there until the check 4 s later."""
    # 0.76 comes with the play call, again 1.5 s later, and once more in the last wait
    house.s[RX]["attributes"]["volume_level"] = 0.5; house.loud = {RX: 0.76}
    clock, seen = [0.0], []

    def sleep(s):
        lvl = house.s[RX]["attributes"]["volume_level"]
        if house.did("media_play"):
            seen.append((lvl, s))
            clock[0] += s
            if clock[0] in (1.5, 3.0):
                house.s[RX]["attributes"]["volume_level"] = 0.76
    r = musicmove.execute(go("move the music to the loft"), device="omi-phone", get_state=house.get, sleep=sleep)
    assert r["ok"] and house.s[RX]["attributes"]["volume_level"] == 0.5
    assert all(s <= 0.5 for _, s in seen) and all(lvl == 0.5 for lvl, _ in seen)  # looked at least twice a second, and put right each time
    i = [c[1] for c in house.calls].index("media_play")
    assert house.calls[i + 1] == (RX, "volume_set", {"volume_level": 0.5})  # the very next call


def test_the_looks_only_lower_and_the_one_step_up_comes_once(house):
    house.s[RX]["attributes"]["volume_level"] = 0.6; house.loud = {RX: 0.2}
    assert house.run("move the music to the loft")["ok"]
    assert [d["volume_level"] for _, s, d in house.calls if s == "volume_set"] == [0.6]


# --- a start that fails: nothing is started again, and the answer says what plays now
def after(house, svc, then):
    """The house, with something else happening right after our call of this service."""
    def call(domain, s, data, target):
        r = house.call(domain, s, data, target)
        if s == svc:
            then()
        return r
    return call


def spotify(house, state, source):
    house.s[SP]["state"] = state; house.s[SP]["attributes"]["source"] = source


def test_the_loft_does_not_get_loud_when_the_old_place_is_gone(house):
    """Review of 8f4a3ad: the Loft start failed, the old place could not be selected, and a second play took the receiver from 40 to 90 %."""
    spotify(house, "playing", "Pixel"); house.s[RX]["attributes"]["volume_level"] = 0.4
    house.dead = {SP}

    def gone():  # from now on another play would work, loudly, in the Loft
        house.dead = set(); house.loud = {RX: 0.9}; house.fail = {"select_source"}
    r = house.run("move the music to the loft", caller=after(house, "media_play", gone))
    assert not r["ok"] and r["spoken"] == "Spotify wouldn't start in the loft. The music has stopped."
    assert house.did("media_play", "select_source") == [(SP, "select_source"), (SP, "media_play")]  # the move itself, nothing after it
    assert house.s[RX]["attributes"]["volume_level"] == 0.4 and house.s[SP]["state"] == "paused"


@pytest.mark.parametrize("state,source", [("paused", "Pixel"), ("paused", None), ("idle", None), ("playing", FEED)])
def test_a_pause_during_the_move_stays_a_pause(house, state, source):
    """By voice or in the app; it looks like a failure, so nothing is started."""
    spotify(house, "playing", "Pixel"); house.dead = {DOWN}
    r = house.run("move the music to downstairs", caller=after(house, "play_media", lambda: spotify(house, state, source)))
    assert not r["ok"] and r["spoken"].endswith("shortly. The music has stopped.")
    assert house.did("media_play", "select_source") == [] and house.s[SP]["state"] == state


def test_another_place_picked_in_the_app_keeps_the_music(house):
    spotify(house, "playing", "Pixel"); house.dead = {DOWN}
    r = house.run("move the music to downstairs", caller=after(house, "play_media", lambda: spotify(house, "playing", "Kitchen")))
    assert not r["ok"] and r["spoken"].endswith("Spotify is playing somewhere else now.")
    assert house.did("media_play", "select_source", "media_pause") == [] and house.s[SP]["attributes"]["source"] == "Kitchen"
    house.calls.clear(); spotify(house, "playing", "Pixel"); house.dead = {SP}  # the same on the way through Spotify
    r = house.run("move the music to the loft", caller=after(house, "media_play", lambda: spotify(house, "playing", "Kitchen")))
    assert not r["ok"] and r["spoken"].endswith("Spotify is playing somewhere else now.")
    assert house.did("media_play") == [(SP, "media_play")] and house.s[SP]["attributes"]["source"] == "Kitchen" and house.s[SP]["state"] == "playing"


@pytest.mark.parametrize("fail,says", [("select_source", "Couldn't reach Spotify. The music has stopped."), (None, "Spotify didn't switch to the loft. The music has stopped.")])
def test_a_switch_that_fails_starts_nothing(house, fail, says):
    spotify(house, "playing", "Pixel"); house.fail = {fail}
    r = house.run("move the music to the loft", caller=after(house, "select_source", lambda: spotify(house, "paused", "Pixel")))
    assert r["spoken"] == says and house.did("media_play") == []


def test_nothing_is_claimed_that_cannot_be_seen(house):
    spotify(house, "playing", "Pixel"); house.dead = {DOWN}
    r = house.run("move the music to downstairs", caller=after(house, "play_media", lambda: spotify(house, "unavailable", None)))
    assert r["spoken"].endswith("try again shortly.")
    spotify(house, "paused", "Pixel")  # nothing was playing before: nothing has stopped
    assert "stopped" not in house.run("move the music to downstairs")["spoken"]


@pytest.mark.parametrize("state,says", [("idle", " The music has stopped."), ("paused", " The music has stopped."), ("playing", " It's still playing where it was.")])
def test_a_queue_that_does_not_arrive(house, state, says):
    house.s[LOFT]["state"] = "playing"; spotify(house, "playing", FEED); house.dead = {DOWN}; house.loud = {RX: 0.9}
    house.s[RX]["attributes"]["volume_level"] = 0.4

    def then():
        house.s[LOFT]["state"] = state
        house.s[RX]["attributes"]["volume_level"] = 0.4
    r = house.run("move the music to downstairs", caller=after(house, "transfer_queue", then))
    assert not r["ok"] and r["spoken"].endswith(says) and house.did("media_play") == [] and house.s[RX]["attributes"]["volume_level"] == 0.4


# --- a house speaker before it has the shared agent
@pytest.mark.parametrize("queue", [False, True])
def test_a_refused_way_gives_the_real_reason(house, monkeypatch, queue):
    monkeypatch.setenv("OMI_ROOM_SPEAKERS", '{"pinevoice": {"satellite": "assist_satellite.p", "name": "Loft"}}'); monkeypatch.setenv("OMI_ONE_BRAIN", "")
    if queue:
        house.s[LOFT]["state"] = "playing"; house.s[SP]["state"] = "idle"
    r = musicmove.execute(go("move the music to downstairs"), device="pinevoice", get_state=house.get, sleep=lambda s: None)
    assert not r["ok"] and r["gated"] and "needs your OK" in r["spoken"] and "Spotify" not in r["spoken"] and house.calls == []


# --- 2. the cut-off repeat, and Spotify without a device
def ch(n, start, end, text, **k):
    return {"name": n, "device": "omi-phone", "start": start, "end": end, "text": text, "speaker": "unlabeled", "bob_playback": False, "music": None, "wake_stitch": None, "received_at": end + 0.1,
            "transcribed_at": end + 1, "eou": False, "turn": True, "wake_stitch_pending": False, "wake_ms": 737411, "preroll": False, "wake": recent.has_wake(text), **k}


def test_the_repeat_is_read_whole():
    cs = [ch("535", 735.0, 736.78, "Hey Bob.", preroll=True), ch("537", 737.0, 739.1, "Resume my music on the...", wake_stitch={"from": "535", "text": "Hey Bob. Resume my music on the..."}),
          ch("539", 739.0, 740.06, "", eou=True, wake_stitch={"from": "537", "text": "Resume my music on the downstairs."})]
    assert recent.find_wake(cs[:2])["question"] == "Resume my music on the..."
    w = recent.find_wake(cs)
    assert w["question"] == "Resume my music on the downstairs." and responder.fast_intent(w)["kind"] == "music_move"


def test_a_cut_off_sentence_is_no_command(house, monkeypatch):
    said = []
    monkeypatch.setattr(responder, "_say", lambda d, t, s: said.append(t)); monkeypatch.setattr(responder, "_tg", lambda *a, **k: False)
    responder.handle("omi-phone", {"question": "Resume my music on the...", "chunk": None, "detected_at": time.time(), "context": "", "endpoint_reason": "silence"}, None)
    assert house.calls == [] and said == ["Sorry, I missed the end of that."]
    for q in ("Turn the volume down...", "Play on...", "Play on the", "Turn up the", "Lower the..."):
        assert responder._media(q) is None or q == "Turn the volume down...", q
    for q in ("Turn it up.", "Turn down the volume.", "Turn up the volume", "Lower the volume.", "Raise the volume.", "Play on.", "Turn the volume down.", "Skip.", "Go back.", "Set the volume to 40 percent.", "Pause my music."):
        assert responder._media(q), q


def test_spotify_without_a_device_says_what_to_do(house):
    house.fail = {"media_play"}
    r = media.execute({"cmd": "play"}, device="omi-phone")
    assert not r["ok"] and r["spoken"] == "Spotify has no device to play on. Name a room, or open Spotify on your phone."


# --- 3. "Pause my music." ... "and move it to the loft receiver."
W = 1_798_154_980.0


def pieces(second="and move it to the loft receiver.", stitched="Pause my music and move it to the loft receiver.", first="Pause my music."):
    return [ch("940", W, W + 2.5, "Hey Bob.", preroll=True), ch("943", W + 3, W + 5, first, wake_stitch={"from": "940", "text": "Hey Bob. " + first}),
            ch("945", W + 5, W + 7.1, second, wake_stitch={"from": "943", "text": stitched} if stitched else None),
            ch("947-2", W + 7, W + 17, "", turn=False, wake_ms=None), ch("947", W + 7, W + 7.12, "", eou=True)]


@pytest.fixture
def hear(house, monkeypatch, tmp_path):
    ran, now = [], []
    monkeypatch.setattr(responder, "enabled", lambda: True); monkeypatch.setattr(responder, "handle", lambda d, w, be=None: ran.append(w["question"]))
    monkeypatch.setattr(recent, "pending", lambda *a: False); monkeypatch.setattr(ledger, "voice_gate", lambda *a, **k: (True, None)); monkeypatch.setattr(responder.followup, "find", lambda *a: None)
    monkeypatch.setattr(responder.threading, "Thread", lambda target, args, **k: type("T", (), {"start": lambda self: target(*args)})())
    for d in (responder._done, responder._inflight, responder._first, responder._acked):
        d.clear()

    def at(chunks, t):
        cs = sorted((dict(c) for c in chunks), key=lambda c: (c["start"], c["preroll"] is not True)); recent.phone_wake(cs)
        monkeypatch.setattr(recent, "load", lambda *a, **k: cs)
        responder.check(tmp_path, now=t)
        return list(ran)
    return at


@pytest.mark.parametrize("stitched", ["Pause my music and move it to the loft receiver.", None])
def test_the_second_half_runs_too(hear, stitched):
    cs = pieces(stitched=stitched)
    assert hear(cs[:2], W + 6.2) == ["Pause my music."]          # at once, as before
    assert hear([cs[0], cs[1], cs[4]], W + 9) == ["Pause my music."]
    assert hear(cs, W + 12.2) == ["Pause my music.", "move it to the loft receiver."]  # its words came 6 s later
    assert hear(cs, W + 13) == hear(cs, W + 14) and len(hear(cs, W + 15)) == 2          # once
    assert go("move it to the loft receiver.")["name"] == "the loft"


def test_together_in_one_piece_it_is_one_move():
    assert go("Pause my music and move it to the loft receiver.")["name"] == "the loft" and go("pause the music and then put it on the downstairs")["name"] == "downstairs"
    assert go("pause my music and tell me the weather") is None


def test_lyrics_after_skip_are_not_a_second_command(hear):
    for i, line in enumerate(("and let me go into the night", "I keep on running", "and I want you to stay")):
        cs = pieces(line, None, "Skip this song.")
        for c in cs:
            if c["wake_ms"]:
                c["wake_ms"] += i + 1
        assert hear(cs[:2], W + 6.2 + i)[-1] == "Skip this song." and len(hear(cs, W + 12.2 + i)) == i + 1


@pytest.mark.parametrize("first", ["Pause my music.", "Turn off the kitchen light."])
@pytest.mark.parametrize("second,runs", [("and I will always love you", None), ("and open the garage door.", None), ("and unlock the front door", None), ("and tell me what time it is.", None), ("and be quiet", None),
                                         ("and move it to the loft receiver.", "move it to the loft receiver."), ("and turn off the hall light.", "turn off the hall light.")])
def test_only_a_quick_command_for_music_or_lights_may_follow(hear, monkeypatch, first, second, runs):
    monkeypatch.setenv("OMI_HA_FAST", "1")
    cs = pieces(second, None, first)
    assert hear(cs[:2], W + 6.2) == [first]
    assert hear(cs, W + 12.2) == [first] + ([runs] if runs else [])


def test_a_late_second_half_does_not_run(hear):
    cs = pieces()
    hear(cs[:2], W + 6.2)
    assert hear(cs, W + 25) == ["Pause my music."]


# --- "resume" and "play music" on a speaker with its own receiver
@pytest.fixture
def loft_speaker(house, monkeypatch):
    monkeypatch.setenv("OMI_ROOM_SPEAKERS", '{"pinevoice": {"satellite": "assist_satellite.p", "name": "Loft", "music": "loft", "player": "%s"}}' % LOFT); monkeypatch.setenv("OMI_PRIVATE_DEVICES", "pinevoice")
    monkeypatch.setattr(musicmove.time, "sleep", lambda s: None); monkeypatch.setattr(musicmove, "_default_get_state", house.get)
    monkeypatch.setattr(ledger, "admit", lambda *a, **k: {"act": True, "reason": "new", "event_id": "e", "ref": None})
    ex = musicmove.execute
    monkeypatch.setattr(musicmove, "execute", lambda c, **k: ex(c, **{**k, "sleep": lambda s: None}))
    return lambda q: room.run("pinevoice", q)["text"]


@pytest.mark.parametrize("q", ["Resume.", "Play music.", "Resume my music."])
def test_the_loft_goes_on_with_what_was_paused_there(house, loft_speaker, q):
    """Music Assistant stopped the paused player; before, this fetched Spotify and set the receiver to 71 %."""
    house.s[LOFT]["state"] = "playing"; house.s[SP]["state"] = "idle"; house.s[RX]["attributes"]["volume_level"] = 0.4
    assert loft_speaker("Pause.") == "Paused."
    house.s[LOFT]["state"] = "idle"; house.calls.clear()
    assert loft_speaker(q) == "Playing." and house.calls == [(LOFT, "media_play", {})] and house.s[RX]["attributes"]["volume_level"] == 0.4


def test_play_music_fetches_spotify_but_resume_goes_on_where_it_was(house, loft_speaker):
    house.s[RX]["attributes"]["volume_level"] = 0.4; house.loud = {RX: 0.9}
    assert loft_speaker("Resume my music.") == "Playing." and house.calls == [(SP, "media_play", {})]
    house.s[SP]["state"] = "paused"; house.s[RX]["attributes"]["volume_level"] = 0.4; house.calls.clear()
    assert "loft" in loft_speaker("Play some music.").lower() and house.did("select_source") and house.s[RX]["attributes"]["volume_level"] == 0.4


@pytest.fixture
def tool(monkeypatch, tmp_path):
    import importlib.machinery
    import importlib.util
    from pathlib import Path
    ld = importlib.machinery.SourceFileLoader("omi_speak_mcp_t", str(Path(__file__).parent.parent / "mcp" / "omi-speak-mcp"))
    m = importlib.util.module_from_spec(importlib.util.spec_from_loader(ld.name, ld)); ld.exec_module(m)
    (tmp_path / "token").write_text("t"); monkeypatch.setattr(m, "TOKEN_FILE", str(tmp_path / "token"))
    return m


def test_a_move_that_takes_long_is_still_running_not_failed(tool, monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    asked, go_on = [], threading.Event()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def do_POST(self):
            asked.append(self.rfile.read(int(self.headers["content-length"])))
            go_on.wait(5)
    s = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
    assert tool.MOVE_WAIT_S == 50  # under the gateway's 60 s, and under 130 s
    monkeypatch.setattr(tool, "BASE", f"http://127.0.0.1:{s.server_address[1]}"); monkeypatch.setattr(tool, "MOVE_WAIT_S", 0.3)
    text, error = tool.ha_tool("music_move", {"target": "downstairs"})
    go_on.set(); s.shutdown()
    assert text.startswith("STILL RUNNING") and "don't start it again" in text and not error and len(asked) == 1


def test_other_ends_of_a_move_are_told_as_they_are(tool, monkeypatch):
    import urllib.error
    monkeypatch.setattr(tool, "BASE", "http://127.0.0.1:9")
    with pytest.raises(urllib.error.URLError):  # never reached: a failure, not a running move
        tool.ha_tool("music_move", {"target": "downstairs"})
    seen = []
    monkeypatch.setattr(tool, "_ingest", lambda *a, timeout=15: seen.append(timeout) or {"ok": False, "error": "x"})
    assert tool.ha_tool("music_move", {"target": "downstairs"})[1] is True and seen == [50]


def test_a_second_move_while_one_runs_claims_nothing(house, monkeypatch):
    """"resume." starts one, and the fuller sentence comes while it is still at it."""
    house.s[LOFT]["state"] = "playing"; monkeypatch.setattr(musicmove, "_busy", {go("move the music to downstairs")["source"]}); r = house.run("move the music to downstairs")
    assert house.did("transfer_queue") == [] and r.get("already") and not any(w in (r.get("spoken") or "").lower() for w in ("moved", "now playing", "is playing in", "done"))
