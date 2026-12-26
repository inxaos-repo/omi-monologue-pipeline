"""Damon, 2026-12-26 12:55 and 12:51, Loft: "it gets louder, and then the song changes". A skip is shown at once, but the old song goes on for 1.3 to 2.1 s in the speakers. The music
stays down until then, "Skipped." comes over the quiet music, and his level comes back in small steps. The stand-in is the real pair (test_stuck_receiver)."""
import threading
import time

import pytest

from omi_pipeline import duck, haact, volumes
from test_room import env  # noqa: F401
from test_stuck_receiver import DAMON, MA, OMI, PINE, RX, answer, make, until, wake  # noqa: F401

RISE = {"Loft": {**DAMON["Loft"], "rise": 4, "rise_ms": 40}}
HEARD = 0.8  # the buffer here


@pytest.fixture
def p(make, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OMI_DUCK_AUDIBLE_S", str(HEARD)); x = make(54, RISE); real = x.call; x.t = []
    def call(d, svc, data, target):
        if svc in ("volume_set", "play_announcement"): x.t.append((time.time(), svc, data.get("volume_level", 0) * 80))
        return real(d, svc, data, target)
    monkeypatch.setattr(haact, "_default_call", call); return x


def do(svc="media_next_track"): t = time.time(); assert haact.call("media_player", svc, {}, entities=[MA], path="fast", device=OMI)["ok"]; return t
def louder(p, t): return [round(x - t, 2) for x, s, v in p.t if s == "volume_set" and x >= t and v > 31]
def bob(p): return [n for by, n in p.hist if by == "bob"]
def home(p, n=54, s=6): ok = until(lambda: p.n == n, s); time.sleep(0.5); return ok and p.n == n and not duck._dips and not duck._owed


@pytest.mark.parametrize("svc", ["media_next_track", "media_previous_track", "media_pause", "media_stop"])
@pytest.mark.parametrize("lag", [0.0, 0.3])
def test_it_stays_down_until_the_new_song_is_heard(p, svc, lag):
    """Answered by the phone (12:51)."""
    p.lag = lag; wake(OMI); assert p.n == 30; t = do(svc); duck.on_turn_end(OMI); assert home(p) and louder(p, t)[0] >= HEARD - 0.02


def test_it_comes_back_in_small_steps(p):
    wake(OMI); t = do(); p.hist.clear(); duck.on_turn_end(OMI); assert home(p) and t; assert bob(p) == [34, 38, 42, 46, 50, 54]


def test_skipped_comes_over_the_quiet_music(p):
    """12:55: 30 -> 48 for the clip at once, over the old song. Now nothing of ours goes up before the clip, and after it only in steps."""
    wake(); t = do(); p.hist.clear(); answer(p, "Skipped.").join(6); assert home(p); assert p.said[0][0] == "Skipped." and 48 not in bob(p)[:1] and bob(p) == [34, 38, 42, 46, 50, 54]
    assert louder(p, t)[0] >= HEARD - 0.02


def test_a_long_answer_keeps_its_step(p): wake(); do(); p.hist.clear(); answer(p, "It is a quarter past nine and the sun is shining.").join(6); assert bob(p)[0] == 48 and home(p)


def test_without_a_change_nothing_waits(p): wake(OMI); t = time.time(); duck.on_turn_end(OMI); assert home(p) and louder(p, t)[0] < 0.3


def test_without_the_setting_it_is_one_step(make, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OMI_DUCK_AUDIBLE_S", str(HEARD)); p = make(54); wake(OMI); do(); p.hist.clear(); duck.on_turn_end(OMI); assert home(p) and bob(p) == [54]


def test_he_calls_again_while_it_waits(p):
    wake(OMI); do(); duck.on_turn_end(OMI); time.sleep(0.2); wake(OMI); time.sleep(HEARD); assert p.n == 30; duck.on_turn_end(OMI); assert home(p)


@pytest.mark.parametrize("after", [0.02, 0.1, 0.18])
def test_he_calls_again_on_the_way_up(p, after):
    wake(OMI); do(); duck.on_turn_end(OMI); until(lambda: p.n > 30); time.sleep(after); wake(OMI); time.sleep(0.4); assert p.n == 30; duck.on_turn_end(OMI); assert home(p)


@pytest.mark.parametrize("to", [12, 33, 47, 60])
@pytest.mark.parametrize("lag", [0.0, 0.15])
@pytest.mark.parametrize("after", [0.01, 0.09, 0.17])
def test_his_knob_wins_on_the_way_up(p, to, lag, after):
    p.lag = lag; wake(OMI); do(); duck.on_turn_end(OMI); until(lambda: p.n > 30); time.sleep(after); p.steps(to); time.sleep(2.2 + 2 * lag); assert p.n == to and not duck._owed, p.hist


@pytest.mark.parametrize("to", [12, 60])
def test_his_knob_wins_while_it_waits(p, to): wake(OMI); do(); duck.on_turn_end(OMI); time.sleep(0.3); p.steps(to); time.sleep(HEARD + 1.2); assert p.n == to


def test_a_volume_he_asks_for_on_the_way_up(p):
    wake(OMI); do(); duck.on_turn_end(OMI); until(lambda: p.n > 30); haact.call("media_player", "volume_set", {"volume_level": 20 / 80}, entities=[RX], path="fast", device=OMI); time.sleep(1.2); assert p.n == 20


def test_home_assistant_is_gone_on_the_way_up(p, monkeypatch):
    monkeypatch.setattr(duck, "RETRY_S", (0.2,) * 5); wake(OMI); do(); duck.on_turn_end(OMI); until(lambda: p.n > 30); o = haact._default_call
    def dead(*a): raise OSError("gone")
    haact._default_call = dead; time.sleep(0.5); haact._default_call = o; assert home(p)


def test_the_level_on_the_way_is_never_his(p): wake(OMI); do(); duck.on_turn_end(OMI); assert home(p) and volumes.last(RX) == pytest.approx(54 / 80, abs=0.01)
