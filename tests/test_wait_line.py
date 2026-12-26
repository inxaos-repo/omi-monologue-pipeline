"""A short line from the small speaker when the answer takes long, and none from the phone for a turn the room has (2026-12-25 21:08:52: 35 s of silence in the Loft;
21:10:02: "Hmm, let me see." from the phone, beside the room's turn). Through HTTP, with the real responder; the agent answers like the live one, through /v1/speak."""
import json
import os
import threading
import time

import pytest

from omi_pipeline import aloud, guests, mode, ownwords, responder, room, speak, where
from test_goes_on import b, PHONE  # noqa: F401
from test_paused_there import HIS, OMI, PE, PINE, done, h, phone, queued, say, spoken, until  # noqa: F401
from test_room import Gateway, env, srv  # noqa: F401

Q, A = "What does the plan for the workshop cost?", "It costs 90 dollars."
LINES = set(room.LOOKING + room.DOING)


def setting(monkeypatch, v):
    c = json.loads(os.environ["OMI_ROOM_VOICE"]); c["Loft"].pop("filler", None)
    if v is not None: c["Loft"]["filler"] = v
    monkeypatch.setenv("OMI_ROOM_VOICE", json.dumps(c))


@pytest.fixture
def f(h, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OMI_ANSWER_BACKEND", "openclaw"); monkeypatch.setenv("OMI_ANSWER_ACK_S", "0.1"); monkeypatch.setenv("OMI_ROOM_WAIT_S", "3"); setting(monkeypatch, 0.4)
    h.agent = lambda text=A, delay=1.0: Gateway(monkeypatch, say=text, delay=delay, base=h.url)
    yield h
    until(lambda: not [t for t in threading.enumerate() if t.name.startswith(("turn-", "room-"))], 8)


def timed(h, text=Q, **k):
    t = time.time(); r = say(h, text, **k); return r, time.time() - t


def test_a_slow_answer_has_one_and_comes_from_the_receiver(f):
    f.agent(); r, s = timed(f); assert r in room.LOOKING and 0.35 < s < 0.8 and f.said == []
    assert until(lambda: f.said) and f.said == [A] and until(done) and f.ann == [] and f.tg == [] and queued() == [] and f.v == pytest.approx(HIS)


def test_it_does_not_hold_up_the_answer(f, monkeypatch):
    def ready(v):
        setting(monkeypatch, v); f.said.clear(); f.agent(delay=0.9); at = []; real = aloud.start
        monkeypatch.setattr(aloud, "start", lambda *a, **k: at.append(time.time()) or real(*a, **k)); t = time.time(); say(f, Q if v else "When does the concert in Portland start?"); assert until(lambda: f.said) and until(done); monkeypatch.setattr(aloud, "start", real); return at[0] - t
    without, with_ = ready(None), ready(0.4); assert abs(with_ - without) < 0.25


def test_a_quick_answer_has_none(f):
    f.agent(delay=0.05); r, _ = timed(f); assert r == "" and until(lambda: f.said) and f.said == [A] and until(done) and f.ann == []


@pytest.mark.parametrize("v", [None, 0, "", "soon", -1])
def test_switched_off_nothing_changes(f, monkeypatch, v):
    setting(monkeypatch, v); f.agent(); r, s = timed(f); assert r == "" and s > 0.9 and until(lambda: f.said) and f.said == [A] and until(done)


def test_only_one_also_when_it_takes_very_long(f, monkeypatch):
    """20 s without an answer had "Still working on it" of its own; and what comes after that is still said."""
    monkeypatch.setenv("OMI_ROOM_WAIT_S", "1"); f.agent(delay=1.8); r, _ = timed(f); assert r in LINES and until(lambda: f.said) and until(done) and f.said == [A] and f.ann == []


def test_not_in_a_room_whose_answer_must_come_back_in_the_turn(f):
    f.agent(delay=0.9); assert say(f, Q, dev=PE) == A and until(done) and f.said == []


def test_without_music_as_before(f):
    f.music = "paused"; f.push(); f.agent(delay=0.9); assert say(f, Q) == A and until(done) and f.said == []


def test_the_music_stops_meanwhile(f):
    f.agent(); r, _ = timed(f); f.music = "paused"; f.push(); assert r in LINES and until(lambda: f.ann) and f.ann == [("assist_satellite.p", A)] and until(done) and f.said == []


@pytest.mark.parametrize("night", [False, True])
def test_a_question_back_is_asked_there(f, monkeypatch, night):
    monkeypatch.setattr("omi_pipeline.outreach.quiet_hours", lambda *a: night); q = "Which plan do you mean?"; f.agent(q); r, _ = timed(f)
    assert r in LINES and until(lambda: f.ann) and f.ann == [("assist_satellite.p", q)] and f.tg == [] and until(done) and room._asked[PINE]["text"] == q


def test_guest_mode_comes_on_meanwhile(f):
    f.agent(); r, _ = timed(f); guests.set_on(True, "telegram"); until(lambda: f.tg); time.sleep(0.4)
    assert r in LINES and f.said == [] and f.ann == [] and [x for x in f.tg if A in x] and not [x for x in f.tg if x.endswith(room.IN_TELEGRAM)]


def test_none_with_guests_or_in_silent_mode(f, monkeypatch):
    f.agent(delay=0.7); monkeypatch.setattr(mode, "speech_allowed", lambda *a: False); assert say(f, Q) not in LINES
    monkeypatch.setattr(mode, "speech_allowed", lambda *a: True); guests.set_on(True, "telegram"); assert say(f, "What does the other plan cost?") not in LINES


def test_the_gateway_fails(f, monkeypatch):
    monkeypatch.setattr(responder.OpenClawAnswer, "answer", lambda *a: (time.sleep(0.8), (_ for _ in ()).throw(OSError("gone")))[1])
    r, _ = timed(f); assert r in LINES and until(lambda: f.said or f.ann) and until(done) and len(f.said + [x for _, x in f.ann]) == 1


def test_a_request_gets_other_words(f):
    f.agent("Done.", 0.8); r, _ = timed(f, "Put the workshop plan on my list for tomorrow."); assert r in room.DOING and until(lambda: f.said) and until(done)


def test_not_for_a_scrap(f):
    f.agent("(nothing)", 0.8); assert say(f, "Cheers.") == "" and until(done) and f.said == []


def test_music_commands_have_none(f):
    assert say(f, "Pause my music.") not in LINES and until(done) and f.music in ("paused", "idle")


def test_he_asks_something_else_meanwhile(f):
    """Two questions, two answers, each once."""
    f.agent(delay=1.2); assert say(f, Q) in LINES; f.agent("Four o'clock.", 0.05); say(f, "When does the concert in Portland start?"); time.sleep(1.4); assert until(done) and sorted(f.said) == ["Four o'clock.", A]


def test_the_phone_does_not_take_it_for_his(f):
    f.agent(); r, _ = timed(f); t = time.time(); assert ownwords.heard(OMI, r, t, t + 2) == "" and until(done)


@pytest.mark.parametrize("line", sorted(LINES))
def test_every_line_is_known_as_bobs(line):
    """"One moment." was too short: after his question it would have looked as if he went on."""
    assert ownwords.rest(line, [line]) == "" and ownwords.rest(f"{Q} {line}", [line]) == Q


# --- the phone is quiet beside the room
def acks(monkeypatch):
    got = []; real = speak._queue
    monkeypatch.setattr(speak, "_queue", lambda i: (got.append((i["source"], i["text"])), real(i))[1]); return got


OFF, LOFT, BOTH, LIVING = None, "The Loft", "Loft, Living room", "living room"


def quiet(monkeypatch, v):
    monkeypatch.delenv("OMI_PHONE_QUIET", raising=False) if v is None else monkeypatch.setenv("OMI_PHONE_QUIET", v)
    monkeypatch.setenv("OMI_ACK_WAIT_S", "0.6")


def beside(f, monkeypatch, v, dev=PINE, listens=False, delay=2.5):
    """The phone was first and its agent is slow. -> the sources and lines the phone gets from then on"""
    from omi_pipeline import ledger
    quiet(monkeypatch, v); f.agent(delay=delay); got = acks(monkeypatch); now = time.time(); where.note(dev, "wake", t=now - 1.5); room._ear[dev] = {"t": now - 1.5, "end": None if listens else now}
    ledger.admit("omi-wake", OMI, Q, key="p", ts=now, heard=now - 1.5, woke=now - 1.5)
    f.th = threading.Thread(target=responder.handle, args=(OMI, {"question": Q, "chunk": None, "detected_at": now, "wake_ms": int((now - 1.5) * 1000), "context": "", "endpoint_reason": "eou", "_lkey": "p"}, None)); f.th.start()
    time.sleep(0.15); return got


def lines(got):
    return [x[1] for x in got if x[0] == "voice-ack"]


def test_quiet_and_the_room_speaker_says_it(f, monkeypatch):
    got = beside(f, monkeypatch, LOFT); assert lines(got) == [] and say(f, Q, ago=1.5) in LINES; time.sleep(1.2); assert lines(got) == [] and until(lambda: f.said) and until(done) and f.said == [A]


@pytest.mark.parametrize("v", [OFF, "", " , ", LIVING, "Kitchen"])
def test_not_set_for_the_loft_the_phone_says_it(f, monkeypatch, v):
    got = beside(f, monkeypatch, v); assert len(lines(got)) == 1


@pytest.mark.parametrize("why", ["no filler", "paused", "off"])
def test_quiet_but_that_speaker_cannot(f, monkeypatch, why):
    """The Loft always has one of the two."""
    if why == "no filler": setting(monkeypatch, None)
    else: f.music = "paused" if why == "paused" else "off"; f.push()
    got = beside(f, monkeypatch, LOFT); assert len(lines(got)) == 1


def test_quiet_and_the_music_stops_before_its_line(f, monkeypatch):
    got = beside(f, monkeypatch, LOFT); assert lines(got) == []; f.music = "paused"; f.push(); assert until(lambda: lines(got), 0.3) and len(lines(got)) == 1


def test_quiet_and_that_speaker_never_says_it(f, monkeypatch):
    """Its words never came, or were only noise: the phone does, 0.4 + 0.6 s after it was due (3 s in the house)."""
    got = beside(f, monkeypatch, LOFT); time.sleep(0.5); assert lines(got) == [] and until(lambda: lines(got), 1.2) and len(lines(got)) == 1


def test_quiet_while_it_still_listens(f, monkeypatch):
    got = beside(f, monkeypatch, LOFT, listens=True); time.sleep(0.2); assert lines(got) == []; room._ear[PINE]["end"] = time.time(); assert say(f, Q, ago=1.5) in LINES; time.sleep(1.2); assert lines(got) == []


def test_quiet_and_the_answer_is_quick(f, monkeypatch):
    got = beside(f, monkeypatch, LOFT, delay=0.3); time.sleep(1.5); assert lines(got) == []


def test_the_living_room_keeps_the_phones(f, monkeypatch):
    got = beside(f, monkeypatch, BOTH, dev=PE); assert len(lines(got)) == 1


@pytest.mark.parametrize("v,ear,when,filler,wanted", [(OFF, PINE, 0.2, 0.4, 1), (LOFT, PINE, 0.2, 0.4, 0), (LOFT, PINE, 0.2, None, 1), (LOFT, PE, 0.2, 0.4, 1), (BOTH, PE, 0.2, 0.4, 1), (LOFT, PINE, -60, 0.4, 1), (LOFT, None, 0, 0.4, 1)])
def test_the_early_line(b, monkeypatch, v, ear, when, filler, wanted):  # noqa: F811
    """This one goes out before the phone's turn is open. Left to the room speaker it must not count as said: the later one is still to come."""
    quiet(monkeypatch, v); monkeypatch.setenv("OMI_PRIVATE_DEVICES", f"{PHONE},{PINE},{PE}")
    monkeypatch.setattr(room, "speakers", lambda: {PINE: {"name": "Loft", "satellite": "assist_satellite.p"}, PE: {"name": "Living room", "satellite": "assist_satellite.l"}})
    monkeypatch.setattr(aloud, "usable", lambda r: {"filler": filler} if r and where.key(r) == "loft" else None)
    monkeypatch.setattr(aloud, "for_worn", lambda *a, **k: None); room._ear.clear(); got = acks(monkeypatch); b.wakes()
    if ear: room._ear[ear] = {"t": b.wake + when, "end": None}
    monkeypatch.setattr(responder, "ready", lambda *a: False); responder._acked.clear(); b.says(Q); assert len(lines(got)) == wanted and len(responder._acked) == wanted


def test_the_phone_was_first_and_the_room_says_the_line(f, monkeypatch):
    quiet(monkeypatch, LOFT)
    """The phone has the turn, the small speaker heard him too: one line there, one answer from the receiver, nothing from the phone."""
    f.agent(delay=1.3); got = acks(monkeypatch); now = time.time(); where.note(PINE, "wake", t=now - 1.5); room._ear[PINE] = {"t": now - 1.5, "end": now}
    th = threading.Thread(target=responder.handle, args=(OMI, {"question": Q, "chunk": None, "detected_at": now, "wake_ms": int((now - 1.5) * 1000), "context": "", "endpoint_reason": "eou", "_lkey": "p"}, None))
    from omi_pipeline import ledger
    ledger.admit("omi-wake", OMI, Q, key="p", ts=now, heard=now - 1.5, woke=now - 1.5); th.start(); time.sleep(0.15); r = say(f, Q, ago=1.5); th.join(5)
    assert r in LINES and until(lambda: f.said) and until(done) and f.said == [A] and f.ann == [] and got == []


def test_the_music_stops_while_he_waits_and_only_one_says_a_line(f, monkeypatch):
    """The phone sees that the small speaker can't say its line there any more, and says one. Then that speaker mustn't say one as well."""
    got = beside(f, monkeypatch, LOFT); stop = threading.Timer(0.15, lambda: (setattr(f, "music", "paused"), f.push())); stop.start(); r = say(f, Q, ago=1.5); stop.join()
    time.sleep(1.2); assert len(lines(got)) + (r in LINES) == 1, (got, r)


def test_no_line_from_the_small_speaker_once_the_music_has_stopped(f):
    f.agent(delay=1.2); stop = threading.Timer(0.2, lambda: (setattr(f, "music", "paused"), f.push())); stop.start(); r, _ = timed(f); stop.join(); assert r not in LINES and until(lambda: r == A or f.ann or f.said) and until(done)
