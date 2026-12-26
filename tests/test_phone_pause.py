"""Pause, resume and skip for the Music Assistant app on his phone while Home Assistant doesn't show it. Stand-ins only."""
import time

import pytest
from test_music_move import DOWN, LOFT, SP, env, house  # noqa: F401
from test_my_phone import LQ, PHONE, PQ, ma  # noqa: F401

from omi_pipeline import haact, maqueues, media


@pytest.fixture
def car(ma, monkeypatch):  # noqa: F811
    """His phone plays 50 songs. `deaf`: it says yes and does nothing."""
    q = ma.add(PQ, "My Phone", 50, "playing"); ma.deaf = False; o = ma.ask; monkeypatch.setattr(media, "_paused", None)
    def ask(c, timeout=4, **a):
        k = c.split("/")[1]
        if k not in ("pause", "play", "stop", "next", "previous") or ma.down: return o(c, timeout, **a)
        ma.told.append((c, a)); q_ = ma.q[a["queue_id"]]
        if ma.fails: raise OSError(ma.fails)
        if ma.deaf: return None
        if k in ("next", "previous"): q_.update(current_index=q_["current_index"] + (1 if k == "next" else -1), elapsed_time=0)
        else: q_.update(state={"pause": "paused", "play": "playing", "stop": "idle"}[k])
        q_["elapsed_time_last_updated"] = time.time()
    monkeypatch.setattr(maqueues, "ask", ask); ma.phone_q = q
    return ma


def say(text, **k): return media.execute(media.classify(text), device="omi-phone", **k)


@pytest.mark.parametrize("ha", [None, "unavailable"])
@pytest.mark.parametrize("text,cmd,says", [("Pause my music.", "pause", "Paused."), ("Skip this song", "next", "Skipped."), ("previous song", "previous", "Going back."), ("Stop the music", "stop", "Stopped.")])
def test_it_reaches_the_phone(house, car, ha, text, cmd, says):  # noqa: F811
    car.phone(ha) if ha else None; r = say(text); assert r["ok"] and r["spoken"] == says and r["entity"] == PHONE and car.told == [(f"player_queues/{cmd}", {"queue_id": PQ})] and house.calls == []


def test_pause_and_resume(house, car):  # noqa: F811
    assert say("pause my music")["ok"] and car.phone_q["state"] == "paused"; r = say("resume my music"); assert r["ok"] and r["spoken"] == "Playing." and car.phone_q["state"] == "playing" and house.calls == []
    assert say("resume my music")["spoken"] == "It's already playing." and len(car.told) == 2


def test_shown_by_home_assistant_it_goes_there(house, car):  # noqa: F811
    car.phone("playing"); r = say("pause my music"); assert r["ok"] and car.told == [] and house.did() == [(PHONE, "media_pause")]


def test_what_home_assistant_shows_as_playing_comes_first(house, car):  # noqa: F811
    house.s[LOFT]["state"] = "playing"; assert say("pause my music")["entity"] == LOFT and car.told == []


@pytest.mark.parametrize("ago,who", [(60, PHONE), (3000, SP)])
def test_resume_takes_what_stopped_last(house, car, monkeypatch, ago, who):  # noqa: F811
    car.phone_q.update(state="paused", elapsed_time_last_updated=time.time() - ago); car.spotify("paused"); g = house.get
    monkeypatch.setattr(house, "get", lambda e: {**g(e), "last_changed": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 600))} if e in house.s else None)
    assert say("resume my music")["entity"] == who


def test_an_old_queue_is_not_started(house, car):  # noqa: F811
    car.phone_q.update(state="idle", elapsed_time_last_updated=time.time() - 9 * 3600); assert say("resume my music")["spoken"] == "Nothing's playing." and car.told == []


def test_the_phone_has_gone(house, car):  # noqa: F811
    car.phone_q.update(state="paused", available=False); r = say("resume my music"); assert not r["ok"] and "isn't connected" in r["spoken"] and car.told == []
    assert say("pause my music")["spoken"] == "Nothing's playing."


@pytest.mark.parametrize("there", [True, False])
def test_resume_in_the_loft(house, car, there):  # noqa: F811
    """The phone is still there: it goes on there. Gone: the loft fetches the queue, which is a move."""
    car.phone_q.update(state="paused", available=there); assert media.to_resume("resume my music") is there and not media.to_resume("play some music")


@pytest.mark.parametrize("text,says", [("pause my music", "still shows as playing"), ("skip this song", "same song")])
def test_it_is_only_said_once_it_happened(house, car, monkeypatch, text, says):  # noqa: F811
    car.deaf = True; o = maqueues.took; monkeypatch.setattr(maqueues, "took", lambda b, s: o(b, s, 0.2)); r = say(text); assert not r["ok"] and r["sent"] and says in r["spoken"]


def test_it_fails(house, car):  # noqa: F811
    car.fails = "HTTP 500"; r = say("pause my music"); assert not r["ok"] and r["spoken"] == "Couldn't reach your phone."


def test_music_assistant_is_down_or_not_set_up(house, car, monkeypatch):  # noqa: F811
    car.down = True; assert say("pause my music")["spoken"] == "Nothing's playing."; monkeypatch.delenv("OMI_MA_TOKEN"); assert say("pause my music")["spoken"] == "Nothing's playing."


def test_louder_is_never_for_the_phone(house, car):  # noqa: F811
    assert say("louder")["spoken"] == "Nothing's playing." and car.told == []


def test_the_agents_own_call(house, car):  # noqa: F811
    """house__ha_call media_pause on media_player.my_phone, which Home Assistant can't reach."""
    car.phone("unavailable"); r = haact.call("media_player", "media_pause", {}, entities=[PHONE], device="omi-phone"); assert r["ok"] and car.told == [("player_queues/pause", {"queue_id": PQ})] and house.calls == []


def test_two_players_at_once_stay_with_home_assistant(house, car):  # noqa: F811
    haact.call("media_player", "media_pause", {}, entities=[PHONE, LOFT], device="omi-phone"); assert car.told == []
