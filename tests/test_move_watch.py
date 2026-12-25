"""Review of 8dd6a88: Spotify started in the Loft at 90 % after Bob had given up, and a jump 1 s after a good move stayed. Fakes only."""
import threading
import time

import pytest

from omi_pipeline import haact, media, musicmove
from test_music_move import DOWN, K1, K2, LOFT, RX, SP, after, go, house, spotify  # noqa: F401
from test_room import env  # noqa: F401


def watches():
    return [t for t in threading.enumerate() if t.name == "loudness-watch" and t.is_alive()]


def until(ok, s=1.5):
    end = time.monotonic() + s
    while time.monotonic() < end:
        if ok():
            return True
        time.sleep(0.005)
    return ok()


@pytest.fixture
def loft(house, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OMI_MOVE_WATCH_S", "3"); monkeypatch.setenv("OMI_MOVE_WATCH_EVERY_S", "0.01")
    house.vol = lambda: house.s[RX]["attributes"]["volume_level"]
    house.put = lambda v: house.s[RX]["attributes"].__setitem__("volume_level", v)
    house.put(0.4)
    yield house
    getattr(musicmove, "end_watch", lambda: None)()
    assert until(lambda: not watches())


def failed_move(house):  # noqa: F811
    house.dead = {SP}
    r = house.run("move the music to the loft")
    assert not r["ok"] and "wouldn't start" in r["spoken"]
    house.dead = set()


def late_start(house, v=0.9):  # noqa: F811
    house.s[SP]["state"] = "playing"; house.put(v)


def test_a_late_start_after_a_failure_is_not_loud(loft):
    failed_move(loft)
    time.sleep(0.05); late_start(loft)
    assert until(lambda: loft.vol() == 0.4)
    loft.put(0.76)  # and again
    assert until(lambda: loft.vol() == 0.4)


@pytest.mark.parametrize("svc", ["select_source", "media_play"])
def test_also_when_the_call_itself_failed(loft, svc):
    loft.fail = {svc}
    assert not loft.run("move the music to the loft")["ok"]
    late_start(loft)
    assert until(lambda: loft.vol() == 0.4)


def test_also_when_the_switch_was_not_seen(loft):
    r = loft.run("move the music to the loft", caller=after(loft, "select_source", lambda: spotify(loft, "paused", "Pixel")))
    assert "didn't switch" in r["spoken"]
    late_start(loft)
    assert until(lambda: loft.vol() == 0.4)


def test_also_after_an_unexpected_error(loft):
    def sleep(s):
        if loft.did("media_play"):
            raise RuntimeError("boom")
    r = musicmove.execute(go("move the music to the loft"), device="omi-phone", get_state=loft.get, sleep=sleep)
    assert r["spoken"] == "Couldn't move the music."
    late_start(loft)
    assert until(lambda: loft.vol() == 0.4)


def test_a_late_jump_after_a_good_move(loft):
    assert loft.run("move the music to the loft")["ok"]
    time.sleep(0.05); loft.put(0.76)
    assert until(lambda: loft.vol() == 0.4)


def test_it_does_not_fight_the_moves_own_last_step_and_never_raises(loft):
    loft.put(0.7); loft.loud = {RX: 0.2}
    assert loft.run("move the music to the loft")["ok"] and loft.vol() == 0.7  # back to its own level
    n = len(loft.calls); time.sleep(0.15)
    assert loft.vol() == 0.7 and len(loft.calls) == n
    loft.put(0.1); time.sleep(0.1)
    assert loft.vol() == 0.1 and len(loft.calls) == n
    loft.put(0.95)
    assert until(lambda: loft.vol() == 0.7)


def test_its_own_level_is_the_ceiling_also_above_the_usual_one(loft):
    loft.put(0.79)
    assert loft.run("move the music to the loft")["ok"] and loft.vol() == 0.79  # 2026-12-25: it came back at 0.71
    loft.put(0.9)
    assert until(lambda: loft.vol() == 0.79)


@pytest.mark.parametrize("who", ["quick", "agent", "main"])
def test_a_volume_command_ends_it(loft, who):
    assert loft.run("move the music to the loft")["ok"] and watches()
    if who == "quick":
        r = media.execute({"cmd": "volume_set", "level": 50}, device="omi-phone", volume_player=RX)
    else:
        r = haact.call("media_player", "volume_set", {"volume_level": 0.5}, entities=[RX], device="omi-phone", agent="main" if who == "main" else "voice")
    assert r["ok"] and loft.vol() == 0.5 and until(lambda: not watches(), 0.5)
    loft.put(0.6); time.sleep(0.1)
    assert loft.vol() == 0.6


def test_louder_counts_from_the_right_level_not_from_the_jump(loft, monkeypatch):
    monkeypatch.setenv("OMI_MOVE_WATCH_EVERY_S", "2")
    failed_move(loft); late_start(loft)
    r = media.execute({"cmd": "volume_up"}, device="omi-phone", volume_player=RX)
    assert r["ok"] and loft.vol() == 0.45


@pytest.mark.parametrize("cmd", ["pause", "next", "previous", "play", "stop", "mute"])
def test_pause_and_skip_do_not_end_it(loft, cmd):
    assert loft.run("move the music to the loft")["ok"]
    media.execute({"cmd": cmd}, device="omi-phone", volume_player=RX)
    haact.call("media_player", "media_pause", {}, entities=[SP], device="omi-phone")
    time.sleep(0.05); late_start(loft)
    assert until(lambda: loft.vol() == 0.4) and len(watches()) == 1


def test_a_new_move_replaces_it(loft):
    for _ in range(4):
        spotify(loft, "paused", "Pixel")
        assert loft.run("move the music to the loft")["ok"]
    assert until(lambda: len(watches()) == 1)
    spotify(loft, "paused", "Pixel")
    assert loft.run("move the music to downstairs")["ok"] and until(lambda: len(watches()) == 1)
    loft.put(0.9); loft.s[K1]["attributes"]["volume_level"] = 1.0  # now the new place is watched, the Loft no longer
    assert until(lambda: loft.s[K1]["attributes"]["volume_level"] == 0.63) and loft.vol() == 0.9


def test_a_new_move_does_not_take_a_jump_for_the_level_before(loft, monkeypatch):
    monkeypatch.setenv("OMI_MOVE_WATCH_EVERY_S", "2")
    failed_move(loft); late_start(loft); spotify(loft, "paused", "Pixel")
    assert loft.run("move the music to the loft")["ok"] and loft.vol() == 0.4


def test_it_survives_a_failed_read_and_a_failed_call(loft, monkeypatch):
    bad = {"n": 0}
    low = musicmove._Levels.lower

    def get(e):
        if bad["n"] > 0:
            bad["n"] -= 1
            raise OSError("no answer")
        return loft.get(e)
    r = musicmove.execute(go("move the music to the loft"), device="omi-phone", get_state=get, sleep=lambda s: None)
    assert r["ok"]
    bad["n"] = 3; time.sleep(0.1); loft.put(0.9)
    assert until(lambda: loft.vol() == 0.4)

    def once(self):
        monkeypatch.setattr(musicmove._Levels, "lower", low)
        raise RuntimeError("boom")
    monkeypatch.setattr(musicmove._Levels, "lower", once); time.sleep(0.1); loft.fail = {"volume_set"}; loft.put(0.9); time.sleep(0.05); loft.fail = set()
    assert until(lambda: loft.vol() == 0.4)


def test_it_ends_by_itself_and_does_not_hold_up_the_answer(loft, monkeypatch):
    monkeypatch.setenv("OMI_MOVE_WATCH_S", "0.3")
    t = time.monotonic()
    assert loft.run("move the music to the loft")["ok"] and time.monotonic() - t < 0.25 and watches()
    assert until(lambda: not watches())
    loft.put(0.9); time.sleep(0.05)
    assert loft.vol() == 0.9


def test_as_shipped_it_looks_twice_a_second_for_30_seconds(loft, monkeypatch):
    monkeypatch.delenv("OMI_MOVE_WATCH_S"); monkeypatch.delenv("OMI_MOVE_WATCH_EVERY_S")
    now, waits = [0.0], []

    class Ev(threading.Event):
        def wait(self, s=None):
            waits.append(s); now[0] += s
            return False
    monkeypatch.setattr(musicmove, "time", type("T", (), {"monotonic": staticmethod(lambda: now[0]), "sleep": time.sleep, "time": time.time}))
    monkeypatch.setattr(musicmove.threading, "Event", Ev)
    monkeypatch.setattr(musicmove.threading, "Thread", lambda target, **k: type("R", (), {"start": lambda self: target()})())
    musicmove._watch(musicmove._Levels([RX], None, loft.get, lambda *a: None))
    assert set(waits) == {0.5} and len(waits) == 60


def test_nothing_that_was_refused_or_not_begun_is_watched(loft, monkeypatch):
    loft.s[SP]["state"] = "playing"; loft.s[SP]["attributes"]["source"] = "Onkyo TX-NR686 ED2853"
    assert loft.run("move the music to the loft")["already"] and not watches()
    spotify(loft, "paused", "Pixel")
    monkeypatch.setenv("OMI_ROOM_SPEAKERS", '{"pinevoice": {"satellite": "assist_satellite.p", "name": "Loft"}}'); monkeypatch.setenv("OMI_ONE_BRAIN", "")
    r = musicmove.execute(go("move the music to downstairs"), device="pinevoice", get_state=loft.get, sleep=lambda s: None)
    assert r["gated"] and not watches()


# --- a command between "move it" and the first sound
def run_with(house, at, do):  # noqa: F811
    """The move, with `do` happening `at` seconds after it began."""
    t, done = [0.0], []

    def sleep(s):
        t[0] += s
        if t[0] >= at and not done:
            done.append(1); do()

    def get(e):  # Spotify shows the new place after 3.2 s, as on 2026-12-24
        s = house.get(e)
        if e == SP and t[0] < 3.2 and s["attributes"].get("source") == "Onkyo TX-NR686 ED2853":
            s["attributes"]["source"] = "Pixel"
        return s
    return musicmove.execute(go("move the music to the loft"), device="omi-phone", get_state=get, sleep=sleep, waits=(2.0, 5.0, 4.0))


def agent(svc, domain="media_player", **data):
    return haact.call(domain, svc, data, entities=[SP], device="omi-phone")


@pytest.mark.parametrize("do,why", [
    (lambda: media.execute({"cmd": "pause"}, device="omi-phone"), "You said pause"), (lambda: media.execute({"cmd": "stop"}, device="omi-phone"), "You said stop"), (lambda: agent("media_pause"), "You said pause"),
    (lambda: media.execute({"cmd": "next"}, device="omi-phone"), "Another music command came in"), (lambda: agent("media_next_track"), "Another music command came in")])
def test_a_pause_3_seconds_into_the_move_stops_it(loft, do, why):
    spotify(loft, "playing", "Pixel")
    r = run_with(loft, 3, do)
    assert not r["ok"] and r["spoken"] == f"{why}, so I didn't start it in the loft." and loft.did("media_play") == []
    assert loft.s[SP]["state"] != "playing" and len(watches()) == 1  # Spotify was already switched, so it is still watched


@pytest.mark.parametrize("do", [lambda: media.execute({"cmd": "volume_set", "level": 40}, device="omi-phone", volume_player=RX), lambda: media.execute({"cmd": "mute"}, device="omi-phone", volume_player=RX), lambda: haact.call("light", "turn_on", {}, entities=["light.x"], device="omi-phone")])
def test_other_commands_do_not_stop_it(loft, do):
    spotify(loft, "playing", "Pixel")
    assert run_with(loft, 3, do)["ok"]


def test_a_pause_before_the_move_does_not_stop_it(loft):
    """"Pause my music ... and move it to the loft"."""
    media.execute({"cmd": "pause"}, device="omi-phone")
    assert loft.run("move the music to the loft")["ok"]


def test_a_newer_move_wins(loft):
    spotify(loft, "playing", "Pixel"); got = []
    r = run_with(loft, 3, lambda: got.append(loft.run("move the music to downstairs")))
    assert got[0]["ok"] and not r["ok"] and r["spoken"].startswith("Another music command") and loft.did("media_play") == []
    assert until(lambda: len(watches()) == 1)
    loft.s[K1]["attributes"]["volume_level"] = 1.0  # and the watch is the newer move's
    assert until(lambda: loft.s[K1]["attributes"]["volume_level"] == 0.63)


def test_a_move_overtaken_after_its_start_does_not_say_the_music_stopped(loft):
    spotify(loft, "playing", "Pixel"); loft.dead = {SP}
    r = run_with(loft, 5.5, lambda: loft.run("move the music to downstairs"))
    assert not r["ok"] and "stopped" not in r["spoken"] and loft.s[DOWN]["state"] == "playing"
