"""2026-12-25: he paused downstairs, walked over, and said "Play Music in the Media Room" 2 min 48 s later. The queue of 76 songs stayed behind, idle; one song came
along through Spotify, and "Spotify wouldn't start" was said while it played. States as recorded; nothing is sent."""
import json
import time
from datetime import datetime, timezone

import pytest

from omi_pipeline import media, musicmove, responder, volumes
from test_music_move import FEED, go
from test_one_queue import DOWN, LOFT, M, Q, RX, SP, house, ma  # noqa: F401
from test_room import env  # noqa: F401

MR = "media_player.mr_ma"
SAID = "Play Music in the Media Room."


def ago(s):
    return datetime.fromtimestamp(time.time() - s, timezone.utc).isoformat()


@pytest.fixture
def home(house, monkeypatch, tmp_path):  # noqa: F811
    """Paused downstairs a while ago: the queue is idle and whole, Spotify shows nothing, the receiver is off."""
    h = house; media._last = None; volumes.reset(); monkeypatch.setenv("OMI_ONE_BRAIN", "*"); h.queues = {DOWN: dict(items=76, current_index=16, current_item={"name": "Only In My Mind"}, shuffle_enabled=False, repeat_mode="off")}
    for e in (DOWN, *M):
        h.s[e]["state"] = "idle"; h.s[e]["attributes"].update(media_title="Only In My Mind", media_content_id="library://track/456")
    h.s[SP] = {"state": "idle", "attributes": {"source_list": ["Media Room", "Pixel"]}}; h.s["media_player.media_room_tv_ma"]["state"] = "off"
    h.s[MR] = {"state": "off", "attributes": {"friendly_name": "Media Room Receiver Media Room Receiver (Music Assistant)", "mass_player_type": "player", "supported_features": 4 | 128 | 256}}
    h.on_at, h.wakes, base = 0.71, True, h.call

    def call(domain, svc, data, target):
        e = target["entity_id"][0]
        if svc == "turn_on":
            h.calls.append((e, svc, data))
            if h.wakes:
                h.s[e]["state"] = "idle"; h.s[e]["attributes"]["volume_level"] = h.on_at
            return {}
        r = base(domain, svc, data, target)
        if svc == "transfer_queue":
            h.queues[e] = h.queues.pop(data["source_player"], None) or {"items": 0}; h.s[e]["attributes"]["app_id"] = "music_assistant"
        return r
    monkeypatch.setattr("omi_pipeline.haact._default_call", call); monkeypatch.setattr(musicmove, "_slow_call", call)
    monkeypatch.setattr(musicmove, "queue_of", lambda e: h.queues.get(e, {"items": 0}))
    h.last = lambda kind="ma", e=DOWN, s=168: setattr(media, "_last", {"kind": kind, "entity": e, "t": time.time() - s})
    h.last(); h.sleeps = []
    h.go = lambda q=SAID, dev="omi-phone": musicmove.execute(go(q), device=dev, get_state=h.get, sleep=h.sleeps.append)
    h.sent = lambda: [c[:2] for c in h.calls if c[1] != "volume_set"]
    yield h
    media._last = None


def test_the_real_case(home):
    r = home.go(); assert r["ok"] and home.sent() == [(MR, "turn_on"), (MR, "transfer_queue")]
    assert home.queues[MR]["items"] == 76 and home.queues[MR]["current_index"] == 16 and "note" not in r
    assert home.s[MR]["attributes"]["volume_level"] == 0.71 and home.did("volume_set") == []


@pytest.mark.parametrize("minutes", [0.2, 2.8, 5, 30, 120, 239])
@pytest.mark.parametrize("library", ["library://track/456", "spotify--Rs9JYPy4://track/4lMm"])
def test_after_any_pause_up_to_the_limit(home, minutes, library):
    home.s[DOWN]["attributes"]["media_content_id"] = library; home.last(s=minutes * 60)
    if minutes < 1:
        home.group("paused"); home.s[SP]["state"] = "playing"; home.s[SP]["attributes"]["source"] = FEED
    assert home.go()["ok"] and (MR, "transfer_queue") in home.sent()


def test_an_old_queue_does_not_start_by_surprise(home, monkeypatch):
    home.last(s=4.1 * 3600); r = home.go()
    assert not r["ok"] and "more than 4 hours ago" in r["spoken"] and home.calls == []
    monkeypatch.setenv("OMI_PICKUP_H", "12"); assert home.go()["ok"]


@pytest.mark.parametrize("dev", ["omi-phone", "pinevoice", "voice-pe", None])
@pytest.mark.parametrize("q,to", [("Play my music in the loft.", LOFT), ("Move my music to the media room.", MR), ("Resume my music in the media room.", MR)])
def test_the_same_from_every_speaker_and_the_tool(home, dev, q, to):
    assert home.go(q, dev)["ok"] and home.sent()[-1] == (to, "transfer_queue")


@pytest.mark.parametrize("q,name", [("Play my music downstairs.", "downstairs"), ("Resume the music downstairs", "downstairs"), ("play music everywhere", "the whole house"), ("Continue my music in the loft", "the loft"), ("play it downstairs", "downstairs"),
                                    ("Play some jazz downstairs", None), ("play music", None), ("Is my music downstairs?", None), ("resume it", None)])
def test_how_he_says_it(q, name):
    assert (musicmove.classify(q) or {}).get("name") == name


def test_in_the_room_where_it_was_paused_it_just_goes_on(home):
    r = home.go("Play my music downstairs."); assert r["ok"] and home.sent() == [(DOWN, "media_play")] and home.queues[DOWN]["items"] == 76


def test_the_last_one_counts_not_every_idle_queue(home):
    home.s[LOFT]["attributes"].update(media_title="Old", media_content_id="library://track/1"); home.queues[LOFT] = {"items": 9}
    assert home.go()["ok"]; assert next(c for c in home.calls if c[1] == "transfer_queue")[2]["source_player"] == DOWN and home.queues[LOFT] == {"items": 9}


def test_nobody_knows_which(home):
    media._last = {}; home.s[LOFT]["attributes"].update(media_title="Old", media_content_id="library://track/1"); home.queues[LOFT] = {"items": 9}
    home.s[LOFT]["last_changed"] = home.s[DOWN]["last_changed"] = ago(100); get = home.get
    home.all = None
    import omi_pipeline.haact as h2
    st = [{**get(e), "last_changed": home.s[e].get("last_changed")} for e in home.s]
    h2.states, keep = (lambda **k: st), h2.states
    try:
        r = home.go(); assert not r["ok"] and r["error"] == "several queues" and home.calls == []
        st[[x["entity_id"] for x in st].index(LOFT)]["last_changed"] = ago(9000); assert home.go()["ok"]
    finally:
        h2.states = keep


def test_spotify_was_last_so_spotify_goes(home):
    home.last("spotify", SP); home.s[SP].update(state="paused"); home.s[SP]["attributes"].update(source="Pixel", media_title="Forever")
    r = home.go(); assert r["ok"] and [s for _, s in home.sent()] == ["turn_on", "select_source", "media_play"] and home.queues[DOWN]["items"] == 76


def test_an_emptied_queue_is_not_resumed(home):
    home.queues[DOWN] = {"items": 0}; home.s[SP]["attributes"]["source_list"] = []; home.s[SP]["attributes"]["source"] = FEED
    r = home.go(); assert not r["ok"] and "Name a song or a playlist" in r["spoken"] and home.calls == []


# --- whatever is queued comes along
def test_a_shorter_queue_is_said(home, monkeypatch):
    monkeypatch.setattr(musicmove, "queue_of", lambda e: {"items": 76} if e == DOWN else {"items": 1 if home.did("transfer_queue") else 0})
    r = home.go(); assert r["ok"] and "only 1 of the 76 queued songs" in r["spoken"] and r["note"] == r["spoken"]


@pytest.mark.parametrize("dev", ["pinevoice", "omi-phone"])
def test_an_unreadable_queue_is_no_claim(home, monkeypatch, dev):
    monkeypatch.setattr(musicmove, "queue_of", lambda e: None); r = home.go(dev=dev); assert r["ok"] and "note" not in r


@pytest.mark.parametrize("q", ["Play my music in the media room.", "Play my music in the loft.", "Play my music downstairs."])
def test_no_queue_is_cleared_filled_or_shortened(home, q):
    home.go(q); assert not {s for _, s in home.sent()} & {"clear_playlist", "play_media", "media_stop", "shuffle_set", "repeat_set"}


def test_a_playlist_brings_shuffle_and_repeat(home, monkeypatch):
    home.last("spotify", SP); home.s[SP] = {"state": "paused", "attributes": {"source": "Pixel", "source_list": ["Pixel"], "media_content_id": "spotify:track:0wZjB0HHNKNpK8e33jrs6S", "media_title": "Forever", "media_playlist": "Mix", "shuffle": True, "repeat": "all"}}
    monkeypatch.setattr(musicmove, "playlist_uri", lambda n: "library://playlist/5"); r = home.go()
    assert r["ok"] and [(s, d) for _, s, d in home.calls if s in ("shuffle_set", "repeat_set")] == [("shuffle_set", {"shuffle": True}), ("repeat_set", {"repeat": "all"})]


@pytest.mark.parametrize("keeps", [True, False])
def test_spotify_itself_that_lost_its_list_is_said(home, keeps):
    home.last("spotify", SP); home.s[SP] = {"state": "paused", "attributes": {"source": "Pixel", "source_list": ["Pixel", "Media Room"], "media_title": "Forever", "media_playlist": "Mix"}}
    get = home.get

    def look(e):
        s = get(e)
        if e == SP and s["attributes"]["source"] == "Media Room" and not keeps:
            s["attributes"].pop("media_playlist")
        return s
    home.get = look; r = home.go(); assert r["ok"] and ("Only this song" in r["spoken"]) == (not keeps)


# --- the receiver
@pytest.mark.parametrize("on,to", [(0.71, 0.71), (0.75, 0.75), (0.80, 0.80), (0.9, 0.75), (0.3, 0.3)])
@pytest.mark.parametrize("route", ["queue", "spotify"])
def test_it_is_switched_on_and_only_lowered_when_too_loud(home, on, to, route):
    if route == "spotify":
        home.last("spotify", SP); home.s[SP]["attributes"]["source"] = "Pixel"; home.s[SP]["state"] = "paused"
    home.on_at = on; assert home.go()["ok"] and home.s[MR]["attributes"]["volume_level"] == to
    kinds = [s for _, s in [c[:2] for c in home.calls]]
    if to != on:
        assert kinds.index("volume_set") < min(kinds.index(x) for x in ("transfer_queue", "select_source") if x in kinds)


def test_a_receiver_that_stays_off(home):
    home.wakes = False; r = home.go()
    assert not r["ok"] and "didn't come on" in r["spoken"] and home.sent() == [(MR, "turn_on")] and 19 <= sum(home.sleeps) <= 21


def test_pause_while_it_comes_on(home, monkeypatch):
    home.wakes = False
    musicmove.execute(go(SAID), device="omi-phone", get_state=home.get, sleep=lambda s: musicmove.heard("media_pause")); assert home.sent() == [(MR, "turn_on")]


def test_the_first_words(home):
    assert musicmove.first_words(go(SAID)) == "Turning on the receiver in the media room."
    home.s[MR]["state"] = "idle"; home.s[MR]["attributes"]["volume_level"] = 0.7; assert musicmove.first_words(go(SAID)) == "Moving the music to the media room."


def test_it_plays_although_spotify_says_so_half_a_minute_later(home):
    """12:31:56 it played there; Home Assistant's Spotify said "paused" until 12:32:27."""
    home.last("spotify", SP); home.s[SP] = {"state": "paused", "attributes": {"source": "Pixel", "source_list": ["Pixel", "Media Room"], "media_title": "Only In My Mind"}}; home.dead = {SP}
    get = home.get

    def look(e):
        s = get(e)
        if e == MR and (SP, "media_play") in home.sent():
            s["state"] = "playing"; s["attributes"].update(app_id="spotify", source="Spotify")
        return s
    home.get = look; r = home.go(); assert r["ok"] and r["spoken"] == "Music moved to the media room."


def test_a_late_start_after_switching_on_is_no_failure(home):
    home.last("spotify", SP); home.s[SP] = {"state": "paused", "attributes": {"source": "Pixel", "source_list": ["Pixel", "Media Room"], "media_title": "x"}}; home.dead = {SP}; get = home.get

    def look(e):
        s = get(e)
        if e == SP and sum(home.sleeps) > 33:
            s["state"] = "playing"
        return s
    home.get = look; assert home.go()["ok"]


# --- remembering what was last
def ev(e, new, old, **a):
    return {"new_state": {"entity_id": e, "state": new, "attributes": a}, "old_state": {"entity_id": e, "state": old, "attributes": a}}


def test_what_he_listened_to_last_is_noted_and_survives_a_restart(home):
    media._last = {}; home.group("playing"); media.on_state(ev(M[0], "playing", "idle", app_id="music_assistant", active_queue=Q))
    assert media.last_music()["entity"] == DOWN  # the group, not the member
    media._last["t"] -= 500; home.group("idle"); media.on_state(ev(DOWN, "paused", "playing", app_id="music_assistant", active_queue=Q))
    assert time.time() - media.last_music()["t"] < 5
    media._last = None; assert media.last_music()["entity"] == DOWN
    t = media.last_music()["t"]; media.on_state(ev(DOWN, "idle", "paused", app_id="music_assistant")); assert media.last_music()["t"] == t


def test_spotify_as_the_feed_is_not_what_he_listened_to(home):
    media.on_state(ev(SP, "playing", "idle", source=FEED)); assert media.last_music()["entity"] == DOWN
    media.on_state(ev(SP, "playing", "idle", source="Pixel")); assert media.last_music()["kind"] == "spotify"


@pytest.mark.parametrize("junk", ["", "{", "[]", json.dumps({"kind": "ma"})])
def test_a_broken_note(home, junk):
    media._last_file().write_text(junk); media._last = None; assert media.last_music() is None


# --- review: a second try, and what waits elsewhere
def test_arrived_but_not_started_so_a_second_try_starts_the_same_76(home):
    home.dead = {MR}; r = home.go(); assert not r["ok"] and home.queues[MR]["items"] == 76 and media.last_music()["entity"] == MR
    home.dead = set(); home.calls.clear(); home.s[MR]["state"] = "idle"
    r = home.go(); assert r["ok"] and home.sent() == [(MR, "media_play")] and home.queues[MR]["items"] == 76


def test_an_error_although_it_arrived(home, monkeypatch):
    real = musicmove._slow_call

    def call(d, svc, data, t):
        real(d, svc, data, t)
        if svc == "transfer_queue":
            raise TimeoutError("timed out")
    monkeypatch.setattr(musicmove, "_slow_call", call); home.dead = {MR}; home.go()
    assert media.last_music()["entity"] == MR


def test_an_error_and_nothing_moved_keeps_the_old_place(home, monkeypatch):
    def call(d, svc, data, t): raise OSError("down")
    monkeypatch.setattr(musicmove, "_slow_call", call); r = home.go(); assert not r["ok"] and media.last_music()["entity"] == DOWN and "replaced" not in r["spoken"]


@pytest.mark.parametrize("state", ["idle", "paused", "off"])
def test_the_last_player_is_empty_and_the_queue_waits_elsewhere(home, state):
    home.last(e=LOFT); home.queues[LOFT] = {"items": 0}; home.group(state) if state != "off" else home.s[DOWN].update(state="off")
    home.s[DOWN]["last_changed"] = ago(300); r = home.go()
    assert r["ok"] and next(c for c in home.calls if c[1] == "transfer_queue")[2]["source_player"] == DOWN and home.queues[MR]["items"] == 76


def test_elsewhere_has_the_same_time_limit(home, monkeypatch):
    get = home.get; monkeypatch.setattr("omi_pipeline.haact.states", lambda **k: [{**get(e), "entity_id": e, "last_changed": home.s[e].get("last_changed")} for e in home.s])
    home.last(e=LOFT); home.queues[LOFT] = {"items": 0}
    for e in (DOWN, *M):
        home.s[e]["last_changed"] = ago(5 * 3600)
    r = home.go(); assert not r["ok"] and "hours ago" in r["spoken"] and home.sent() == []


def test_a_song_on_the_display_of_an_empty_player_is_no_queue(home):
    home.last(e=LOFT); home.queues = {}; home.s[LOFT]["attributes"].update(media_title="Old", media_content_id="library://track/1")
    r = home.go(); assert "transfer_queue" not in [s for _, s in home.sent()]


@pytest.mark.parametrize("n,words", [(9, "replaced the 9 songs that were waiting there"), (1, "replaced the song that was waiting there"), (0, None)])
def test_a_queue_that_waited_in_the_target_room_is_mentioned(home, n, words):
    home.queues[LOFT] = {"items": n}; r = home.go("Play my music in the loft.")
    assert r["ok"] and home.queues[LOFT]["items"] == 76 and ((words in r["spoken"] and r["note"] == r["spoken"]) if words else "note" not in r)


def test_going_on_in_the_same_room_replaces_nothing(home):
    assert "replaced" not in home.go("Play my music downstairs.")["spoken"]


def test_music_loaded_fresh_mentions_it_too(home, monkeypatch):
    home.last("spotify", SP); home.queues[MR] = {"items": 9}
    home.s[SP] = {"state": "paused", "attributes": {"source": "Pixel", "source_list": ["Pixel"], "media_content_id": "spotify:track:0wZjB0HHNKNpK8e33jrs6S", "media_title": "Forever"}}
    r = home.go(); assert r["ok"] and "replaced the 9 songs" in r["spoken"] and "replaced the 9 songs" in r["note"]


# --- each player keeps its own last volume
@pytest.mark.parametrize("his,on_at,end", [(0.6, 0.3, 0.6), (0.75, 0.9, 0.75), (0.78, 0.5, 0.78), (0.9, 0.3, 0.75), (None, 0.71, 0.71), (None, 0.9, 0.75)])
def test_a_receiver_that_was_off_gets_his_own_last_level_there(home, his, on_at, end):
    if his is not None:
        volumes._keep(MR, his)
    home.on_at = on_at; assert home.go(SAID)["ok"] and home.s[MR]["attributes"]["volume_level"] == end  # over 80 it comes on at 75
    assert volumes.last(MR) == his


def test_the_level_of_the_other_room_never_comes_along(home):
    home.s[DOWN]["attributes"]["volume_level"] = 0.9; home.s[LOFT]["attributes"]["volume_level"] = 0.55; before = home.s[RX]["attributes"].get("volume_level")
    assert home.go("Move my music to the loft.")["ok"] and home.s[LOFT]["attributes"]["volume_level"] == 0.55 and home.s[RX]["attributes"].get("volume_level") == before


def test_a_player_of_the_same_group_replaces_nothing(home, monkeypatch):
    """The target shows the group's own queue: the 76 songs are not replaced by themselves."""
    monkeypatch.setattr(musicmove, "queue_of", lambda e: {"items": 76, "queue_id": "q1"}); r = home.go(); assert r["ok"] and "replaced" not in r["spoken"]
