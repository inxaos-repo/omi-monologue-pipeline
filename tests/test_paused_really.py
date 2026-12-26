"""Damon, 2026-12-26: "Paused." may come from the speaker or phone that heard him, but only after the music has really stopped. Stand-ins only."""
import threading
import time

import pytest
from test_music_move import DOWN, env, house  # noqa: F401
from test_my_phone import PHONE, PQ, ma  # noqa: F401
from test_room import post, srv  # noqa: F401

from omi_pipeline import duck, haact, media

A, B = "media_player.a", "media_player.b"


@pytest.fixture
def group(house, monkeypatch):  # noqa: F811
    """A group that says "paused" at once; its speakers follow `later`. None: never."""
    house.s[DOWN] = {"entity_id": DOWN, "state": "playing", "attributes": {"group_members": [A, B], "app_id": "music_assistant", "active_queue": "g", "mass_player_type": "group"}}
    for e in (A, B): house.s[e] = {"entity_id": e, "state": "playing", "attributes": {"app_id": "music_assistant", "active_queue": "g"}}
    house.later, house.first, house.quiet = 0.27, 0.0, None; real = house.call
    def stop(es, to):
        for e in es: house.s[e]["state"] = to
        if es != [DOWN]: house.quiet = time.monotonic()
    def call(domain, svc, data, target):
        r = real(domain, svc, data, target)
        if svc in ("media_pause", "media_stop"):
            to = "paused" if svc == "media_pause" else "idle"
            for e in (DOWN, A, B): house.s[e]["state"] = "playing"
            if house.first is not None: threading.Timer(house.first, stop, ([DOWN], to)).start()
            if house.later is not None: threading.Timer(house.later, stop, ([A, B], to)).start()
        return r
    monkeypatch.setattr(haact, "_default_call", call); monkeypatch.setattr(duck, "_getter", house.s.get); monkeypatch.setenv("OMI_PAUSED_WAIT_S", "1.2")
    return house


def say(text, **k): return media.execute(media.classify(text), **{"device": "omi-phone", **k})


@pytest.mark.parametrize("device", ["omi-phone", "voice-pe", "pinevoice", "omi-pendant"])
@pytest.mark.parametrize("text,says", [("pause my music", "Paused."), ("stop the music", "Stopped.")])
def test_only_after_every_speaker_has_stopped(group, device, text, says):
    r = say(text, device=device); assert r["ok"] and r["spoken"] == says and time.monotonic() - group.quiet >= 0.28


@pytest.mark.parametrize("first,later", [(0.0, None), (None, 0.1), (None, None)])
def test_it_goes_on_playing(group, first, later):
    """The group says it, a speaker doesn't; or the other way round."""
    group.first, group.later = first, later; r = say("pause my music"); assert not r["ok"] and r["sent"] and r["spoken"] == media.STILL


def test_a_slow_one_is_waited_for(group): group.first = group.later = 0.9; assert say("pause my music")["spoken"] == "Paused."


def test_it_cannot_be_seen(group, monkeypatch):
    group.later = 0.0; o = haact.state_of; monkeypatch.setattr(haact, "state_of", lambda e: None); monkeypatch.setattr(duck, "_getter", lambda e: None)
    r = say("pause my music"); assert not r["ok"] and r["spoken"] == media.UNSEEN and o


def test_the_live_picture_stood_still(group, monkeypatch):
    monkeypatch.setattr(haact, "state_of", lambda e: {"entity_id": e, "state": "playing", "attributes": {}}); assert say("pause my music")["spoken"] == "Paused."


def test_a_speaker_that_has_gone_does_not_play(group): group.s.pop(B); group.s[DOWN]["attributes"]["group_members"] = [A, B]; o = group.s; o[B] = {"entity_id": B, "state": "unavailable", "attributes": {}}; assert media._silent(DOWN, {**o, DOWN: {**o[DOWN], "state": "paused"}, A: {**o[A], "state": "paused"}}.get) is True


@pytest.mark.parametrize("state,want", [("paused", True), ("playing", False)])
def test_his_phone_that_home_assistant_loses(house, ma, monkeypatch, state, want):  # noqa: F811
    ma.add(PQ, "My Phone", 50, state); ma.phone("unavailable"); monkeypatch.setenv("OMI_PAUSED_WAIT_S", "0.2"); monkeypatch.setattr(duck, "_getter", house.s.get); assert media.stopped([PHONE]) is want


@pytest.mark.parametrize("later,note", [(0.27, None), (None, "STILL SHOWS AS PLAYING")])
def test_the_agent_hears_it_too(group, srv, later, note):  # noqa: F811
    """It says "Paused." as soon as its own call returns."""
    group.later = later; t = time.monotonic(); c, r = post(f"{srv}/v1/ha/call", {"domain": "media_player", "service": "media_pause", "entity_id": [DOWN], "agent": "voice", "device": "omi-phone"})
    assert c == 200 and r["ok"], r
    assert ("note" not in r and time.monotonic() - t >= 0.5) if note is None else note in r["note"] and r["stopped"] is False


def test_skip_and_louder_never_wait(group): t = time.monotonic(); assert say("skip this song")["ok"] and time.monotonic() - t < 0.25


def test_it_stops_before_the_line_is_said(group, monkeypatch):
    """Late lines are checked again right before they go out, and here too every speaker counts."""
    from omi_pipeline import late
    late.reset(); group.later = None; assert say("pause my music")["spoken"] == media.STILL
    group.s[A]["state"] = "paused"; assert late.now(media.STILL) == media.STILL; group.s[B]["state"] = "paused"; assert late.now(media.STILL) == "Paused."; late.reset()


def test_home_assistant_is_gone_right_after_the_pause(group, monkeypatch):
    """The pause went out; an error while looking must not become an error as the answer."""
    def gone(e): raise OSError("gone")
    monkeypatch.setattr(haact, "state_of", gone); monkeypatch.setattr(duck, "_getter", gone); r = say("pause my music"); assert r["sent"] and r["spoken"] == media.UNSEEN


def test_the_last_question_goes_past_the_live_copy(group, monkeypatch):
    asked = []; monkeypatch.setattr(duck, "_getter", None); monkeypatch.setattr(haact, "state_of", lambda e: {"entity_id": e, "state": "playing", "attributes": {}})
    monkeypatch.setattr(media, "_ha", lambda m, p, *a, **k: asked.append(p) or {"state": "paused", "attributes": {}}); assert media.stopped([DOWN]) is True and asked == [f"/api/states/{DOWN}"]
