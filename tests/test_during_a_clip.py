"""Pause, play, skip and previous while an answer is being said on Music Assistant's player: it throws them away and reports success (players/helpers.py,
ignored_while_announcing). Never a false "Paused."."""
import threading
import time

import pytest

from omi_pipeline import clips, haact, media

MA, GROUP, OTHER = "media_player.ma", "media_player.group", "media_player.other"


class Real:
    """Like the installed version: these four do nothing during an announcement, and "stop" waits for its end."""
    IGNORED = {"media_pause", "media_play", "media_play_pause", "media_next_track", "media_previous_track"}

    def __init__(self):
        self.state, self.track, self.saying, self.log, self.lost, self.said, self.free = "playing", 1, False, [], [], [], threading.Lock()

    def call(self, domain, svc, data, target):
        self.log.append(svc)
        if svc == "play_announcement":
            with self.free:
                self.saying = True; time.sleep(float(data.get("secs", 0.5))); self.saying = False; self.said.append(data["message"])
            if data.get("late"):
                raise haact.NotKnown("no answer")
        elif svc in self.IGNORED and self.saying:
            self.lost.append(svc)
        elif svc == "media_stop":
            with self.free:
                self.state = "idle"
        elif svc in ("media_pause", "media_play"):
            self.state = "paused" if svc == "media_pause" else "playing"
        elif svc in ("media_next_track", "media_previous_track"):
            self.track += 1 if "next" in svc else -1
        return {}

    def states(self, *a, **k):
        at = {"app_id": "music_assistant", "mass_player_type": "player", "media_title": f"Song {self.track}"}
        return [{"entity_id": MA, "state": self.state, "attributes": at}, {"entity_id": GROUP, "state": "off", "attributes": {"group_members": [MA]}}, {"entity_id": OTHER, "state": "off", "attributes": {}}]

    def talk(self, secs=0.5, text="A long answer.", late=False):
        t = threading.Thread(target=haact.call, args=("music_assistant", "play_announcement", {"message": text, "secs": secs, "late": late}), kwargs={"entities": [MA], "path": "fast"}, daemon=True); t.start()
        end = time.time() + 2
        while not self.saying and time.time() < end:
            time.sleep(0.005)
        return t


@pytest.fixture
def ma(monkeypatch, tmp_path):
    r = Real(); clips.reset(); monkeypatch.setenv("OMI_CLIP_AFTER_S", "0.02"); monkeypatch.setenv("OMI_HASS_URL", "http://ha"); monkeypatch.setenv("OMI_HASS_TOKEN", "t"); monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path)); monkeypatch.setenv("OMI_TELEMETRY_DIR", str(tmp_path))
    monkeypatch.setattr(haact, "_default_call", r.call); monkeypatch.setattr(haact, "states", r.states); monkeypatch.setitem(haact._states_cache, "states", r.states()); media._last = None
    monkeypatch.setattr(haact, "_state_of", lambda e: next((s for s in r.states() if s["entity_id"] == e), None))
    yield r
    clips.reset()


def test_the_stand_in_is_like_the_real_one(ma):
    t = ma.talk(0.2); ma.call("media_player", "media_pause", {}, None); assert ma.state == "playing" and ma.lost == ["media_pause"]; t.join()


@pytest.mark.parametrize("cmd,want", [("pause", ("paused", 1)), ("next", ("playing", 2)), ("previous", ("playing", 0))])
def test_said_during_an_answer_it_happens_after_it_and_is_confirmed_then(ma, cmd, want):
    ma.talk(); t = time.time(); r = media.execute({"cmd": cmd}, room_player=MA); assert r["ok"] and time.time() - t > 0.35 and (ma.state, ma.track) == want and ma.lost == [] and ma.said


def test_play_during_an_answer(ma):
    ma.talk(); ma.state = "paused"; r = media.execute({"cmd": "play"}, room_player=MA); assert r["ok"] and ma.state == "playing" and ma.lost == []


def watch_waits(monkeypatch):
    """What had to wait for a clip. Not told by the clock: a busy machine took 0.109 s for a command that waited for nothing."""
    waits, real = [], clips.wait; monkeypatch.setattr(clips, "wait", lambda *a, **k: waits.append(a) or real(*a, **k)); return waits


def test_without_an_answer_nothing_waits(ma, monkeypatch):
    waits = watch_waits(monkeypatch)
    assert media.execute({"cmd": "pause"}, room_player=MA)["ok"] and ma.state == "paused" and waits == []


def test_stop_goes_out_at_once(ma):
    ma.talk(); r = media.execute({"cmd": "stop"}, room_player=MA); assert r["ok"] and ma.state == "idle" and ma.lost == [] and ma.log.index("media_stop") == 1


def test_the_last_word_counts(ma):
    """"Pause", then "play" while the answer goes on: it plays, and "Paused." is not claimed."""
    ma.talk(0.6); out = []; th = threading.Thread(target=lambda: out.append(media.execute({"cmd": "pause"}, room_player=MA))); th.start(); time.sleep(0.1)
    haact.call("media_player", "media_play", {}, entities=[MA], path="fast"); th.join(3); assert ma.state == "playing" and out[0]["replaced"] and "Paused" not in out[0]["spoken"] and "media_pause" not in ma.log


@pytest.mark.parametrize("later", ["media_stop", "turn_off"])
def test_play_that_waited_does_not_start_after_a_stop(ma, later):
    ma.talk(0.4); r = []; th = threading.Thread(target=lambda: r.append(haact.call("media_player", "media_play", {}, entities=[MA], path="fast"))); th.start(); time.sleep(0.1)
    haact.call("media_player", later, {}, entities=[MA], path="fast"); th.join(3); assert r[0]["replaced"] and "media_play" not in ma.log


def test_two_skips_are_two(ma):
    ma.talk(0.4); th = [threading.Thread(target=haact.call, args=("media_player", "media_next_track"), kwargs={"entities": [MA], "path": "fast"}) for _ in range(2)]
    [t.start() for t in th]; [t.join(3) for t in th]; assert ma.track == 3


def test_a_group_with_that_player_waits_and_another_player_does_not(ma, monkeypatch):
    waits = watch_waits(monkeypatch); ma.talk(0.4); t = time.time(); haact.call("media_player", "media_pause", {}, entities=[OTHER], path="fast"); assert waits == []
    haact.call("media_player", "media_pause", {}, entities=[GROUP], path="fast"); assert len(waits) == 1 and time.time() - t > 0.25


def test_a_tool_gets_an_honest_answer_and_it_still_happens(ma, monkeypatch):
    monkeypatch.setenv("OMI_CLIP_TOOL_WAIT_S", "0.1"); ma.talk(0.5); r = haact.call("media_player", "media_pause", {}, entities=[MA], path="agent", agent="main")
    assert not r["ok"] and r["waiting"] and "don't say it is done" in r["error"] and ma.state == "playing"; time.sleep(0.8); assert ma.state == "paused" and ma.lost == []


def test_no_answer_from_the_player_the_words_decide(ma):
    ma.talk(0.1, text="x" * 9, late=True).join(); c = clips._playing[0]; assert 5 < c["most"] - time.time() < 8


def test_an_announcement_through_play_media(ma):
    assert clips.is_clip("media_player", "play_media", {"announce": True}) and not clips.is_clip("media_player", "play_media", {})


def test_what_waited_goes_before_the_next_clip(ma):
    ma.talk(0.3); th = threading.Thread(target=haact.call, args=("media_player", "media_pause"), kwargs={"entities": [MA], "path": "fast"}); th.start(); time.sleep(0.05); assert clips.let_through(MA) and ma.state == "paused" and not clips.let_through(MA)


def test_a_refused_announcement_holds_nothing_back(ma, monkeypatch):
    def no(*a): raise RuntimeError("no")
    monkeypatch.setattr(haact, "_default_call", no); haact.call("music_assistant", "play_announcement", {"message": "x"}, entities=[MA], path="fast"); assert clips._playing == []


def fire(*cmds, gap=0.08, ent=MA):
    ts = []
    for c in cmds:
        ts.append(threading.Thread(target=haact.call, args=("media_player", c), kwargs={"entities": [ent], "path": "fast"})); ts[-1].start(); time.sleep(gap)
    return ts


@pytest.mark.parametrize("n", range(5))
def test_pause_then_skip_in_that_order(ma, n):
    ma.talk(0.6); [t.join(3) for t in fire("media_pause", "media_next_track", "media_previous_track")]
    assert [x for x in ma.log if x != "play_announcement"] == ["media_pause", "media_next_track", "media_previous_track"] and ma.lost == []


RX = "media_player.rx"


@pytest.mark.parametrize("how", ["named", "elsewhere"])
def test_a_skip_never_switches_the_receiver_on_again(ma, monkeypatch, how):
    from omi_pipeline import duck
    monkeypatch.setenv("OMI_VOLUME_OF", '{"media_player.ma": "media_player.rx"}'); rx = {"entity_id": RX, "state": "on", "attributes": {}}; monkeypatch.setattr(duck, "_getter", lambda e: rx if e == RX else None)
    ma.talk(0.5); t = fire("media_next_track")
    if how == "named": haact.call("media_player", "turn_off", {}, entities=[RX], path="fast")
    else: rx["state"] = "off"  # its own remote, or the button
    t[0].join(3); assert "media_next_track" not in ma.log


def test_a_command_for_the_receiver_itself_does_not_wait(ma, monkeypatch):
    monkeypatch.setenv("OMI_VOLUME_OF", '{"media_player.ma": "media_player.rx"}'); ma.talk(0.5); waits = watch_waits(monkeypatch); haact.call("media_player", "turn_off", {}, entities=[RX], path="fast"); assert waits == []


@pytest.mark.parametrize("ent", [MA, GROUP])
def test_stop_never_waits_for_a_clip(ma, monkeypatch, ent):
    """"Stop" goes out at once, unlike a pause. (Music Assistant itself carries it out only after the clip; the stand-in does the same.)"""
    waits, real = [], clips.wait; monkeypatch.setattr(clips, "wait", lambda *a, **k: waits.append(a) or real(*a, **k)); ma.talk(1.0)
    t = threading.Thread(target=haact.call, args=("media_player", "media_stop", {}), kwargs={"entities": [ent], "path": "fast"}, daemon=True); t.start(); end = time.time() + 0.7
    while "media_stop" not in ma.log and time.time() < end: time.sleep(0.01)
    assert "media_stop" in ma.log and ma.saying and waits == []; t.join(3); assert ma.state == "idle"
