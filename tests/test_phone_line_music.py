"""The phone's "On it." in the Loft while music plays: it must not touch the music, nor where the answer goes. Over HTTP, as the phone does it: fetch, play, report."""
import json
import threading
import time
import urllib.request

import pytest

from omi_pipeline import duck, ledger, room, speak, where
from test_paused_there import HIS, MA, OMI, PINE, RX, done, h, phone, queued, until  # noqa: F401
from test_room import TOKEN, Gateway, env, post, srv  # noqa: F401

Q, A = "What does the plan for the workshop cost?", "It costs 90 dollars."


def fetch(h, wait=0):
    r = urllib.request.Request(f"{h.url}/v1/speak/next?device={OMI}&wait={wait}", headers={"Authorization": f"Bearer {TOKEN}"})
    with urllib.request.urlopen(r, timeout=5) as x:
        return json.loads(x.read()) if x.status == 200 else None


@pytest.fixture
def p(h, monkeypatch):  # noqa: F811
    for k, v in {"OMI_ANSWER_BACKEND": "openclaw", "OMI_ANSWER_ACK_S": "0.1", "OMI_VOLUME_OF": json.dumps({MA: RX})}.items(): monkeypatch.setenv(k, v)
    h.levels = []; push = h.push
    h.push = lambda: ((h.levels.append(round(h.v, 4)) if not h.levels or h.levels[-1] != round(h.v, 4) else None), push())[1]
    monkeypatch.setattr(speak, "_render", lambda i: None); yield h


def scene(h, monkeypatch, line, turn_ends=False):
    """The room speaker and the phone heard him; the phone was first. -> what the phone was given"""
    Gateway(monkeypatch, say=A, delay=0.9, base=h.url); now = time.time(); given = []
    if not line: monkeypatch.setattr(speak, "_when_it_stopped", lambda *a: None)
    room._woke[PINE] = now - 1.5; where.note(PINE, "wake", t=now - 1.5); room._ear[PINE] = {"t": now - 1.5, "end": None}
    duck.on_wake(PINE, now, room.player(PINE)).join(2); duck.on_wake(OMI, now)
    ledger.admit("omi-wake", OMI, Q, key="p", ts=now, heard=now - 1.5); t = threading.Thread(target=phone, args=(h, Q, None)); t.start()
    time.sleep(0.25); assert queued() == []; room._ear[PINE]["end"] = time.time()
    if turn_ends: room._ear[PINE]["over"] = True; duck.on_turn_end(PINE)
    end = time.time() + 4
    while not h.said and time.time() < end:
        if i := fetch(h):
            given.append(i["text"]); during = h.v; time.sleep(0.15); assert h.v == during
            post(f"{h.url}/v1/speak/played?device={OMI}", {"id": i["id"], "ttfa_ms": 10, "played_ms": 100})
        time.sleep(0.03)
    t.join(5); time.sleep(0.4); duck.on_turn_end(PINE); duck.on_turn_end(OMI); assert until(lambda: done() and h.v == pytest.approx(HIS)), (h.v, h.levels, duck._dips); return given


@pytest.mark.parametrize("turn_ends", [False, True])
def test_the_music_and_the_answer_are_as_without_it(p, monkeypatch, turn_ends):
    seen = []
    for line in (False, True):
        with monkeypatch.context() as m:
            p.levels.clear(); p.said.clear(); p.log.clear(); ledger.reset(); given = scene(p, m, line, turn_ends)
            assert len(given) == int(line) and p.said == [A] and p.v == pytest.approx(HIS) and p.music == "playing" and p.ann == []
            seen.append((list(p.levels), p.log.count("volume_set")))
            with speak._cv: speak._items.clear(); speak._queues.clear()
            room._ear.clear(); time.sleep(0.2)
    assert seen[0] == seen[1], seen
