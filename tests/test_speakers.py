"""Several room speakers: who is asking, where the late answer goes, which receiver is meant."""
import json
import threading
import uuid

import pytest

from omi_pipeline import haact, halisten, ledger, musicmove, outreach, responder, room
from test_room import Gateway, env, post, srv  # noqa: F401

PE, LOFT = "voice-pe", "pinevoice"
S_PE, S_LOFT = "assist_satellite.pe", "assist_satellite.pinevoice"
QUIET = next(n for n in dir(outreach) if "quiet" in n.lower() and callable(getattr(outreach, n)))


@pytest.fixture(autouse=True)
def two(monkeypatch, env):  # noqa: F811
    monkeypatch.setenv("OMI_ROOM_SATELLITE", S_PE)
    monkeypatch.setenv("OMI_ROOM_SPEAKERS", json.dumps({LOFT: {"satellite": S_LOFT, "name": "Loft", "music": "loft"}}))
    monkeypatch.setenv("OMI_PRIVATE_DEVICES", "omi-phone,voice-pe,pinevoice")
    monkeypatch.setenv("OMI_ONE_BRAIN", "*")
    monkeypatch.setenv("OMI_ROOM_WAIT_S", "0.1")
    monkeypatch.setattr(outreach, QUIET, lambda *a, **k: False)
    haact.reset()
    yield
    haact.reset()


def live(monkeypatch, **st):
    monkeypatch.setitem(haact._states_cache, "live", True)
    monkeypatch.setitem(haact._states_cache, "states", [{"entity_id": f"assist_satellite.{k}", "state": v} for k, v in st.items()])


def test_named_satellite(monkeypatch):
    assert room.from_satellite(PE, S_LOFT) == LOFT and room.from_satellite(PE, S_PE) == PE
    new = room.from_satellite(PE, "assist_satellite.Guest_Room!")
    assert new == "satellite-guest-room" and room.is_room(new) and not room.is_private(new) and room.agent(new) == "voice-room" and room.name(new) == "guest room"
    assert room.from_satellite("voice-pe-test", S_LOFT) == "voice-pe-test"


def test_without_a_name_the_one_that_listens(monkeypatch):
    assert room.from_satellite(PE, None) == PE  # no live view of HA
    for st, dev in (({"pe": "idle", "pinevoice": "processing"}, LOFT), ({"pe": "listening", "pinevoice": "idle"}, PE), ({"pe": "processing", "pinevoice": "listening"}, PE),
                    ({"pe": "idle", "pinevoice": "idle"}, PE), ({"other": "processing"}, "satellite-other"), ({"pe": "listening", "other": "listening"}, "satellite-other"), ({"pe": "listening", "pinevoice": "listening"}, PE)):
        live(monkeypatch, **st)
        assert room.from_satellite(PE, None) == dev, st


def test_nothing_changes_while_no_satellite_is_set(monkeypatch):
    monkeypatch.setenv("OMI_ROOM_SATELLITE", ""); monkeypatch.setenv("OMI_ROOM_SPEAKERS", "")
    assert room.from_satellite(PE, S_LOFT) == PE
    monkeypatch.setenv("OMI_ROOM_SPEAKERS", "[broken")
    assert room.from_satellite(PE, S_LOFT) == PE and room.is_room(PE) and not room.is_room(LOFT)


def test_turn_over_http_goes_to_its_own_lane(srv, monkeypatch):  # noqa: F811
    seen = []
    monkeypatch.setattr(room, "run", lambda d, t, c=None, **k: seen.append(d) or {"text": "ok", "kind": "x", "turn_id": "1", "late": False})
    for s in (S_LOFT, S_PE, None):
        post(f"{srv}/v1/voice/text-turn", {"device": PE, "text": "hi", "satellite": s})
    assert seen == [LOFT, PE, PE]


def test_prompt_session_and_music_of_each(monkeypatch):
    for dev, name, key, q in ((LOFT, "Loft", "hook:voice:room-pinevoice", "What is a good jazz record?"), (PE, "living room", "hook:voice:room", "Who painted the Mona Lisa?")):
        gw = Gateway(monkeypatch, "Okay.")
        room.run(dev, q, be=gw)
        b = gw.bodies[-1]
        assert b["sessionKey"] == key and b["agentId"] == "voice" and f"the {name} speaker. Heard by: Damon" in b["message"]
        assert ("without a room means the loft" in b["message"]) is (dev == LOFT)


def test_late_answer_on_the_speaker_that_asked(monkeypatch, env):  # noqa: F811
    said = []
    monkeypatch.setattr("omi_pipeline.musicmove._slow_call", lambda *a: said.append(a[3]["entity_id"]) or {})
    room._turns[PE] = {"id": "f" * 8, "device": PE, "at": 0, "open": True, "lines": []}  # the other room is talking
    assert room.late(LOFT + "-t1a2b3c4d", "Done.") == "speaker" and said == [S_LOFT]
    assert room.late(PE, "Done.") == "telegram" and "living room speaker" in env[-1]
    room._turns.clear()
    assert room.late(PE, "Done.") == "speaker" and said[-1] == S_PE


def test_line_without_an_address_is_not_guessed_between_two(monkeypatch):
    for d in (PE, LOFT):
        room._turns[d] = {"id": "a" * 8, "device": d, "at": 9e12, "open": True, "agent": True, "lines": []}
    assert room.misdirected("omi-phone") is None
    room._turns.clear()


def test_both_hear_one_sentence_and_one_answers(monkeypatch, env):  # noqa: F811
    for n in ("office", "kitchen", "hall", "porch", "bedroom"):
        ledger.reset()
        got, go = [], threading.Barrier(2)
        def hear(d):
            go.wait(); got.append(ledger.admit("omi-wake-pe", d, f"turn off the {n} lights"))
        ts = [threading.Thread(target=hear, args=(d,)) for d in (PE, LOFT)]
        [t.start() for t in ts]; [t.join() for t in ts]
        assert sorted(g["act"] for g in got) == [False, True], got


def test_play_and_volume_mean_this_room(monkeypatch, env):  # noqa: F811
    moved, vol = [], []
    monkeypatch.setattr(haact, "enabled", lambda: True); monkeypatch.setattr(haact, "configured", lambda: True); monkeypatch.setattr(musicmove, "enabled", lambda: True)
    monkeypatch.setattr(responder.musicmove, "execute", lambda c, **k: moved.append((k["device"], c["source"])) or {"ok": True, "text": "Playing in the loft."})
    monkeypatch.setattr(responder.media, "enabled", lambda: True)
    monkeypatch.setattr(responder.media, "execute", lambda c, **k: vol.append((k["device"], c["cmd"], k.get("volume_player"))) or {"ok": True, "text": "Okay."})
    monkeypatch.setattr(ledger, "admit", lambda *a, **k: {"act": True, "reason": "new", "event_id": "e", "ref": None})  # same words twice on purpose
    for d in (LOFT, PE):
        room.run(d, "Play the music.", be=Gateway(monkeypatch, "Okay.")); room.run(d, "Turn the volume up.", be=Gateway(monkeypatch, "Okay."))
    rx = musicmove.target("loft")["volume"][0]
    assert moved == [(LOFT, musicmove.target("loft")["source"])]
    assert (LOFT, "volume_up", rx) in vol and (PE, "volume_up", None) in vol and any(v[:2] == (PE, "play") for v in vol)


def test_volume_uses_the_receiver_only_while_it_is_on(monkeypatch):
    from omi_pipeline import media
    monkeypatch.setenv("OMI_HASS_URL", "http://ha"); monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    st = lambda rx: [{"entity_id": "media_player.spotify_damon", "state": "playing", "attributes": {"volume_level": 0.5}}, {"entity_id": "media_player.rx", "state": rx, "attributes": {"volume_level": 0.6}}]  # noqa: E731
    for s, e in (("on", "media_player.rx"), ("off", "media_player.spotify_damon"), ("unavailable", "media_player.spotify_damon")):
        got = []
        monkeypatch.setattr(haact, "states", lambda **k: st(s)); monkeypatch.setattr(haact, "call", lambda d, sv, data, **k: got.append(k["entities"][0]) or {"ok": True})
        media.execute({"cmd": "volume_up"}, volume_player="media_player.rx")
        assert got == [e]


MA, RX, SP = "media_player.loft_ma", "media_player.rx", "media_player.spotify_damon"


@pytest.fixture
def loft(monkeypatch, tmp_path):
    """The Loft as set up after the move: music plays on MA, its loudness is the receiver's."""
    from omi_pipeline import duck
    st = {SP: ("playing", 0.7), MA: ("playing", 1.0), RX: ("on", 0.6)}
    calls = []
    def call(domain, service, data, target):
        e = target["entity_id"][0]
        calls.append((e, service, data.get("volume_level")))
        if service == "volume_set":
            st[e] = (st[e][0], data["volume_level"])
        if service in ("media_pause", "media_stop") and e in st:  # "Paused." is only said once it has stopped
            st[e] = ("paused" if service == "media_pause" else "idle", st[e][1])
        return {}
    one = lambda e: {"entity_id": e, "state": st[e][0], "attributes": {"volume_level": st[e][1]}}  # noqa: E731
    for k, v in {"OMI_DUCK": "1", "OMI_HASS_URL": "http://ha", "OMI_HASS_TOKEN": "t", "OMI_VOLUME_OF": json.dumps({MA: RX}),
                 "OMI_ROOM_SPEAKERS": json.dumps({LOFT: {"satellite": S_LOFT, "name": "Loft", "music": "loft", "player": MA}})}.items():
        monkeypatch.setenv(k, v)
    from omi_pipeline import media
    monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path)); media.remember(None)
    monkeypatch.setenv("OMI_PAUSED_MARGIN_S", "0")  # these answer within 0.1 s; the margin is tested in test_paused_really.py
    duck.reset(); duck._getter, duck._caller = one, call
    monkeypatch.setattr(haact, "_default_call", call); monkeypatch.setattr(haact, "states", lambda **k: [one(e) for e in st]); monkeypatch.setattr(haact, "state_of", one)
    yield st, calls
    duck.reset()


def sat(state, eid=S_LOFT):
    halisten.on_state({"entity_id": eid, "new_state": {"entity_id": eid, "state": state, "context": {"id": uuid.uuid4().hex}}})


def wait(f):
    import time
    end = time.time() + 2
    while time.time() < end and not f():
        time.sleep(0.01)
    return f()


def test_loft_dips_the_receiver_and_never_spotify(loft):
    st, calls = loft
    sat("listening"); assert wait(lambda: calls == [(RX, "volume_set", 0.12)])
    sat("processing"); sat("responding"); sat("idle")
    assert wait(lambda: len(calls) == 2) and calls[1] == (RX, "volume_set", 0.6) and st[SP][1] == 0.7
    st[RX] = ("off", 0.6)
    sat("listening"); sat("idle", S_PE); sat("listening", S_PE)
    assert not wait(lambda: len(calls) > 2)


def test_phone_dips_the_receiver_when_the_loft_player_plays(loft, monkeypatch):
    from omi_pipeline import duck
    st, calls = loft
    st[SP] = ("paused", 0.7)
    monkeypatch.setitem(haact._states_cache, "states", haact.states()); monkeypatch.setitem(haact._states_cache, "t", 9e12)
    duck.on_wake("omi-phone", 1).join(2)
    assert calls == [(RX, "volume_set", 0.12)] and duck.restore("omi-phone") and st[RX][1] == 0.6


FEED = "Music Assistant Playback"


@pytest.fixture
def fed(loft, monkeypatch):
    """2026-12-24 14:13: Music Assistant plays on the Loft player and Spotify only feeds it. fed(entity, state, **attributes) changes one."""
    from omi_pipeline import duck, ledger
    st, calls = loft
    more = {SP: {"source": FEED, "media_title": "Song A"}, MA: {"app_id": "music_assistant", "media_title": "Song A"}}
    changed = {}
    one = lambda e: {"entity_id": e, "state": st[e][0], "last_changed": changed.get(e, ""), "attributes": {"volume_level": st[e][1], **more.get(e, {})}}  # noqa: E731
    duck._getter = one
    monkeypatch.setattr(haact, "states", lambda **k: [one(e) for e in st]); monkeypatch.setattr(haact, "state_of", one)

    def put(e=None, state=None, at="", **a):
        if e:
            st[e] = (state or st.get(e, ("", 0))[0], st.get(e, ("", 0.5))[1]); more[e] = {**more.get(e, {}), **a}; changed[e] = at
        calls.clear(); ledger.reset(); duck._known.clear()
        monkeypatch.setitem(haact._states_cache, "states", haact.states()); monkeypatch.setitem(haact._states_cache, "t", 9e12)
    monkeypatch.setattr(haact, "meta", lambda *a, **k: {"media_player.cast_group": {"model": "Google Cast Group"}, MA: {"model": "Receiver"}})
    put()
    return put, st, calls


@pytest.mark.parametrize("q,svc,said", [("Next track", "media_next_track", "Skipped."), ("Go back.", "media_previous_track", "Going back."), ("Pause my music.", "media_pause", "Paused.")])
@pytest.mark.parametrize("dev", [LOFT, PE])
def test_music_assistant_gets_the_commands_while_spotify_feeds_it(fed, dev, q, svc, said):
    put, _, calls = fed
    assert room.run(dev, q)["text"] == said and calls == [(MA, svc, None)]


@pytest.mark.parametrize("dev", [LOFT, PE])
def test_resume_and_volume_go_there_too(fed, dev):
    put, st, calls = fed
    assert room.run(dev, "Turn it up.")["text"] == "Volume 65." and calls == [(RX, "volume_set", 0.65)]
    put(SP, "paused"); put(MA, "paused")
    assert room.run(dev, "Resume the music.")["text"] == "Playing." and calls == [(MA, "media_play", None)]


@pytest.mark.parametrize("q,spoken,want", [
    ("Next Track.", "Skipped.", (MA, "media_next_track", None)), ("Skip.", "Skipped.", (MA, "media_next_track", None)), ("Previous song.", "Going back.", (MA, "media_previous_track", None)),
    ("Pause my music.", "Paused.", (MA, "media_pause", None)), ("Resume my music.", "Playing.", (MA, "media_play", None)), ("Volume 40 percent.", "Volume 40.", (RX, "volume_set", 0.4))])
def test_the_phone_goes_straight_to_music_assistant_and_its_turn_has_a_result(fed, q, spoken, want, monkeypatch, tmp_path):
    import time
    from omi_pipeline import speak, turns
    put, _, calls = fed
    monkeypatch.setenv("OMI_TELEMETRY_DIR", str(tmp_path / "tel")); monkeypatch.setenv("OMI_ONE_BRAIN", ""); turns.reset()
    if q.startswith("Resume"):
        put(SP, "paused"); put(MA, "paused")
    items = []
    monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: True); monkeypatch.setattr(speak, "prerender", lambda i: items.append(i))
    # 14:20: the answer had been heard, which closes the turn, while the Telegram copy was still on its way
    monkeypatch.setattr(responder, "_tg", lambda *a, **k: turns.on_played(items[-1]["id"], time.time(), time.time()) and True)
    responder.handle("omi-phone", {"question": q, "chunk": None, "detected_at": time.time(), "context": "", "endpoint_reason": "fast_intent"}, None)
    assert calls == [want] and [i["text"] for i in items] == [spoken]
    (r,) = [json.loads(x) for f in (tmp_path / "tel").glob("turns-*.jsonl") for x in f.read_text().splitlines()]
    assert r["closed"] == "played" and r["kind"] == "media" and r["result"]["ok"] and r["result"]["entity"] == want[0]
    turns.reset()


@pytest.mark.parametrize("dev", [LOFT, PE])
def test_direct_spotify_still_gets_them(fed, dev):
    put, _, calls = fed
    put(MA, "idle"); put(SP, "playing", source="Loft receiver")
    assert room.run(dev, "Next track")["text"] == "Skipped." and calls == [(SP, "media_next_track", None)]


def test_it_goes_by_what_plays_and_two_rooms_stay_as_before(fed):
    from omi_pipeline import media
    put, st, calls = fed
    go = lambda c, **k: media.execute({"cmd": c}, device=PE, **k)  # noqa: E731
    put("media_player.tv", "playing", at="9", app_id="youtube")
    assert go("next")["entity"] == MA
    put("media_player.kitchen_ma", "playing", at="8", app_id="music_assistant")  # two rooms
    for c in ("next", "pause", "volume_up"):
        r = go(c)
        assert not r["ok"] and "2 places" in r["spoken"] and calls == []  # asked, not guessed
    put("media_player.kitchen_ma", "idle"); put("media_player.tv", "off"); put(MA, "paused")  # paused, and Spotify still says "playing"
    r = go("pause")
    assert not r["ok"] and r["spoken"] == "Nothing's playing." and calls == []


def test_the_loft_speaker_under_the_other_ones_name(fed, monkeypatch):
    """No speaker settings at all, as live today: it reports as voice-pe, and no player belongs to it."""
    put, st, calls = fed
    for k in ("OMI_ROOM_SPEAKERS", "OMI_ONE_BRAIN", "OMI_VOLUME_OF"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(responder, "_tg", lambda *a, **k: False)
    for q, svc, v in (("Next track", "media_next_track", None), ("Go back.", "media_previous_track", None), ("Set the volume to 40 percent.", "volume_set", 0.4), ("Pause my music.", "media_pause", None)):
        put(); room.run(PE, q)
        assert calls == [(MA, svc, v)], q
    put(SP, "paused"); put(MA, "paused"); room.run(PE, "Resume my music.")
    assert calls == [(MA, "media_play", None)]


TV = "media_player.tv"


def ago(s):
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(seconds=s)).isoformat()


def pause_and_wait(put, spotify, **sp):
    """Paused by voice; 30 s later Music Assistant has stopped the player."""
    from omi_pipeline import media
    r = media.execute({"cmd": "pause"}, device=PE)
    assert r["ok"] and r["entity"] == MA
    put(SP, spotify, **sp); put(MA, "idle", at=ago(0))


@pytest.mark.parametrize("spotify,src", [("paused", FEED), ("idle", None), ("playing", FEED)])
@pytest.mark.parametrize("own", [None, MA])
@pytest.mark.parametrize("restart", [False, True])
def test_resume_after_music_assistant_stopped_the_paused_player(fed, spotify, src, own, restart, monkeypatch):
    from omi_pipeline import media
    put, _, calls = fed
    put(TV, "paused", at=ago(9000), app_id="youtube")  # paused long before
    pause_and_wait(put, spotify, source=src)
    if restart:
        monkeypatch.setattr(media, "_paused", None)
    r = media.execute({"cmd": "play"}, device="omi-phone", room_player=own)
    assert r["spoken"] == "Playing." and calls == [(MA, "media_play", None)]
    assert media.recall() is None


def test_resume_does_not_bring_back_what_something_else_replaced(fed, monkeypatch):
    import time
    from omi_pipeline import media
    put, st, calls = fed
    play = lambda: media.execute({"cmd": "play"}, device=PE)  # noqa: E731
    ev = lambda e, new, old="idle", **a: halisten.on_state({"entity_id": e, "old_state": {"state": old}, "new_state": {"entity_id": e, "state": new, "attributes": a}})  # noqa: E731
    pause_and_wait(put, "idle", source=None)
    put(TV, "playing"); assert play()["entity"] == TV and calls == []                     # plays now
    put(TV, "paused", at=ago(-5)); assert play()["entity"] == TV                          # was paused later, so that is meant
    put(TV, "off"); put(SP, "idle", source=None); put(MA, "playing"); pause_and_wait(put, "idle", source=None)
    ev(SP, "playing", source=FEED); ev(SP, "playing"); ev(RX, "playing", "on"); ev(TV, "playing", "playing"); ev("light.x", "playing")
    assert media.recall()["entity"] == MA                                                 # none of these is something else starting
    ev(TV, "playing"); ev(TV, "off", "playing")                                           # came and went
    assert media.recall() is None and not play()["ok"] and calls == []
    put(MA, "playing"); pause_and_wait(put, "idle", source=None); ev(SP, "playing", source="Kitchen")
    assert media.recall() is None
    put(MA, "playing"); pause_and_wait(put, "idle", source=None)
    now = time.time(); monkeypatch.setattr(media.time, "time", lambda: now + 2 * 3600 + 1)
    assert not play()["ok"] and calls == []                                               # two hours are over


def test_a_pause_by_the_voice_agent_is_remembered_and_the_last_pause_counts(fed):
    from omi_pipeline import media
    put, _, calls = fed
    assert haact.call("media_player", "media_pause", {}, entities=[MA], device=PE)["ok"] and media.recall()["entity"] == MA
    assert haact.call("media_player", "media_pause", {}, entities=[TV if TV in fed[1] else SP], device=PE)["ok"] and media.recall() is None


@pytest.mark.parametrize("sp", ["playing", "paused"])
def test_with_the_loft_paused_the_tv_is_meant(fed, sp):
    from omi_pipeline import media
    put, st, calls = fed
    go = lambda c: media.execute({"cmd": c}, device=PE)  # noqa: E731
    put(SP, sp); put(MA, "paused"); put(TV, "playing", app_id="youtube")
    assert go("pause")["entity"] == TV; st[TV] = ("playing", st[TV][1]); assert go("volume_up")["entity"] == TV and calls == [(TV, "media_pause", None), (TV, "volume_set", 0.6)]
    assert st[RX][1] == 0.6
    put(TV, "off")
    assert go("play")["entity"] == MA


@pytest.mark.parametrize("now,q,lvl,said", [
    (0.775, "Turn it up.", 0.825, "Volume 82."), (0.98, "Louder.", 1.0, "Volume 100."), (0.775, "Volume 100.", 0.875, "I stopped at 88. Say it again to go higher."),
    (0.3, "Set the volume to 80 percent.", 0.4, "I stopped at 40. Say it again to go higher."), (0.3, "Volume 40.", 0.4, "Volume 40."), (0.775, "Volume 20.", 0.2, "Volume 20."),
    (0.95, "Volume 100.", 1.0, "Volume 100."), (0.775, "Turn it down.", 0.675, "Volume 68.")])
@pytest.mark.parametrize("dev", [LOFT, PE])
def test_no_big_jump_on_the_receiver(fed, now, q, lvl, said, dev):
    put, st, calls = fed
    st[RX] = ("on", now); put()
    got = room.run(dev, q)["text"]
    assert calls == [(RX, "volume_set", lvl)] and got == said


def test_the_limit_counts_from_the_real_level_not_from_the_dip(fed):
    from omi_pipeline import duck, media
    put, st, calls = fed
    duck.on_wake("omi-phone", 7).join(2)
    assert st[RX][1] == 0.12
    r = media.execute({"cmd": "volume_set", "level": 100}, device="omi-phone")
    assert r["data"]["volume_level"] == 0.7 and st[RX][1] == 0.7


def test_an_unknown_level_is_left_alone_and_other_players_keep_their_steps(fed, monkeypatch):
    from omi_pipeline import media
    put, st, calls = fed
    st[RX] = ("on", None); put()
    for c in ({"cmd": "volume_up"}, {"cmd": "volume_down"}, {"cmd": "volume_set", "level": 30}):
        r = media.execute(c, device=PE)
        assert not r["ok"] and "can't see" in r["spoken"]
    assert calls == []
    put(MA, "idle"); put(SP, "idle"); put(TV, "playing", app_id="youtube")
    assert media.execute({"cmd": "volume_set", "level": 90}, device=PE)["data"]["volume_level"] == 0.9


def test_the_voice_agent_cannot_jump_either_but_main_and_a_move_can(fed):
    put, st, calls = fed
    go = lambda e, v, **k: haact.call("media_player", "volume_set", {"volume_level": v}, entities=[e], device="omi-phone", **k)  # noqa: E731
    r = go(RX, 1.0)
    assert not r["ok"] and "it is at 60, so at most 70" in r["error"] and calls == []
    st[MA] = ("playing", 0.5); put()
    assert not go(MA, "1.0")["ok"] and calls == []  # the player on it counts too
    assert go(RX, 0.7)["ok"] and go(RX, 0.2)["ok"] and not go(SP, 1.0)["ok"]
    assert go(RX, 0.9, agent="main")["ok"] and go(RX, 0.2)["ok"] and go(RX, 0.7125, path="fast")["ok"]
    assert [c[2] for c in calls if c[0] == RX] == [0.7, 0.2, 0.9, 0.2, 0.7125]


@pytest.mark.parametrize("src", ["Loft receiver", "Pixel", None])
@pytest.mark.parametrize("dev", [LOFT, PE, "omi-phone"])
def test_direct_spotify_has_the_same_limits(fed, src, dev):
    """09:58:48: Spotify, played directly on the receiver, dipped to 14 % and the receiver went to 13.75 %."""
    from omi_pipeline import media
    put, st, calls = fed
    st[SP] = ("playing", 0.4); put(MA, "idle"); put(SP, source=src)
    r = media.execute({"cmd": "volume_set", "level": 100}, device=dev)
    assert calls == [(SP, "volume_set", 0.5)] and r["spoken"] == "I stopped at 50. Say it again to go higher."
    assert media.execute({"cmd": "volume_up"}, device=dev)["data"]["volume_level"] == 0.55
    st[SP] = ("playing", None); put()
    assert not media.execute({"cmd": "volume_up"}, device=dev)["ok"] and calls == []


def agent(service, ents=(), data=None, **k):
    return haact.call(*service.split("."), data or {}, entities=list(ents), **{"device": "omi-phone", **k})


FULL = {"volume_level": 1.0}


@pytest.mark.parametrize("svc,ents,data", [
    ("media_player.volume_set", [], {"area_id": "loft", **FULL}), ("media_player.volume_set", [], {"device_id": "d", **FULL}), ("media_player.volume_set", [RX], {"area_id": "loft", "volume_level": 0.6}),
    ("media_player.volume_set", [], {"floor_id": "f", **FULL}), ("media_player.volume_set", [], {"label_id": "l", **FULL}), ("media_player.volume_set", [], {"target": {"entity_id": RX}, **FULL}),
    ("media_player.volume_set", ["all"], FULL), ("media_player.volume_set", [], {"entity_id": "all", **FULL}), ("media_player.volume_set", ["0123456789abcdef0123456789abcdef"], FULL), ("media_player.volume_set", [], FULL),
    ("media_player.volume_set", ["media_player.not_there"], {"volume_level": 0.1}), ("media_player.volume_set", ["group.all_players"], {"volume_level": 0.1}), ("media_player.volume_set", ["{{ x }}"], {"volume_level": 0.1}),
    ("media_player.volume_set", ["media_player.cast_group"], {"volume_level": 0.1}), ("media_player.volume_set", ["media_player.g1"], {"volume_level": 0.1}), ("media_player.volume_set", ["media_player.g2"], {"volume_level": 0.1}), ("media_player.volume_set", ["media_player.g3"], {"volume_level": 0.1}),
    *[("media_player.volume_set", [RX], {"volume_level": v}) for v in ("nan", float("nan"), "inf", float("inf"), -1, 5, None, True, "loud", [0.1])], ("media_player.volume_set", [RX], {}),
    ("media_player.volume_set", [TV, RX], FULL), ("media_player.volume_set", [SP], FULL), ("Media_Player.Volume_Set", [f"{TV}, {RX}"], FULL),
    ("scene.apply", [], {"entities": {RX: {"state": "on", "volume_level": 1.0}}}), ("scene.apply", [], {"entities": {SP: {"state": "playing", "VOLUME_LEVEL": 1.0}}}), ("scene.create", [], {"scene_id": "x", "entities": {RX: FULL}}),
    ("music_assistant.play_announcement", [MA], {"url": "http://x/a.mp3", "announce_volume": 100}), ("music_assistant.play_announcement", [TV], {"url": "http://x/a.mp3", "announce_volume": 5}),
])
def test_the_voice_agent_has_one_way_to_set_a_volume(fed, svc, ents, data):
    put, st, calls = fed
    put(TV, "playing"); put("media_player.g1", "off", group_members=[MA, TV]); put("media_player.cast_group", "off"); put("media_player.g2", "on", entity_id=[RX]); put("media_player.g3", "on", mass_player_type="group")
    r = agent(svc, ents, data)
    assert not r["ok"] and calls == [] and (r.get("gated") or r["error"].startswith("NOT DONE"))


def test_what_the_voice_agent_may_still_do(fed):
    put, st, calls = fed
    put(TV, "playing", group_members=[TV]); put(MA, "playing", group_members=[])
    for ents, v in (([TV], 1.0), ([RX], 0.7), ([RX], 0.2), ([TV, RX], 0.25), ([SP], 0.8), ([TV], "0.3")):
        assert agent("media_player.volume_set", ents, {"volume_level": v})["ok"], ents
    for svc, d in (("media_player.volume_mute", {"is_volume_muted": True}), ("media_player.volume_down", {}), ("media_player.media_pause", {})):
        assert agent(svc, [RX], d)["ok"]


G, K1, K2 = "media_player.downstairs", "media_player.kitchen", "media_player.hall"


@pytest.fixture
def group(fed):
    put, st, calls = fed
    for e in (K1, K2):
        put(e, "idle", app_id="music_assistant", mass_player_type="player", group_members=[])

    def ask(members, key="group_members", v=0.9, name=G, **a):
        put(name, "off", mass_player_type="group", **{key: members, **a})
        return agent("media_player.volume_set", [name], {"volume_level": v}), calls
    return ask, put, st


@pytest.mark.parametrize("key", ["group_members", "entity_id"])
def test_a_group_of_ordinary_speakers_gets_its_volume(group, key):
    ask, put, _ = group
    for m in ([K1, K2], [K1], [G, K1, K2]):  # some lists name the group itself too
        r, calls = ask(m, key)
        assert r["ok"] and calls == [(G, "volume_set", 0.9)]


@pytest.mark.parametrize("key", ["group_members", "entity_id"])
@pytest.mark.parametrize("bad", [None, [], [G], [K1, RX], [K1, MA], [K1, SP], [K1, "media_player.gone"], [K1, "media_player.inner"], [K1, "media_player.cast_group"], [K1, "light.x"], [K1, 7]])
def test_a_group_with_anything_else_in_it_does_not(group, key, bad):
    ask, put, _ = group
    put("media_player.inner", "idle", group_members=[K2]); put("media_player.cast_group", "idle"); put("light.x", "on")
    r, calls = ask(bad, key)
    assert not r["ok"] and calls == [] and "one by one" in r["error"]


def test_the_members_are_those_at_call_time(group):
    ask, put, _ = group
    assert ask([K1, K2])[0]["ok"] and not ask([K1, K2, MA])[0]["ok"] and ask([K2])[0]["ok"]
    r, calls = ask([K1], v=0.2); calls.clear()
    assert not agent("media_player.volume_set", [G, RX], {"volume_level": 1.0})["ok"] and calls == []  # next to a receiver: its limit holds


def test_a_leader_of_synced_players_is_a_group(group):
    ask, put, _ = group
    put(K1, "playing", group_members=[K1, K2])
    assert agent("media_player.volume_set", [K1], {"volume_level": 0.9})["ok"]
    put(K1, "playing", group_members=[K1, MA])
    assert not agent("media_player.volume_set", [K1], {"volume_level": 0.9})["ok"]


def test_without_the_registry_nothing_hidden_is_assumed_harmless(group, monkeypatch):
    ask, put, _ = group
    monkeypatch.setattr(haact, "meta", lambda *a, **k: {})
    assert not agent("media_player.volume_set", [K1], {"volume_level": 0.1})["ok"]


def test_a_player_is_compared_with_its_receiver(fed):
    put, st, calls = fed
    st[MA] = ("playing", 0.75); st[RX] = ("on", 0.35); put()
    assert "it is at 35, so at most 45" in agent("media_player.volume_set", [MA], {"volume_level": 0.85})["error"] and calls == []
    assert agent("media_player.volume_set", [MA], {"volume_level": 0.45})["ok"]
    st[RX] = ("unavailable", None); put()
    assert "unknown" in agent("media_player.volume_set", [MA], {"volume_level": 0.2})["error"] and calls == []


def test_main_is_not_limited(fed, monkeypatch):
    put, st, calls = fed
    for svc, ents, d in (("media_player.volume_set", [RX], FULL), ("media_player.volume_set", [], {"area_id": "loft", **FULL}), ("music_assistant.play_announcement", [MA], {"url": "u", "announce_volume": 100})):
        n = []
        assert agent(svc, ents, d, agent="main", device=None, caller=lambda *a: n.append(a) or {})["ok"] and n


@pytest.mark.parametrize("on", [True, False])
def test_guest_mode_forgets_what_was_paused(fed, on, monkeypatch):
    from omi_pipeline import guests, media
    put, _, calls = fed
    pause_and_wait(put, "idle", source=None)
    assert media.recall()
    guests.set_on(on, "telegram"); monkeypatch.setattr(media, "_paused", None)  # not in the file either
    assert media.recall() is None and not media.execute({"cmd": "play"}, device=PE)["ok"] and calls == []


def test_phone_dips_the_receiver_not_the_feed(fed, monkeypatch):
    from omi_pipeline import duck
    put, st, calls = fed
    duck.on_wake("omi-phone", 1).join(2)
    assert calls == [(RX, "volume_set", 0.12)] and duck.restore("omi-phone") and st[RX][1] == 0.6
    put(MA, "idle"); monkeypatch.setitem(haact._states_cache, "t", 0)
    duck.on_wake("omi-phone", 2).join(2)
    assert calls == []


@pytest.mark.parametrize("dev", [LOFT, "omi-phone"])
def test_skipped_is_said_only_when_the_call_worked(fed, dev, monkeypatch):
    import time
    said = []
    monkeypatch.setattr(responder, "_say", lambda d, t, s: said.append(t)); monkeypatch.setattr(responder, "_tg", lambda *a, **k: False)

    def slow(ok):
        def call(*a):
            time.sleep(0.5)  # longer than the 0.3 s after which "Skipped." used to be said
            assert said == []
            if not ok:
                raise OSError("HTTP 500")
            return {}
        return call
    for ok, text in ((False, "Couldn't reach the player."), (True, "Skipped.")):
        fed[0](); said.clear(); monkeypatch.setattr(haact, "_default_call", slow(ok))
        responder.handle(dev, {"question": "Next track", "chunk": None, "detected_at": time.time(), "context": "", "endpoint_reason": "eou"}, None)
        assert said == [text]


def test_loft_controls_its_own_player_first(loft):
    from omi_pipeline import media
    st, calls = loft
    go = lambda c: media.execute({"cmd": c}, device=LOFT, room_player=MA, volume_player=RX)  # noqa: E731
    go("pause"); go("volume_up")
    assert calls == [(MA, "media_pause", None), (RX, "volume_set", 0.65)]
    st[MA] = ("idle", 1.0); go("pause")
    assert calls[-1] == (SP, "media_pause", None)
    st[MA] = ("paused", 1.0); go("play")
    assert calls[-1] == (MA, "media_play", None)


def test_before_the_move_it_is_a_speaker_like_the_other(monkeypatch):
    monkeypatch.setenv("OMI_ROOM_SPEAKERS", json.dumps({LOFT: {"satellite": S_LOFT, "name": "PineVoice"}}))
    from omi_pipeline import duck
    monkeypatch.setattr(duck, "on_wake", lambda *a: pytest.fail("dipped"))
    sat("listening")
    gw = Gateway(monkeypatch, "Okay."); room.run(LOFT, "What is a good jazz record?", be=gw)
    assert "the PineVoice speaker" in gw.bodies[-1]["message"] and "Loft" not in gw.bodies[-1]["message"] and "without a room" not in gw.bodies[-1]["message"]


def test_two_pods_dip_once(loft):
    from omi_pipeline import duck
    ev = {"entity_id": S_LOFT, "new_state": {"entity_id": S_LOFT, "state": "listening", "context": {"id": "same"}}}
    halisten.on_state(ev); assert wait(lambda: len(loft[1]) == 1)
    duck._dips[RX]["timer"].cancel(); duck._dips.clear()  # the other pod knows nothing of this dip
    halisten.on_state(ev); halisten.on_state({**ev, "new_state": {**ev["new_state"], "state": "processing"}})
    assert not wait(lambda: len(loft[1]) > 1)


def test_one_name_for_two_microphones_runs_a_command_once(env, monkeypatch):  # noqa: F811
    say = lambda text, at, dev=PE: ledger.admit("omi-wake-pe", dev, text, key=f"{text}{at}{dev}", ts=at)["act"]  # noqa: E731
    now = __import__("time").time()
    assert say("Skip this track.", now) and not say("skip this track", now + 0.4) and not say("Skip this track", now + 1.9)
    assert say("Skip this track.", now + 2.5) and say("Louder.", now + 2.6) and say("Lights on in the kitchen", now + 2.7)
