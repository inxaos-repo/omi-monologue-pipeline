"""His last turn of the knob always wins (review of 2026-12-26: turned during an answer, then a new question, and it ended at the old level or at one of Bob's). The
stand-in is the pair of test_stuck_receiver.py, with the time the real call takes to come back after the player's put-back."""
import os
import queue
import threading
import time

import pytest

import test_stuck_receiver as T
from omi_pipeline import duck, volumes
from test_stuck_receiver import MA, OMI, RX, answer, env, make, until, wake  # noqa: F401

VOICE = {48: 51, 57: 60}


class Slow(T.Pair):
    def call(self, domain, svc, data, target):
        r = super().call(domain, svc, data, target)
        if svc == "play_announcement": time.sleep(1.0)
        return r


@pytest.fixture
def slow(make, monkeypatch):  # noqa: F811
    monkeypatch.setattr(T, "Pair", Slow); return make


def turn(p, his):
    for n in his: p.steps(n); time.sleep(0.03)


def right(p, orig, his):
    """As he left it; or, turned while Bob spoke at his own level, the music moved by as much."""
    return min(abs(p.n - his[-1]), abs(p.n - (orig + his[-1] - VOICE[orig]))) <= 1


ASKS = {"clip": 0.1, "after back": 0.8}


CASES = [(orig, lag, his, at, asks, second) for orig in (48, 57) for lag in (0.0, 0.4) for his in ([41], [11], [50, 48, 45, 41])
         for at, asks in [("clip", "none"), ("clip", "clip"), ("clip", "after back"), ("end", "after"), ("after back", "none"), ("after back", "clip"), ("after back", "after back"),
                          ("question", "clip"), ("question", "after back"), ("question", "after")] for second in ("ends", "answered") if (asks, second) != ("none", "answered")]


@pytest.mark.parametrize("orig,lag,his,at,asks,second", CASES if os.environ.get("OMI_TEST_ALL") else CASES[::7])
def test_whenever_he_turns_it_and_asks(slow, orig, lag, his, at, asks, second):
    p = slow(orig); p.clip = 0.8; wake(); p.lag = lag; ts = []

    def later(s, f, *a): t = threading.Timer(s, f, a); ts.append(t); t.start()

    def during():
        if at != "question": later({"clip": 0.02, "end": 0.36, "after back": 0.6}[at], turn, p, his)
        if asks in ASKS: later(ASKS[asks], wake, OMI)
        if at == "question" and asks in ASKS: later(ASKS[asks] + 0.15 + lag, turn, p, his)
    p.during = during; answer(p).join(6); p.during = None
    if asks == "after":
        time.sleep(0.05); wake(OMI)
        if at == "question": time.sleep(0.2 + lag); turn(p, his)
    for t in ts: t.join(5)
    time.sleep(0.3 + lag)
    if asks != "none":
        assert p.n <= max(30, his[-1])  # the music is down while he talks, or where he has put it
        if second == "answered": answer(p, "Two.", dev=OMI).join(6)
        else: duck.on_turn_end(OMI)
    time.sleep(1.1 + 2 * lag); assert right(p, orig, his), p.hist; assert until(lambda: volumes.last(RX) == pytest.approx(p.n / 80, abs=0.001)) and not duck._dips and not duck._owed


@pytest.mark.parametrize("k", range(64) if os.environ.get("OMI_TEST_ALL") else range(2, 64, 7))
@pytest.mark.parametrize("close", [True, False])
def test_he_is_still_turning_when_the_answer_ends(slow, k, close):
    """The end of the clip or of the call falls between two of his clicks: the last one counts, not the one before (45 instead of 41)."""
    p = slow(57); p.clip = 0.8; wake(); ts = []

    def later(s, f, *a): t = threading.Timer(s, f, a); ts.append(t); t.start()

    def during(): later(1.32 + k * 0.0016 if close else 0.35 + (k % 32) * 0.04, turn, p, [50, 48, 45, 41]); later(0.8 if k < 32 else 1.0 + (k % 32) * 0.02, wake, OMI)
    p.during = during; answer(p).join(6); p.during = None
    for t in ts: t.join(5)
    time.sleep(0.3); duck.on_turn_end(OMI); time.sleep(1.1); assert right(p, 57, [41]), p.hist


def test_the_net_of_the_answer_before(slow):
    """Without any delay: he asks right after an answer, turns it down while he talks, and nothing is said. 41 became 57 when the net of that answer closed."""
    p = slow(57); wake(); answer(p).join(5); assert until(lambda: p.n == 57); wake(OMI); time.sleep(0.1); p.steps(41); duck.on_turn_end(OMI); time.sleep(1.5); assert p.n == 41


def test_his_turn_and_our_restore_cross(slow):
    """No answer at all: he turns it just as the turn ends, and we hear of it after ours went out."""
    p = slow(57); wake(); time.sleep(0.1); p.lag = 0.4; p.steps(20); duck.on_turn_end(T.PINE); time.sleep(1.5); assert p.n == 20


def test_a_volume_he_asks_for_beats_a_late_report(slow):
    from omi_pipeline import haact
    p = slow(57); wake(); time.sleep(0.1); p.lag = 0.4; p.steps(20); duck.on_turn_end(T.PINE); time.sleep(0.1)
    haact.call("media_player", "volume_set", {"volume_level": 0.5}, entities=[RX], path="fast"); time.sleep(1.5); assert p.n == 40


def test_our_own_late_reports_are_never_his(slow):
    p = slow(57); p.lag = 0.4; wake(); p.during = lambda: threading.Timer(0.3, wake, (OMI,)).start(); p.clip = 0.8; answer(p).join(6); time.sleep(0.6); duck.on_turn_end(OMI); time.sleep(1.8); assert p.n == 57


@pytest.mark.parametrize("lag", [0.0, 0.4])
@pytest.mark.parametrize("his", [[50, 40, 30], [50, 40, 31, 30], [50, 48], [30, 20, 30]])
@pytest.mark.parametrize("age", [0, 12])
def test_after_a_restart_also_onto_a_level_of_bobs(make, monkeypatch, lag, his, age):  # noqa: F811
    """The restart is in the middle of an answer. We look only every 2 s and may see just the last click, 30, which is also the dip."""
    monkeypatch.setattr(duck, "AGAIN_S", 0.6); p = make(); wake(); duck.hold_voice(RX, 0.75, 1); duck.before_clip(RX, 0.6); p.set(0.75, "ma"); duck.reset(); monkeypatch.setattr(duck, "_getter", p.get)
    p.lag = lag; assert duck.recover() == 1 and until(lambda: p.n == 57); time.sleep(lag + 0.3)
    if a := duck._after.get(RX): a["end"] -= age
    turn(p, his); time.sleep(1.6 + lag); assert p.n == his[-1], p.hist


@pytest.fixture
def ordered(slow):
    """Late reports in the order in which things happened, as Home Assistant sends them; the pair's own timers can overtake each other under load."""
    pumps = []

    def go(*a):
        p, q = slow(*a), queue.Queue(); pumps.append(q)

        def pump():
            while (x := q.get()) is not None:
                time.sleep(max(0.0, x[0] - time.time())); p.tell(x[1])

        def set_(v, by="bob"):
            p.n = round(v * 80); p.hist.append((by, p.n)); q.put((time.time() + p.lag, p.n)) if p.lag else p.tell(p.n)
        threading.Thread(target=pump, daemon=True).start(); p.set = set_; return p
    yield go
    for q in pumps: q.put(None)


ACROSS = [(gap, cut, n) for gap in (0.03, 0.06, 0.1, 0.15) for cut in (1, 2, 3, 4) for n in range(6 if os.environ.get("OMI_TEST_ALL") else 1)]


@pytest.mark.parametrize("gap,cut,n", ACROSS)
def test_he_turns_on_across_our_restore(ordered, gap, cut, n):
    """A slow turn, and ours goes out after his `cut`-th click. The clicks before it are reported first, then ours: he is further on by then. He was at 11 and got 45."""
    p = ordered(57); wake(); time.sleep(0.1); p.lag = 0.4
    for i, k in enumerate([50, 48, 45, 30, 20, 11]):
        if i == cut: threading.Thread(target=duck.on_turn_end, args=(T.PINE,), daemon=True).start()
        p.steps(k); time.sleep(gap)
    time.sleep(1.8); assert p.n == 11, p.hist


@pytest.mark.parametrize("at", [0.05, 0.15, 0.3, 0.6])
def test_he_turns_it_during_an_answer_and_a_second_one_waits(slow, at):
    """The second answer looked at the level while the first one was being said, and took what it saw for his: 11 became 30 or 48."""
    p = slow(48); p.clip = 1.2; wake(); ts = []

    def later(s, f, *a): t = threading.Timer(s, f, a); ts.append(t); t.start()

    def during(): p.during = None; later(at, turn, p, [30, 11]); later(at + 0.25, wake, OMI); later(at + 0.35, lambda: answer(p, "Two.", dev=OMI))
    p.during = during; answer(p).join(8); [t.join(5) for t in ts]; time.sleep(3.5); assert right(p, 48, [11]), p.hist


@pytest.mark.parametrize("lag", [0.2, 0.4, 0.8])
@pytest.mark.parametrize("pause", [0.2, 0.3, 0.34, 0.38, 0.45, 0.6])
def test_he_pauses_in_the_middle_of_his_turn(ordered, pause, lag):
    """Ours goes out, he goes on, and our correction goes over that: he was at 11 and got 45. The correction can be too late just like the first."""
    p = ordered(57); wake(); time.sleep(0.1); p.lag = lag
    for i, k in enumerate([50, 48, 45]):
        if i == 2: threading.Thread(target=duck.on_turn_end, args=(T.PINE,), daemon=True).start()
        p.steps(k); time.sleep(0.12)
    time.sleep(pause)
    for k in (30, 20, 11): p.steps(k); time.sleep(0.1)
    time.sleep(1.8 + 3 * lag); assert p.n == 11, p.hist


@pytest.mark.parametrize("last", [45, 60])
def test_a_correction_that_nothing_follows_stays(ordered, last):
    p = ordered(57); wake(); time.sleep(0.1); p.lag = 0.4; threading.Thread(target=duck.on_turn_end, args=(T.PINE,), daemon=True).start(); p.steps(last); time.sleep(3.5)
    assert p.n == last and len(p.hist) < 8, p.hist
