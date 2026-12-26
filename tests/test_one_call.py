"""2026-12-26 12:55, Loft: one "Hey Bob, next." skipped two songs. The phone woke at 33.83 and had it at 34.40; the PineVoice woke at 33.42, listened on through Bob's own "Skipped."
from the receiver (37.9 to 39.6) and came with "Skip." at 40.77. The phone's clock was 0.73 s ahead."""
import json
import time

import pytest
from test_quiet_late import h, srv, OMI, PINE, Agent, env, phone, q, tell, until  # noqa: F401

from omi_pipeline import aloud, clock, guests, ledger, room

AHEAD = 0.73


@pytest.fixture
def led(q, monkeypatch):  # noqa: F811
    ledger.reset(); clock.reset(); aloud.said.clear(); yield q
    ledger.reset(); clock.reset(); aloud.said.clear()


def phones_clock(known=True):
    if known: [clock.sent(OMI, time.time() - 60 + i + AHEAD - 0.05, time.time() - 60 + i) for i in range(4)]


def both(first, then, known=True, pine=33.42, phone_=33.83, came=40.77):
    """-> what the ledger says to the second."""
    phones_clock(known); z = time.time() - came
    a = ledger.admit("omi-wake", OMI, first, key=f"p{z}", ts=z + 34.40, heard=clock.ours(OMI, z + phone_ + AHEAD)); assert a["act"]
    return ledger.admit("omi-wake-pe", PINE, then, key=f"r{z}", ts=z + came, woke=z + pine)


@pytest.mark.parametrize("first,then", [("next.", "Skip."), ("Skip this song.", "Next."), ("Pause my music.", "Skip."), ("next.", "See ya."), ("Pause.", "Paused."), ("next.", "Turn off the media request.")])
@pytest.mark.parametrize("pine,known", [(33.42, True), (33.3, True), (32.95, True), (33.42, False)])
def test_one_call_runs_once_whatever_was_understood(led, first, then, pine, known): r = both(first, then, known, pine); assert not r["act"] and r["reason"].startswith("duplicate"), r


@pytest.mark.parametrize("first,then", [("next.", "Skip."), ("Skip.", "Skip."), ("Pause my music.", "Skip.")])
def test_a_second_call_counts(led, first, then): assert both(first, then, pine=36.5)["act"]


def test_before_the_clock_is_known_the_clip_still_counts(led):
    """Right after a restart: the wakes look 1.3 s apart, so the ledger takes two. The second one began to listen before Bob's "Skipped." and heard that."""
    assert both("next.", "Skip.", known=False, pine=33.2)["act"]; clip("Skipped.", 2.9, 1.2); assert aloud.own_words("Loft", "Skip.", time.time() - 7.5, time.time())


def test_two_people_with_guests(led, monkeypatch): monkeypatch.setattr(guests, "on", lambda: True); assert both("next.", "Turn on the big fan.")["act"]


def test_a_second_request_that_the_phone_cut_off(led): assert both("Skip this.", "Skip this and turn on the fan.")["act"]


def clip(text, began, ended): aloud.said.append({"room": "Loft", "text": text, "t0": time.time() - began, "end": time.time() - ended})


@pytest.mark.parametrize("line,heard", [("Skipped.", "Skip."), ("Skipped.", "Skipped"), ("Paused.", "Pause."), ("Paused.", "Paus"), ("Stopped.", "Stop."), ("Playing.", "Play."), ("Going back.", "Go back.")])
def test_his_own_clip_is_no_request(led, line, heard):
    """Also when nothing is known of another device: only the clip."""
    clip(line, 3, 1.2); assert aloud.own_words("Loft", heard, time.time() - 7.3, time.time())


@pytest.mark.parametrize("line,heard,woke", [("Skipped.", "Skip.", 0.8), ("Skipped.", "Skip.", 2.0), ("Paused.", "Play.", 7.3), ("Skipped.", "Skip two songs.", 7.3), ("Skipped.", "Next.", 7.3), ("It is a quarter past nine.", "It.", 7.3), ("Skipped.", "S.", 7.3)])
def test_his_request_stays_his(led, line, heard, woke):
    """Called with a "Hey Bob" of its own, during or after the clip, or other words."""
    clip(line, 3, 1.2); assert not aloud.own_words("Loft", heard, time.time() - woke, time.time())


@pytest.mark.parametrize("words", ["Skip.", "Next.", "Skip this song."])
def test_the_real_route(led, monkeypatch, words):
    """Home Assistant's call for the PineVoice: nothing is done and nothing is said."""
    phones_clock(); now = time.time(); ledger.admit("omi-wake", OMI, "next.", key="p", ts=now - 6.37, heard=clock.ours(OMI, now - 6.94 + AHEAD)); room._woke[PINE] = now - 7.35
    r = room.run(PINE, words, be=Agent(led)); assert r["text"] == "" and not r["continue"] and led.asked == [] and json.dumps(led.ann) == "[]"


@pytest.mark.parametrize("ahead", [0, 0.5, AHEAD, 1.0, 1.5])
@pytest.mark.parametrize("gap", [1.2, 1.5, 2.5])
def test_a_second_call_that_only_the_phone_hears(led, ahead, gap):
    """The PineVoice had "Skip."; he calls again and only the phone hears it. responder.py has taken the phone's lead off already: twice, and the second skip is lost in silence."""
    now = time.time(); t = now - gap - 1
    if ahead: [clock.sent(OMI, now - 60 + i + ahead - 0.05, now - 60 + i) for i in range(4)]
    ledger.admit("omi-wake-pe", PINE, "Skip.", key="r", ts=t, woke=t - 1.5); assert ledger.admit("omi-wake", OMI, "Skip.", key="p", ts=now, heard=clock.ours(OMI, t + gap + ahead))["act"]
