"""A room speaker that hangs in "listening" (review of 2026-12-26): the music in the Loft came back after 180 s, and the answer to the phone's request after 30 s there
and 13 s in the living room. He is given 5 s after his request (0.5 here) for more words, no longer; and a speaker that really listens again is waited for."""
import threading
import time

import pytest

from omi_pipeline import aloud, duck, ledger, responder, room, speak, turns, where
from test_paused_there import HIS, OMI, PE, PINE, RX, done, h, queued, until  # noqa: F401
from test_room import env, srv  # noqa: F401

Q, A = "What does the plan for the workshop cost?", "It costs 90 dollars."


@pytest.fixture
def k(h, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OMI_ROOM_TAKES_S", "0.5"); h.was = {}

    def sat(dev, state):
        e = "assist_satellite." + ("p" if dev == PINE else "l")
        room.on_satellite({"entity_id": e, "new_state": {"entity_id": e, "state": state}, "old_state": {"entity_id": e, "state": h.was.get(dev, "idle")}}); h.was[dev] = state
    h.sat = sat; yield h


class Agent:
    name = "slow"

    def __init__(self, secs): self.secs = secs

    def answer(self, *a, **kw): time.sleep(self.secs); return A


def ask(k, dev, secs):
    """The speaker woke with the phone and never stops listening. -> the phone's request, and when it was complete"""
    k.sat(dev, "listening"); room._ear[dev]["t"] -= 1.5; room._sat[dev] = ("listening", room._ear[dev]["t"]); n = time.time(); ledger.admit("omi-wake", OMI, Q, key="p", ts=n, heard=n - 1.5, woke=n - 1.5)
    w = {"question": Q, "chunk": None, "detected_at": n, "wake_ms": int((n - 1.5) * 1000), "context": "", "endpoint_reason": "eou", "_lkey": "p"}
    t = threading.Thread(target=responder.handle, args=(OMI, w, Agent(secs)), daemon=True); t.start(); return n


@pytest.mark.parametrize("secs,most", [(0.1, 0.5), (0.9, 0.9)])
def test_the_living_room(k, secs, most):
    """Quick answer: 0.5 s after his request. Slow answer: as soon as it is there."""
    k.music = "paused"; k.push(); t = ask(k, PE, secs); assert until(queued) == [A] and most - 0.1 < time.time() - t < most + 0.4 and k.said == []


@pytest.mark.parametrize("secs,most", [(0.1, 0.5), (0.9, 0.9)])
def test_the_loft(k, secs, most):
    t = ask(k, PINE, secs); assert until(lambda: k.saying) and most - 0.1 < time.time() - t < most + 0.6; assert until(lambda: k.said) == [A] and queued() == []


def test_he_says_hey_bob_again_in_the_loft(k):
    """That is a new request: the answer waits until it is known what he wants."""
    ask(k, PINE, 0.3); time.sleep(0.2); k.sat(PINE, "idle"); k.sat(PINE, "listening"); time.sleep(1.2); assert k.said == [] and not k.saying; k.sat(PINE, "idle"); assert until(lambda: k.said) == [A]


def test_its_words_come_after_all(k):
    """It stops listening within the 5 s: its turn takes the phone's answer, as before."""
    k.music = "paused"; k.push(); ask(k, PE, 0.1); time.sleep(0.3); k.sat(PE, "processing"); r = room.run(PE, Q, wait=2); assert r["text"] == A and queued() == []


def test_no_longer_than_it_can_listen(k, monkeypatch):
    n = time.time(); monkeypatch.setitem(room._sat, PINE, ("listening", n - 10)); assert room.hearing() == [PINE]
    monkeypatch.setitem(room._sat, PINE, ("listening", n - 17)); assert room.hearing() == []; monkeypatch.setitem(room._sat, PINE, ("processing", n - 20)); assert room.hearing() == [PINE]
    monkeypatch.setitem(room._sat, PINE, ("listening", n - 4)); assert room.hearing(n - 0.2) == [PINE] and room.hearing(n - 1) == [] and room.hearing(n - 5) == [PINE]


@pytest.mark.parametrize("ago,busy", [(5, True), (17, False)])
def test_the_dip_of_a_stuck_speaker(k, monkeypatch, ago, busy):
    """180 s became as long as it can listen."""
    monkeypatch.setattr(duck, "_get", lambda e: {"entity_id": e, "state": "listening", "attributes": {}}); monkeypatch.setitem(room._ear, PINE, {"t": time.time() - ago, "end": None}); assert bool(duck._talking(PINE)) is busy
