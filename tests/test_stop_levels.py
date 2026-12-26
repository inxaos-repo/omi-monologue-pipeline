"""Every level he may have, 4 to 58 of 80, comes back exactly after "Hey Bob" has stopped an answer. The pair of test_stuck_receiver.py, with late reports for every
second case (review of 2026-12-26: the level "stopped" was taken for his)."""
import os
import time

import pytest

from omi_pipeline import duck, volumes
from test_stuck_receiver import OMI, RX, answer, env, make, until, wake  # noqa: F401


THEN = ["a waiting answer", "a new answer", "nothing"]
CASES = [(n, then) for n in range(4, 59) for i, then in enumerate(THEN) if os.environ.get("OMI_TEST_ALL") or n % 3 == i]  # every level; every combination only on request


@pytest.mark.parametrize("n,then", CASES)
def test_his_level_comes_back(make, n, then):  # noqa: F811
    p = make(n); wake(); p.clip = 0.6; low, key = [], []

    def during():
        p.lag = 0.4 if n % 2 else 0.0
        wake(OMI); assert duck.hush(RX); time.sleep(0.05); low.append(p.n)
        if then == "a waiting answer": key.append(duck.hold_voice(RX, max(15, min(60, n + 3)) / 80))
    p.during = during; answer(p).join(6); p.during = None; assert low and low[0] <= min(n, 30)
    time.sleep(0.1)
    if then == "a waiting answer":
        duck.on_turn_end(OMI); time.sleep(0.3 + p.lag); p.clip = 0.3; voice = max(15, min(60, n + 3)) / 80; duck.before_clip(RX, voice)
        found = p.n; p.set(voice, "ma"); time.sleep(0.3 + p.lag); p.set(found / 80, "ma"); time.sleep(0.05); duck.release_voice(RX, key[0])
    elif then == "a new answer": answer(p, "Two.", dev=OMI).join(6)
    else: duck.on_turn_end(OMI)
    assert until(lambda: p.n == n and not duck._dips, 3 + 2 * p.lag), (p.n, p.hist); time.sleep(0.9 + p.lag); assert p.n == n, p.hist
    assert max([x for who, x in p.hist if who == "bob"] or [0]) <= max(n, 48) and not duck._owed and (volumes.last(RX) is None or abs(volumes.last(RX) * 80 - n) < 0.1)
