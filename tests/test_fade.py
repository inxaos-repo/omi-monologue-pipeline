"""The way down on the receiver as a short fade (Damon, 2026-12-25 18:50: the one jump 58 -> 30 sounds like a dropout). Every step in between is Bob's, and his knob always has the last word. The way up is one step."""
import json
import os
import threading
import time

import pytest

from omi_pipeline import aloud, duck, volumes
from test_room import env  # noqa: F401
from test_stuck_receiver import DAMON, MA, OMI, PINE, RX, answer, make, ma_set, until, wake  # noqa: F401

FADE = {"Loft": {**DAMON["Loft"], "fade": 4, "fade_ms": 30}}
LAGS = [0.0, 0.15, 0.4, 1.6] if os.environ.get("OMI_TEST_ALL") else [0.0, 0.4]  # they wait in real time: all of them take 40 minutes one after the other
REST = 0.02  # a call to Home Assistant takes this long


@pytest.fixture
def p(make, monkeypatch):  # noqa: F811
    x = make(58, FADE); real = x.call; x.t = []

    def call(d, svc, data, target):
        if svc == "volume_set": x.t.append(time.time()); r = real(d, svc, data, target); time.sleep(REST); return r
        return real(d, svc, data, target)
    from omi_pipeline import haact
    monkeypatch.setattr(haact, "_default_call", call); return x


def bob(p):
    return [n for by, n in p.hist if by == "bob"]


def test_down_in_small_steps_up_in_one(p):
    t = time.time(); wake(); assert p.n == 30 and bob(p) == [54, 50, 46, 42, 38, 34, 30]
    assert p.t[0] - t < 0.05 and 0.25 < p.t[-1] - p.t[0] < 0.6  # the first step at once
    p.hist.clear(); duck.on_turn_end(PINE); assert until(lambda: p.n == 58); assert bob(p) == [58]


def test_without_the_setting_it_is_one_step(make):  # noqa: F811
    p = make(58); wake(); duck.on_turn_end(PINE); assert until(lambda: p.n == 58) and bob(p) == [30, 58] and not duck._fades


def test_only_this_receiver():
    assert aloud.fade("media_player.other") is None


@pytest.mark.parametrize("wait", [0.05, 0.2, 0.6])
@pytest.mark.parametrize("lag", LAGS)
def test_a_whole_answer(p, lag, wait):
    """Also one that is ready in the middle of the fade."""
    p.lag = lag; th = threading.Thread(target=wake); th.start(); time.sleep(wait + 0.02); a = answer(p); th.join(); a.join(5); time.sleep(1.5 + 2 * lag)
    assert p.n == 58 and p.said[0][1] == 75 and volumes.last(RX) == pytest.approx(0.725) and not duck._dips and not duck._owed and max(bob(p)) == 58


@pytest.mark.parametrize("lag", LAGS)
def test_questions_right_after_each_other(p, lag):
    p.lag = lag
    for _ in range(3): wake(); time.sleep(0.1); answer(p).join(5); time.sleep(0.05)
    time.sleep(1.5 + 2 * lag); assert p.n == 58 and volumes.last(RX) == pytest.approx(0.725)


@pytest.mark.parametrize("after", [0.03, 0.08, 0.15, 0.3])
@pytest.mark.parametrize("lag", LAGS)
def test_a_second_device_hears_the_same_wake(p, lag, after):
    """Was: it stopped the fade halfway, and the music stayed at 34 to 54."""
    p.lag = lag; th = threading.Thread(target=wake); th.start(); time.sleep(after); wake(OMI); th.join(); assert p.n == 30 and bob(p) == [54, 50, 46, 42, 38, 34, 30]
    duck.on_turn_end(PINE); time.sleep(0.1); assert p.n == 30; duck.on_turn_end(OMI); time.sleep(1.2 + lag); assert p.n == 58


@pytest.mark.parametrize("at", [0.02, 0.12, 0.25])
@pytest.mark.parametrize("lag", LAGS)
def test_the_turn_ends_while_the_music_goes_down(p, lag, at):
    p.lag = lag; th = threading.Thread(target=wake); th.start(); time.sleep(at); duck.restore(PINE); th.join(); time.sleep(1.2 + lag); assert p.n == 58 and not duck._owed and volumes.last(RX) == pytest.approx(0.725)


@pytest.mark.parametrize("lag", [0.0, 0.4, 1.6])
def test_a_step_reported_after_the_dip_is_never_his(p, lag):
    """Home Assistant 1.6 s late: 58 became 44. Now the next question starts from 58 again."""
    p.lag = lag; got = []; real = duck._turned; duck._turned = lambda d, v, late=False: got.append(v) or real(d, v, late)
    try:
        for _ in range(4): wake(); duck.restore(PINE); time.sleep(0.3); assert p.n == 58
        wake(); answer(p).join(5); wake(OMI); duck.on_turn_end(OMI); time.sleep(1.5 + 2 * lag)
    finally: duck._turned = real
    assert got == [] and p.n == 58 and volumes.last(RX) == pytest.approx(0.725)


# --- his knob
DOWN = [(0.0, 29), (0.06, 28), (0.2, 27), (0.4, 26), (0.6, 25), (0.75, 24), (0.94, 23)]  # 18:50:50.15 to 51.09, single steps


@pytest.mark.parametrize("lag", LAGS)
def test_the_recording_of_1850(p, lag):
    """He asked at 58 and turned down 30 -> 23 while he was heard, 0.66 s after the dip."""
    p.lag = lag; wake(); time.sleep(0.2); t = time.time()
    for at, n in DOWN: time.sleep(max(0, t + at - time.time())); p.steps(n)
    time.sleep(lag + 0.3); duck.on_turn_end(PINE); time.sleep(1.5 + lag); assert p.n == 23 and volumes.last(RX) == pytest.approx(23 / 80)


@pytest.mark.parametrize("lag", LAGS)
def test_the_recording_of_1851(p, lag):
    """Afterwards he turned it up again, 24 -> 54 in 3.35 s, with nothing of ours going on."""
    test_the_recording_of_1850(p, lag)
    for n in range(24, 55): p.steps(n); time.sleep(0.02)
    time.sleep(1.2 + lag); assert p.n == 54 and volumes.last(RX) == pytest.approx(54 / 80); wake(); time.sleep(0.5 + lag); assert p.n == 30; duck.on_turn_end(PINE); time.sleep(1.2 + lag); assert p.n == 54


PAIRS = [(52, 20), (20, 52), (41, 65), (65, 41), (20, 21), (47, 45), (36, 33), (70, 10)]  # from 28 to 32 on the way up: #165's known limit, the player seems to be at the dip still


def turns(p, at, his, every):
    def go():
        time.sleep(at)
        for n in his: p.steps(n); time.sleep(every)
    th = threading.Thread(target=go); th.start(); return th


@pytest.mark.parametrize("end", ["turn", "answer"])
@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("at,every", [(0.02, 0.05), (0.1, 0.12)])
@pytest.mark.parametrize("his", PAIRS)
def test_two_turns_on_the_way_down(p, lag, at, every, his, end):
    """The last one counts, whatever we sent in between. Was: 52, then 20 ended at 52."""
    p.lag = lag; th = turns(p, at, his, every); wake(); th.join(); time.sleep(0.8 + 2 * lag); assert p.n <= max(his[-1], 30)  # already while he talks, not only at the end
    if end == "turn": duck.on_turn_end(PINE)
    else: answer(p).join(6)
    time.sleep(1.3 + 2 * lag); assert p.n == his[-1] and volumes.last(RX) == pytest.approx(his[-1] / 80) and not duck._dips and not duck._owed


@pytest.mark.parametrize("lag", [x for x in LAGS if x < 1])  # 1.6 s late the player still seems to be at the dip when we look at it 2 s after the restore: #165's limit too
@pytest.mark.parametrize("at,every", [(0.02, 0.05), (0.1, 0.12)])
@pytest.mark.parametrize("his", PAIRS)
def test_two_turns_on_the_way_up(p, lag, at, every, his):
    p.lag = lag; wake(); time.sleep(0.5 + lag); th = turns(p, at, his, every); duck.restore(PINE); th.join(); time.sleep(1.5 + 2 * lag); assert p.n == his[-1] and volumes.last(RX) == pytest.approx(his[-1] / 80)


@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("at", [0.02, 0.13, 0.23])
@pytest.mark.parametrize("his", [20, 40, 41, 52, 57])
def test_one_turn_on_the_way_down(p, lag, at, his):
    p.lag = lag; th = turns(p, at, [his], 0); wake(); th.join(); time.sleep(0.4 + lag); answer(p).join(6); time.sleep(1.3 + 2 * lag); assert p.n == his and p.said[0][1] == round(min(max(his + 3, 15), 60 if his < 60 else his) / 80 * 100)


@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("his", [(50, 38), (38,), (34, 42)])
def test_turns_that_land_on_a_step_still_to_come(p, lag, his):
    """The order tells: the steps before it still arrive."""
    p.lag = lag; th = turns(p, 0.02, his, 0.05); wake(); th.join(); time.sleep(0.4 + lag); duck.on_turn_end(PINE); time.sleep(1.3 + 2 * lag); assert p.n == his[-1]


@pytest.mark.parametrize("up", [False, True])
@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("clicks", [3, 25])
@pytest.mark.parametrize("sign", [1, -1])
def test_quick_clicks(p, lag, clicks, sign, up):
    """Single steps every 30 ms from wherever the receiver is, starting in the fade: it ends where he let go."""
    if up and lag > 1: pytest.skip("#165's limit too, see above")
    p.lag = lag; end = []
    if up: wake(); time.sleep(0.5 + lag)
    def click():
        time.sleep(0.05)
        for _ in range(clicks): p.steps(max(5, min(75, p.n + sign))); end[:] = [p.n]; time.sleep(0.03)
    th = threading.Thread(target=click); th.start(); duck.restore(PINE) if up else wake(); th.join(); time.sleep(0.4 + lag)
    if not up: duck.on_turn_end(PINE)
    time.sleep(1.3 + 2 * lag); assert p.n == end[0] and volumes.last(RX) == pytest.approx(end[0] / 80, abs=0.0126)


@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("his", [20, 40, 70])
def test_the_knob_a_second_answer_and_a_fade(p, lag, his):
    """#165's last fault must not come back."""
    p.lag = lag; p.clip = 0.6 + 2 * lag; wake(); time.sleep(0.2 + lag); p.steps(his); time.sleep(lag + 0.05); a = answer(p); assert until(lambda: p.saying); time.sleep(lag + 0.1); b = answer(p, "Two."); wake(OMI)
    a.join(8); b.join(8); time.sleep(0.3 + lag); duck.on_turn_end(OMI); time.sleep(1.6 + 2 * lag); assert p.n == his and volumes.last(RX) == pytest.approx(his / 80)


# --- the rest
def test_a_volume_command_in_the_fade_has_the_last_word(p):
    from omi_pipeline import haact
    th = threading.Thread(target=wake); th.start(); time.sleep(0.1); haact.call("media_player", "volume_set", {"volume_level": 0.5}, entities=[RX], path="fast"); th.join(); time.sleep(1.2); assert p.n == 40 and p.hist[-1] == ("bob", 40)


def test_a_slow_home_assistant_gets_the_rest_in_one(p, monkeypatch):
    monkeypatch.setattr("test_fade.REST", 0.3); wake(); assert p.n == 30 and len(bob(p)) <= 4


@pytest.mark.parametrize("at", [0.02, 0.12, 0.22])
def test_a_restart_in_the_middle_of_a_fade(p, monkeypatch, at):
    """The process is gone: no step after that, and nothing in memory."""
    th = threading.Thread(target=wake); th.start(); time.sleep(at); saved = duck._file().read_text(); assert json.loads(saved)[RX]["orig"] == 0.725; duck._cut(RX); th.join(); duck.reset(); duck._file().write_text(saved)
    monkeypatch.setattr(duck, "_getter", p.get); assert 30 < p.n < 58; duck.recover(); time.sleep(1); assert p.n == 58


def test_a_step_that_fails(p, monkeypatch):
    monkeypatch.setattr(duck, "RETRY_S", (0.1,) * 5); real, n = duck._set, [0]
    def flaky(*a): n[0] += 1; return False if n[0] in (3, 4) else real(*a)
    monkeypatch.setattr(duck, "_set", flaky); wake(); assert until(lambda: p.n == 58 and not duck._owed)


@pytest.mark.parametrize("lag", LAGS[:3])
@pytest.mark.parametrize("his", [None, 20])
def test_the_late_dip_of_a_long_answer_fades_too(p, monkeypatch, lag, his):
    """The music is up while it is rendered, goes down in steps when the clip is ready, and his knob in the middle of that counts."""
    p.lag = lag; monkeypatch.setattr(aloud, "ready", lambda *a: time.sleep(0.4 + lag) or p.hist.clear() or True); wake(); a = answer(p, "This is a long answer. " * 12)
    if his: assert until(lambda: p.hist == [] or bob(p)[-1:] == [58], 4); time.sleep(0.5 + lag); th = turns(p, 0.0, [his], 0); th.join()
    a.join(8); time.sleep(1.5 + 2 * lag); assert p.n == (his or 58) and volumes.last(RX) == pytest.approx((his or 58) / 80)
    if not his: assert bob(p)[:7] == [54, 50, 46, 42, 38, 34, 30]


def over_his(monkeypatch, p, his, call=4):
    """His turn just before a step of ours reaches the receiver: ours goes over it."""
    from omi_pipeline import haact
    real, n = haact._default_call, [0]
    def after_him(d, s, data, t):
        n[0] += s == "volume_set"
        if n[0] == call: p.steps(his)
        return real(d, s, data, t)
    monkeypatch.setattr(haact, "_default_call", after_him)


@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("his", [20, 33, 41])
def test_turned_down_and_our_step_went_over_it(p, monkeypatch, lag, his):
    """He sets 20 and 42 of ours comes after it. Was: 42 as long as he talks."""
    p.lag = lag; over_his(monkeypatch, p, his); wake(); assert p.n == 42 or lag; time.sleep(0.6 + 2 * lag); assert p.n <= his; time.sleep(0.4); assert p.n <= his
    duck.on_turn_end(PINE); time.sleep(1.2 + lag); assert p.n == his and volumes.last(RX) == pytest.approx(his / 80)


@pytest.mark.parametrize("his", [45, 57, 70])
def test_turned_up_it_stays_down_until_he_has_finished(p, his):
    """Never up while he talks."""
    th = turns(p, 0.13, [his], 0); wake(); th.join(); low = p.n; time.sleep(1); assert p.n in (low, his) and max(n for by, n in p.hist[-3:] if by == "bob") <= 58; duck.on_turn_end(PINE); time.sleep(1.2); assert p.n == his


def test_he_turns_on_while_it_goes_down_to_his_level(p, monkeypatch):
    over_his(monkeypatch, p, 20); real, n = duck._set, []
    def slow(e, l, d, why):
        if why == "his knob" and not n: n.append(1); p.steps(12)
        return real(e, l, d, why)
    monkeypatch.setattr(duck, "_set", slow); wake(); time.sleep(1.6); assert n and p.n == 12; duck.on_turn_end(PINE); time.sleep(1.2); assert p.n == 12


@pytest.mark.parametrize("call", [1, 2, 4, 7])
@pytest.mark.parametrize("his", [57, 20, 41])
def test_a_turn_while_a_step_of_ours_is_under_way(p, monkeypatch, call, his):
    """Reported before our call has come back: the 20 ms that made two tests fail now and then."""
    from omi_pipeline import haact
    real, n = haact._default_call, [0]
    def inside(d, s, data, t):
        r = real(d, s, data, t); n[0] += s == "volume_set"
        if n[0] == call: n[0] += 100; p.steps(his); time.sleep(0.02)
        return r
    monkeypatch.setattr(haact, "_default_call", inside); wake(); time.sleep(1); duck.on_turn_end(PINE); time.sleep(1.2); assert p.n == his
    wake(); time.sleep(0.5); duck.restore(PINE); time.sleep(1); assert p.n == his and volumes.last(RX) == pytest.approx(his / 80)


@pytest.mark.parametrize("his", [(36, 34), (20,), (65, 41)])
def test_turns_while_the_restore_is_under_way(p, monkeypatch, his):
    from omi_pipeline import haact
    real = haact._default_call; wake(); time.sleep(0.5)
    def inside(*a):
        r = real(*a); [p.steps(x) or time.sleep(0.01) for x in his]; return r
    monkeypatch.setattr(haact, "_default_call", inside); duck.restore(PINE); monkeypatch.setattr(haact, "_default_call", real); time.sleep(1.2); assert p.n == his[-1]
    wake(); time.sleep(0.5); duck.restore(PINE); time.sleep(1); assert p.n == his[-1]
