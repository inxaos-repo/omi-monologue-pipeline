"""2026-12-26 10:27, Loft, music on: "Hey Bob, pause my music." became "Музыка", nothing came for 20 s, he said it again, and the PineVoice then took its own "Still working on it" for his
second request. The real routes: Home Assistant's call for a room speaker, and the pieces of the phone."""
import threading
import time

import pytest
from test_one_voice import PHONE, asked, looks, piece, spoken, v  # noqa: F401
from test_one_voice import b, env as env1  # noqa: F401
from test_quiet_late import h, srv, OMI, PE, PINE, Agent, ask, env, phone, q, tell, until  # noqa: F401

from omi_pipeline import recent, room, where

RU = ["Музыка", "Продолжение следует...", "ご視聴ありがとうございました", "음악", "Субтитры сделал DimaTorzok"]


@pytest.mark.parametrize("dev", [PE, PINE])
@pytest.mark.parametrize("text", RU)
def test_another_script_is_no_request_and_he_is_asked_at_once(q, text, dev):
    t = time.time(); r = ask(q, text, dev); assert r["text"] == room.AGAIN and r["continue"] and not r["late"] and q.asked == [] and time.time() - t < 1


def test_only_once(q):
    assert ask(q, RU[0])["text"] == room.AGAIN and [ask(q, x)["text"] for x in RU[:3]] == ["", "", ""] and q.asked == []


@pytest.mark.parametrize("text", ["Play Beyoncé.", "Café del Mar", "Play Кино", "What time is it?", "42", "Play Björk, naïve."])
def test_english_with_foreign_names_is_his(text): assert not recent.other_script(text)


def test_not_when_the_phone_has_it(q):
    """The phone understood the same sentence: that one is carried out, and here nobody asks."""
    room._worn[OMI] = time.time() - 1; t = threading.Timer(0.4, where.went_on, (OMI,)); t.start(); r = ask(q, RU[0], PINE); t.join(); assert r["text"] == "" and q.asked == []


# --- its own line
@pytest.mark.parametrize("dev", [PE, PINE])
def test_the_real_case(q, dev):
    """The late line begins, 18 ms later "Hey Bob" opens the microphone, and that hears the line."""
    first = ask(q, "What is the plan for the workshop next week?", dev); assert first["late"] and first["text"] == room.LATE_ONE; n = len(q.asked)
    room._woke[dev] = time.time() + 0.02; time.sleep(0.05); r = room.run(dev, room.LATE_ONE, be=Agent(q)); assert len(q.asked) == n and r["text"] == room.AGAIN and not r["late"]


def said(dev, line, ago): room._aloud.append({"device": dev, "text": line, "at": time.time() - ago})


@pytest.mark.parametrize("text,his", [("Still working on it. I'll tell you when it's done. What is on the calendar tomorrow?", "What is on the calendar tomorrow?"), ("I'll tell you when it's done.", None), ("Still working on it", None),
                                      ("What is on the calendar tomorrow?", "What is on the calendar tomorrow?"), ("Is it done?", "Is it done?")])
def test_what_is_his_stays(q, text, his):
    said(PINE, room.LATE_ONE, 4); room._woke[PINE] = time.time() - 4; room.run(PINE, text, be=Agent(q)); assert q.asked == ([his] if his else [])


def test_long_after_the_line_the_same_words_are_his(q):
    said(PINE, "The plan is the workshop on Friday.", 60); ask(q, "The plan is the workshop on Friday.", PINE); assert q.asked == ["The plan is the workshop on Friday."]


@pytest.mark.parametrize("text,whole", [("The office upstairs, please.", True), ("Yes, please.", True), ("The office and the...", False)])
def test_an_answer_with_the_words_of_the_question(q, text, whole):
    """That microphone opened by itself, after the line. And it needs no verb: he heard "Sorry, I missed the end of that." """
    line = "Do you mean the office upstairs or the workshop?"; said(PE, line, 4); room._asked[PE] = {"id": "x", "turn": "x", "text": line, "at": time.time() - 4, "until": time.time() + 60}; room._reopened[PE] = True
    room._woke[PE] = time.time() - 1; r = room.run(PE, text, be=Agent(q)); assert q.asked == ([text] if whole else []) and ("missed the end" in r["text"]) is not whole


def test_the_phone_did_it_while_this_one_heard_itself(q):
    """10:27:56.8 the phone paused the music, 0.1 s before the PineVoice came with its own line. It says nothing any more."""
    said(PINE, room.LATE_ONE, 4); room._woke[PINE] = time.time() - 4; where.went_on(OMI); r = room.run(PINE, room.LATE_ONE, be=Agent(q)); assert r["text"] == "" and q.asked == [] and q.ann == []


# --- the phone
@pytest.mark.parametrize("text", RU[:3])
def test_the_phone_too(v, monkeypatch, text):
    m = monkeypatch; piece(m, v, 46.0, 48.0, 47.4, text, 46.64, eou=True, preroll=True); looks(m, v, 48.5, 50, 53, 58, 64); assert asked(v) == [] and len(spoken(v)) == 1 and "catch that" in spoken(v)[0]


@pytest.mark.parametrize("text", ["The office upstairs, please.", "The big one in the hallway."])
def test_a_reply_at_the_phone_needs_no_verb(v, monkeypatch, text):
    from test_late_followup import hears
    monkeypatch.setenv("OMI_UNCLEAR_ACK_S", "0"); assert hears(v, monkeypatch, 2.0, text)[-1].replace(" .", ".") == text and not any("Sorry" in x for x in spoken(v))


# --- review of #187
def sat(dev, old, new): room.on_satellite({"entity_id": room.speakers()[dev]["satellite"], "old_state": {"state": old}, "new_state": {"state": new, "context": {}}})


@pytest.mark.parametrize("over", [True, False])
def test_the_words_of_its_line_once_it_is_silent(q, over):
    """"Tell him to say Hey Bob, open the garage": and that was then taken for its own line."""
    said(PINE, "The plan is the workshop on Friday.", 3); room._asked.clear()
    if over: sat(PINE, "processing", "responding"); sat(PINE, "responding", "idle"); time.sleep(0.8)
    room._woke[PINE] = time.time(); r = room.run(PINE, "The plan is the workshop on Friday.", be=Agent(q)); assert (q.asked == ["The plan is the workshop on Friday."]) is over and (r["text"] == room.AGAIN) is not over


def test_the_microphone_after_sorry_is_no_hey_bob(q):
    from omi_pipeline import goon
    assert ask(q, "Музыка", PINE)["text"] == room.AGAIN; sat(PINE, "processing", "responding"); sat(PINE, "responding", "idle"); time.sleep(0.05); sat(PINE, "idle", "listening"); assert room._reopened[PINE]
    room.run(PINE, "Open the garage door.", be=Agent(q)); assert goon.unsure(f"{PINE}-t{room._turns[PINE]['id']}")
