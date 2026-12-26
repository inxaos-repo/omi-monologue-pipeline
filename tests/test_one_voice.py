"""2026-12-26 06:25: the phone asks something back and opens its follow-up window. The app stamps that recording with a wake time as after "Hey Bob". The living room speaker
answers just then, and the phone takes Bob's "I'm not sure which 140 things you mean" for a request: "I'm not sure how it should be." It got as far as an approval card.
Texts and times as recorded (seconds after 06:25:00, the phone's clock 0.82 s ahead of ours)."""
import json
import time

import pytest

from omi_pipeline import followup, recent, responder, room, speak
from test_goes_on import PHONE, b  # noqa: F401
from test_room import env  # noqa: F401

PE, AHEAD = "voice-pe", 0.82
ASKS, BOB, HEARD = "What should I put up on Wallach?", "I'm not sure which 140 things you mean. Is it the open items on the smart home list?", "I'm not sure how it should be."


@pytest.fixture
def v(b, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OMI_PRIVATE_DEVICES", f"{PHONE},{PE}"); monkeypatch.setenv("OMI_ROOM_SPEAKERS", '{"voice-pe": {"satellite": "assist_satellite.pe", "name": "Living room"}}'); monkeypatch.setenv("OMI_FOLLOWUP_OPEN", "question")
    monkeypatch.setattr(responder.followup, "enabled", lambda: True); followup.reset(); from omi_pipeline import aloud, clock
    aloud.reset()  # what the big speakers said in the test before would be talking here as well
    b.S = time.time() - 70; b.at = lambda s: b.S + s; b.was = "idle"
    for i in range(5): clock.sent(PHONE, b.at(i) + AHEAD - 0.05, b.at(i))
    real = time.time; b.now = 0.0
    yield b
    followup.reset(); clock.reset(); aloud.reset(); monkeypatch.undo(); assert real


def clocked(monkeypatch, b, s):
    """Everything asks for the time; it is s seconds after 06:25:00."""
    monkeypatch.setattr(time, "time", lambda: b.at(s))


def sat(m, b, s, state):
    clocked(m, b, s); room.on_satellite({"entity_id": "assist_satellite.pe", "new_state": {"entity_id": "assist_satellite.pe", "state": state}, "old_state": {"entity_id": "assist_satellite.pe", "state": b.was}}); b.was = state


def opens(m, b, s=56.03, text=ASKS):
    clocked(m, b, s); followup.note_reply(PHONE, "t1", text, "api"); return followup.on_played({"device": PHONE, "turn_id": "t1", "kind": "delegated", "t": {"playback_end": int(b.at(s - 0.24) * 1000)}})


def piece(m, b, start, end, got, text, wake, **k):
    clocked(m, b, got + 0.4); d = {"device": PHONE, "start": b.at(start), "end": b.at(end), "transcript": text, "received_at": b.at(got), "turn": True, "preroll": False, "wake_ms": int(b.at(wake) * 1000), **k}
    b.n += 1; fn = f"omi-{PHONE}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(d['start']))}-{b.n}.chunk.json"; (b.arch / fn).write_text(json.dumps(d)); recent.note(b.arch, fn); return fn


def looks(m, b, *at):
    import threading
    for s in at:
        clocked(m, b, s); responder.check(b.arch, now=b.at(s), be=b.agent); [t.join(3) for t in threading.enumerate() if t.name.startswith("heybob-omi")]


def spoken(b):
    with speak._cv: return [i["text"] for i in speak._items.values() if i["device"] == PHONE]


def test_the_real_case(v, monkeypatch):
    """The room speaker was working already when the phone had asked: no window, so the app doesn't record at all."""
    m = monkeypatch; sat(m, v, 45.6, "listening"); sat(m, v, 53.1, "processing"); assert opens(m, v) is None and not followup.state(PHONE)["open"]


def test_the_real_recording(v, monkeypatch):
    """And if the window had opened, with every piece as it was."""
    m = monkeypatch; room._aloud.append({"device": PE, "text": BOB, "at": v.at(59.9)}); assert opens(m, v)["open"]; sat(m, v, 57.5, "processing")
    a = piece(m, v, 56.0, 58.04, 58.21, "", 56.898); piece(m, v, 59.0, 61.1, 60.31, "", 56.898); sat(m, v, 59.9, "responding")
    piece(m, v, 61.0, 63.08, 62.4, HEARD, 56.898, wake_stitch={"from": a.split(".")[0], "text": "I'm sure I'm with you."}); looks(m, v, 62.9, 64.2)
    piece(m, v, 63.0, 65.06, 64.4, "", 56.898, wake_stitch={"from": a.split(".")[0], "text": "I'm sure what you want to do."}); looks(m, v, 65.0, 66.5, 69, 74); assert asked(v) == [] and spoken(v) == []


def window(v, m, answers=59.9, first=("", 58.04), second=(HEARD, 61.0, 63.08), old=False):
    """The window as it was, without the room speaker working when it opens."""
    assert opens(m, v)["open"]; a = piece(m, v, 56.0, first[1], 58.21, first[0], 56.898)
    if answers: sat(m, v, answers - 2, "processing"); sat(m, v, answers, "responding")
    if second: piece(m, v, second[1], second[2], second[2] - 0.7, second[0], 56.898, eou=True)
    looks(m, v, 62.9, 64.2, 66, 69, 75); return a


def asked(v):
    return [x["q"] for x in v.agent.asked]


@pytest.mark.parametrize("heard", [HEARD, "I'm not sure which 140 things.", "Not a chance, Porter Tee things.", "Turn on the office light.", "Yes, do it.", "What do you mean?"])
def test_nothing_heard_while_the_room_speaker_talks_is_his(v, monkeypatch, heard):
    """Whatever the words are, also nothing like what Bob said, also a command. And no "didn't catch that"."""
    window(v, monkeypatch, second=(heard, 61.0, 63.08)); assert asked(v) == [] and spoken(v) == []


def test_his_reply_in_the_window_still_counts(v, monkeypatch):
    window(v, monkeypatch, answers=None, second=("The plan for the workshop.", 58.2, 60.3)); assert asked(v) == ["The plan for the workshop."]


def test_his_reply_before_the_room_speaker_begins(v, monkeypatch):
    """What he said first stays, what comes over it goes."""
    window(v, monkeypatch, first=("The plan for the workshop.", 58.6)); assert asked(v) == ["The plan for the workshop."]


@pytest.mark.parametrize("text", ["Hey Bob, turn on the office light.", "I'm not sure. Hey Bob, turn on the office light."])
def test_a_real_hey_bob_gets_through(v, monkeypatch, text):
    """In the same recording, over Bob's voice."""
    window(v, monkeypatch, second=(text, 61.0, 63.08)); assert len(asked(v)) == 1 and "turn on the office light" in asked(v)[0]


@pytest.mark.parametrize("text", ["Hey Bob, what time does the concert start?", "What time does the concert start?"])
def test_a_wake_of_its_own_gets_through(v, monkeypatch, text):
    """The phone's wake word fired: another wake time. Also if the transcriber didn't write "Hey Bob"."""
    window(v, monkeypatch, second=None); piece(monkeypatch, v, 61.9, 64.6, 64.2, text, 62.3, preroll=True, eou=True); looks(monkeypatch, v, 65, 66, 68); assert len(asked(v)) == 1 and "concert" in asked(v)[0]


def test_an_ordinary_wake_is_no_mark(v, monkeypatch):
    clocked(monkeypatch, v, 50); piece(monkeypatch, v, 46.0, 48.0, 47.4, "Hey Bob, what time does the concert start?", 46.64, eou=True, preroll=True); looks(monkeypatch, v, 48.5, 50); assert len(asked(v)) == 1 and not followup.is_mark(PHONE, v.at(46.64) * 1000)


@pytest.mark.parametrize("state,opened", [("listening", False), ("processing", False), ("responding", False), ("idle", True)])
def test_no_window_while_a_room_speaker_has_the_word(v, monkeypatch, state, opened):
    sat(monkeypatch, v, 54, "listening"); sat(monkeypatch, v, 55, state); r = opens(monkeypatch, v); assert bool(r and r["open"]) is opened


def test_nor_while_the_big_speakers_talk(v, monkeypatch):
    from omi_pipeline import aloud
    aloud.said.append({"room": "Loft", "text": "x", "t0": v.at(52), "end": None}); assert opens(monkeypatch, v) is None; aloud.reset()


def test_the_window_closes_when_a_room_speaker_begins(v, monkeypatch):
    opens(monkeypatch, v); assert followup.state(PHONE)["open"]; sat(monkeypatch, v, 58, "listening"); assert not followup.state(PHONE)["open"]


@pytest.mark.parametrize("state,after", [("listening", 17), ("processing", 31), ("responding", 91)])
def test_a_lost_event_does_not_block_it_for_ever(v, monkeypatch, state, after):
    sat(monkeypatch, v, 0, state); assert opens(monkeypatch, v, s=after + 0.3)["open"]


def test_the_old_way_without_a_stamp(v, monkeypatch):
    """An app that sends the recording without a wake time: the same rule."""
    opens(monkeypatch, v); sat(monkeypatch, v, 59.9, "responding"); clocked(monkeypatch, v, 64)
    c = {"name": "x", "device": PHONE, "start": v.at(61), "end": v.at(63), "text": "What do you mean?", "speaker": "damon"}; assert followup.find(PHONE, [dict(c)], None) is None
    assert followup.find(PHONE, [{**c, "start": v.at(57.5), "end": v.at(59.5)}], None)["question"] == "What do you mean?"


# --- the other way round: Bob asked something in the living room, its microphone opens by itself, and the phone talks (06:26:07: "What's that?")
def reopens(v, m, phone=(65.1, 67.9), text="What's that?", wake=False, after=0.1):
    sat(m, v, 59.9, "responding"); room._asked[PE] = {"id": "x", "turn": "x", "text": BOB, "at": v.at(66), "until": v.at(156)}
    if phone:
        clocked(m, v, phone[0]); i = speak.enqueue(PHONE, "On it, one sec.", source="api"); assert speak.next_item(PHONE, 0)["id"] == i["id"]
    sat(m, v, 67.2, "idle")
    if wake: sat(m, v, 69.0, "listening")
    else: sat(m, v, 67.2 + after, "listening")
    if phone: clocked(m, v, phone[1]); speak.on_played(i["id"], {"played_ms": 2000, "bytes": 1})
    sat(m, v, 69.9, "processing"); clocked(m, v, 70.0); return room.run(PE, text, be=v.agent, wait=0.05)


@pytest.mark.parametrize("after,his", [(0.07, False), (0.5, False), (0.7, True), (1.2, True)])
def test_right_after_the_question(v, monkeypatch, after, his):
    """By itself it opens at once (0.07 s in Home Assistant's history). Later than 0.6 s it was "Hey Bob", also when Bob had asked something."""
    reopens(v, monkeypatch, text="The open items for the lights.", after=after); assert bool(asked(v)) is his


def test_the_room_microphone_that_opened_by_itself(v, monkeypatch):
    r = reopens(v, monkeypatch); assert r["text"] == "" and asked(v) == []


def test_it_hears_his_reply_when_nobody_talks(v, monkeypatch):
    reopens(v, monkeypatch, phone=None, text="The open items for the lights."); assert asked(v) == ["The open items for the lights."]


def test_after_the_phone_has_finished(v, monkeypatch):
    reopens(v, monkeypatch, phone=(62.0, 65.5), text="The open items for the lights."); assert asked(v) == ["The open items for the lights."]


def test_with_hey_bob_he_is_always_heard(v, monkeypatch):
    reopens(v, monkeypatch, phone=(65.1, 69.8), text="The open items for the lights.", wake=True); assert asked(v) == ["The open items for the lights."]


def test_nothing_of_it_is_written_down_with_guests(v, monkeypatch, tmp_path):
    from omi_pipeline import guests, turns
    monkeypatch.setattr(guests, "on", lambda: True); window(v, monkeypatch); assert "how it should" not in "".join(f.read_text() for f in turns._dir().glob("ledger-*.jsonl") if "followup-another" in f.read_text())


def test_joined_texts_with_bobs_words_go_too(v, monkeypatch):
    """The server also writes down several pieces as one: that text has the same voice in it."""
    m = monkeypatch; opens(m, v); piece(m, v, 56.0, 58.0, 57.4, "The plan", 56.898); sat(m, v, 59.9, "responding"); b2 = piece(m, v, 58.0, 59.4, 58.9, "for the workshop.", 56.898)
    piece(m, v, 61.0, 63.08, 62.4, HEARD, 56.898, eou=True, wake_stitch={"from": b2.split(".")[0], "text": f"for the workshop. {HEARD}"}); looks(m, v, 62.9, 64.2, 66); assert asked(v) == ["The plan for the workshop."]


# --- the app names its recordings in whole seconds of its own clock: one can have begun up to a second later than its name says
def labelled(m, b, start, dur, text, wake, up=0.15, **k):
    """The piece as it really was, and as the server gets it."""
    end = start + dur; a = int(b.at(start) + AHEAD) - b.S; return piece(m, b, a, a + dur, end + up, text, wake, **k)


@pytest.mark.parametrize("ms", range(0, 1000, 50))
@pytest.mark.parametrize("into", [0.3, 0.8, 1.6])
def test_bobs_first_words_whatever_the_name_says(v, monkeypatch, ms, into):
    """The room speaker begins `into` s before the end of a piece of the window; the start is spread over the whole second."""
    m = monkeypatch; v.S = int(v.S); w = 57 + ms / 1000 - 0.25; assert opens(m, v, w - 0.15)["open"]; mark = w + AHEAD
    sat(m, v, w + 2 - into, "responding"); labelled(m, v, w, 2, "I'm not sure", mark); labelled(m, v, w + 2, 2, "how it should be.", mark)
    looks(m, v, w + 4.5, w + 6, w + 9, w + 14); assert asked(v) == [] and spoken(v) == []


@pytest.mark.parametrize("ms", range(0, 1000, 50))
def test_and_his_own_reply_just_before_it_stays(v, monkeypatch, ms):
    """The arrival is the limit: what had arrived before the room speaker began is his, whatever the name says."""
    m = monkeypatch; v.S = int(v.S); w = 57 + ms / 1000 - 0.25; assert opens(m, v, w - 0.15)["open"]; mark = w + AHEAD
    labelled(m, v, w, 2, "The plan for the workshop.", mark); sat(m, v, w + 2.3, "responding"); labelled(m, v, w + 2, 2, "I'm not sure", mark)
    looks(m, v, w + 4.5, w + 6, w + 9, w + 14); assert asked(v) == ["The plan for the workshop."]


# --- a real "Hey Bob" at the room speaker while the phone talks: over Bob's answer there, right after it, and out of the quiet
@pytest.mark.parametrize("before", [["responding"], ["responding", "idle"], ["idle"]], ids=["over its answer", "0.3 s after its answer", "out of the quiet"])
def test_hey_bob_at_the_room_speaker_while_the_phone_talks(v, monkeypatch, before):
    m = monkeypatch; sat(m, v, 58, "listening"); sat(m, v, 59, "processing"); [sat(m, v, 60 + 1.5 * i, x) for i, x in enumerate(before)]
    sat(m, v, 60 + 1.5 * (len(before) - 1) + 0.3, "listening"); clocked(m, v, 62.0); i = speak.enqueue(PHONE, "The parcel has just arrived at the front door.", source="api"); assert speak.next_item(PHONE, 0)["id"] == i["id"]
    clocked(m, v, 65); speak.on_played(i["id"], {"played_ms": 2900, "bytes": 1}); sat(m, v, 65.2, "processing"); clocked(m, v, 65.3)
    room.run(PE, "What is the plan for the workshop?", be=v.agent, wait=0.05); assert asked(v) == ["What is the plan for the workshop?"]


def test_hey_bob_over_a_question_of_his(v, monkeypatch):
    """Bob asks something there, and he says "Hey Bob" over it: straight from answering to listening."""
    m = monkeypatch; sat(m, v, 59.9, "responding"); room._asked[PE] = {"id": "x", "turn": "x", "text": BOB, "at": v.at(59.9), "until": v.at(156)}; sat(m, v, 61.5, "listening")
    clocked(m, v, 62.0); i = speak.enqueue(PHONE, "On it, one sec.", source="api"); speak.next_item(PHONE, 0); clocked(m, v, 64); speak.on_played(i["id"], {"played_ms": 1900, "bytes": 1})
    sat(m, v, 64.2, "processing"); clocked(m, v, 64.3); room.run(PE, "The open items for the lights.", be=v.agent, wait=0.05); assert asked(v) == ["The open items for the lights."]


@pytest.fixture(autouse=True)
def no_wait_before_on_it(monkeypatch): monkeypatch.setenv("OMI_UNCLEAR_ACK_S", "0")
