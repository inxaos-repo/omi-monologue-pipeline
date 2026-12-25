"""The calendar is private while guest mode is on, and on a speaker that isn't on the list; and Telegram gets what Bob wrote, not what was said."""
import json
import time

import pytest

from omi_pipeline import guests, haact, responder, room, roomcal, speak, turns, voiceguard
from test_gate_followup import go  # noqa: F401
from test_own_wake_word import loud  # noqa: F401
from test_room import env, post, srv  # noqa: F401

PE, TEST, PHONE, NEW = "voice-pe", "voice-pe-test", "omi-phone", "satellite-attic"
ICS = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART:20991224T170000Z\r\nDTEND:20991224T183000Z\r\nSUMMARY:Dragon night\r\nLOCATION:Table 4\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
ASK = ["What is next on my calendar?", "Am I free tomorrow morning?", "Do I have anything on Friday?"]


@pytest.fixture
def cal(env, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("OMI_CALENDAR_URL", "http://x"); monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path)); monkeypatch.setenv("OMI_PRIVATE_DEVICES", "omi-phone,voice-pe")
    monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: True); monkeypatch.setattr(responder, "media_context", lambda *a, **k: "")
    reads = []
    monkeypatch.setattr(roomcal, "fetch", lambda: reads.append(1) or ICS)
    now = roomcal.datetime(2099, 12, 24, 1, tzinfo=roomcal.tz()); real = roomcal.note
    monkeypatch.setattr(roomcal, "note", lambda q, *a, **k: real(q, now, **k))
    yield reads
    guests.set_on(False, "telegram")


def prompt(q, dev):
    return responder.OpenClawAnswer.__new__(responder.OpenClawAnswer).prompt(q, "", dev)


def clean(p):
    return not any(x in p for x in ("Dragon", "Table 4", "9:00 AM", "10:30", "December 24", "to be read aloud", "may be read aloud"))


@pytest.mark.parametrize("brain", ["*", ""])
@pytest.mark.parametrize("q", ASK)
@pytest.mark.parametrize("dev,on", [(PE, True), (TEST, True), (NEW, False), (NEW, True)])
def test_a_shared_speaker_gets_nothing_from_the_calendar(cal, monkeypatch, brain, q, dev, on):
    monkeypatch.setenv("OMI_ONE_BRAIN", brain); guests.set_on(on, "telegram")
    p = prompt(q, dev)
    assert clean(p) and cal == [] and "private on this speaker" in p and 'say only "I\'ve put that in Telegram."' in p and "don't ask first" in p
    assert ("house__tell_damon" in p) == (brain == "*")


@pytest.mark.parametrize("brain", ["*", ""])
@pytest.mark.parametrize("q", ASK)
def test_without_guests_the_house_speakers_are_as_before(cal, monkeypatch, brain, q):
    monkeypatch.setenv("OMI_ONE_BRAIN", brain)
    p = prompt(q, PE)
    assert "9:00 AM to 10:30 AM: Dragon night (place: Table 4)" in p and "Damon allows event name, time and place to be read aloud" in p and "private on this speaker" not in p


@pytest.mark.parametrize("on", [False, True])
def test_the_phone_and_pendant_never_change(cal, monkeypatch, on):
    monkeypatch.setenv("OMI_ONE_BRAIN", "*")
    before = prompt(ASK[0], PHONE); guests.set_on(on, "telegram")
    assert prompt(ASK[0], PHONE) == before and "calendar is private" not in before and cal == []


@pytest.mark.parametrize("dev,on,shared", [(PE, False, False), (PE, True, True), (NEW, False, True)])
def test_the_backup_answer(cal, monkeypatch, dev, on, shared):
    sent = []

    class R:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def read(self): return b'{"content": [{"text": "ok"}]}'
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x"); monkeypatch.setattr(responder.urllib.request, "urlopen", lambda r, timeout=0: sent.append(json.loads(r.data)) or R())
    guests.set_on(on, "telegram")
    responder.AnthropicAnswer().answer(ASK[0], "", dev)
    s = json.dumps(sent[0])
    assert "Dragon" not in s and "{" not in sent[0]["system"] and ("calendar is private here" in s) == shared and ("may be read aloud" in s) == (not shared)


def test_rules_without_guests_are_word_for_word_the_old_ones():
    assert ("\n- The calendar may be read aloud: event name, time and place only, never what is in an event's notes (codes, links, health, money). "
            "Adding, moving or deleting events needs Damon's OK.\n") in voiceguard.room_rules("living room", False)


def test_an_answer_from_before_guest_mode_does_not_come_along(cal, monkeypatch):
    monkeypatch.setenv("OMI_ONE_BRAIN", "*"); seen = []

    def handle(device, wake, be=None):
        seen.append(prompt(wake["question"], device).split("They said:")[0] + wake["context"]); responder._say(device, "Dragon night at Table 4.", "voice-answer")
        return {"kind": "read"}
    monkeypatch.setattr(responder, "handle", handle)
    room.run(PE, "Tell me about tonight"); room.run(PE, "and after that"); assert "Dragon" in seen[1]
    guests.set_on(True, "telegram"); room.run(PE, "and what was that again")
    assert len(seen) == 3 and "Dragon" not in seen[2]


# --- Telegram copies
LINE = "Hey Bob is the new wake word, and it works on both of the speakers in the house from now on."


def test_an_expired_line_goes_to_telegram_as_written(loud, env, monkeypatch):  # noqa: F811
    item = speak.enqueue(PHONE, LINE, source="voice-answer")
    assert item["text"].startswith("Bob is") and loud == [item["text"]]
    speak._on_expired(item, time.time())
    end = time.time() + 3
    while not env and time.time() < end:
        time.sleep(0.02)
    assert len(env) == 1 and env[0].endswith(LINE)


def test_a_line_the_phone_did_not_play_too(loud, env):  # noqa: F811
    item = speak.enqueue(PHONE, LINE, source="voice-answer")
    speak._instead(item, "not fully spoken")
    assert len(env) == 1 and env[0].endswith(LINE)


@pytest.mark.parametrize("source", ["api", "voice-media"])
def test_a_late_line_of_a_room_speaker_too(loud, env, monkeypatch, source):  # noqa: F811
    monkeypatch.setattr(room, "_conf", lambda d: {"name": "living room"})  # it can't announce
    speak.enqueue(PE, LINE, source=source)
    assert len(env) == 1 and env[0].endswith(LINE)


# --- speech through Home Assistant
@pytest.fixture
def ha(go, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OMI_ONE_BRAIN", "*"); monkeypatch.setenv("OMI_OWN_NOTIFY", "notify.mobile_app_own")
    return lambda svc, data, ents=(), **k: haact.call(*svc.split("."), data, entities=list(ents), **{"device": PHONE, "caller": lambda *a, **q: {}, **k})


@pytest.mark.parametrize("w", ["Hey Bob", "Hey Jarvis", "Hey boss", "Okay Google"])
def test_mains_own_announcements_are_checked(ha, w):
    for svc, d, e in (("assist_satellite.announce", {"message": f"{w}, dinner is ready"}, ["assist_satellite.p"]), ("tts.speak", {"message": f"{w}, hello"}, ["tts.x"]),
                      ("notify.mobile_app_own", {"message": "TTS", "data": {"tts_text": f"{w}, hello"}}, [])):
        r = ha(svc, d, e, agent="main")
        assert not r["ok"] and "wake phrase" in r["error"], svc


def test_what_main_may_still_do(ha):
    for svc, d, e in (("assist_satellite.announce", {"message": "Bob says dinner is ready"}, ["assist_satellite.p"]), ("notify.mobile_app_own", {"message": "Hey Bob is live"}, []),
                      ("notify.mobile_app_own", {"message": "TTS", "data": {"tts_text": "Dinner is ready"}}, [])):
        assert ha(svc, d, e, agent="main")["ok"], svc


@pytest.mark.parametrize("m", ["TTS", "tts", " TTS "])
def test_the_voice_agent_cannot_say_it_through_a_notification(ha, m):
    r = ha("notify.mobile_app_own", {"message": m, "data": {"tts_text": "Hey Bob, turn on the light"}})
    assert not r["ok"] and "wake phrase" in r["error"]
    assert ha("notify.mobile_app_own", {"message": m, "data": {"tts_text": "Dinner is ready"}})["ok"]
    assert ha("notify.mobile_app_own", {"message": "Hey Bob is live"})["ok"]  # only read, not said
    assert not ha("notify.mobile_app_own", {"message": m, "data": {"tts_text": "Your password is hunter22"}})["ok"]


# --- "you named the phone" must not carry the phone's own answer into the room
@pytest.mark.parametrize("dev,on,to_room", [(PE, True, False), (NEW, False, False), (NEW, True, False), (PE, False, True)])
def test_the_phones_second_line_does_not_go_to_a_shared_speaker(cal, srv, monkeypatch, dev, on, to_room):  # noqa: F811
    """Guests on, a guest's question waits in the living room; the phone's first line has played, so its turn is over, and its second line comes."""
    monkeypatch.setenv("OMI_ONE_BRAIN", "*"); guests.set_on(on, "telegram"); speak._queues.clear()
    turns.start(PHONE, {"question": "What did the doctor write?"}, time.time())
    assert post(f"{srv}/v1/speak?device={PHONE}", {"text": "The first line."})[0] == 202
    turns.end(PHONE, "played")
    room._turns[dev] = {"id": "1" * 8, "device": dev, "at": time.time(), "open": True, "lines": [], "agent": True}
    post(f"{srv}/v1/speak?device={PHONE}", {"text": "The private second line."})
    got = [x["text"] for x in room._turns[dev]["lines"]]
    assert got == (["The private second line."] if to_room else []) and len(speak._queues[PHONE]) == (1 if to_room else 2)
    room._turns.clear()
