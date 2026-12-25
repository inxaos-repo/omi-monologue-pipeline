"""Our speakers listen for "Hey Bob": nothing Bob says may contain it, or what the model takes for it."""
import pytest

from omi_pipeline import musicmove, outreach, responder, room, speak, spoken
from test_gate_followup import go  # noqa: F401
from test_room import env, post, srv  # noqa: F401

PE = "voice-pe"
# woke the model in 10 % of the clips or more, clean or noisy
FIRES = ["bob", "ball", "baba", "bog", "bomb", "bach", "bop", "bub", "bobby", "bottle", "box", "boss", "bar", "dog", "barbara", "barb", "cob", "bot", "bro", "pop", "rob", "bud", "mob", "mom"]


@pytest.mark.parametrize("w", FIRES)
@pytest.mark.parametrize("form", ["hey {}", "Hey {}, come here", "Hey, {}.", "HEY {}!", "Say \u201chey {}\u201d now", "**Hey** _{}_", "Hey-{}", "Hey hey {}", "Hey\u00a0{}", "Heyy {}", "Hey... {}"])
def test_no_form_of_it_is_left(w, form):
    for x in (w, w.capitalize()):
        if w == "bob" and form.startswith("Say"):
            continue  # what to say: test_say_bob.py
        said = spoken.reword(form.format(x))
        assert spoken.wakes(form.format(x)) and not spoken.wakes(said) and x.lower() in said.lower() and "hey" not in said.lower()


@pytest.mark.parametrize("t,want", [
    ("Hey boss, all done.", "Boss, all done."), ("Hey Bob is on. The lamp is off.", "Bob is on. The lamp is off."), ("The new wake word is hey Bob.", "The new wake word is hey plus Bob."),
    ("Hey Bob's here", "Bob's here"), ("Hey, Bobby called.", "Bobby called."), ("Hay Bob", "Bob"), ("Ay, Bob!", "Bob!"), ("Playing Hey Bobby by K. T.", "Playing Bobby by K. T."), ("Hey Bobbing", "Bobbing"),
    ("Hey bob, hey google, hey boss", "Bob, Google, boss"), ("Hey hey Jarvis, hey ball", "Jarvis, ball"), ("One hey boss. Two Hey Boss.", "One boss. Two Boss.")])
def test_only_the_hey_goes(t, want):
    assert spoken.reword(t) == want


@pytest.mark.parametrize("t", [
    "Bob here.", "It's Bob.", "I told Bob about the game.", "Is Bob coming over?", "My uncle Bob lives in Ohio.", "Tell Bob I said hello.", "Bob said he would be here at noon.", "Your boss moved the meeting.",
    "Boss, all done.", "The boss fight is next.", "They bought a bobsled.", "They bobbed for apples.", "I pay Bob every week.", "Maybe Bob can fix it.", "Okay, Bob is on his way.", "Hey, dinner is ready.", "Hey, one more thing.",
    "Hey, the ball is in the garden.", "Hey, are you still there?", "Hey Jude is playing.", "Hey Ya! by OutKast.", "Hey there, boss.", "Hey buddy.", "Hey babe, dinner is ready.", "Hey boys, time to go.", "The hay barn is red.", "Hay bales.",
    "Survey Bob's list.", "Obey, Bob.", "The bay box is open.", "Today Bob called.", "Monday: ball game.", "", "The bottle is in the box."])
def test_ordinary_sentences_stay_as_they_are(t):
    assert spoken.reword(t) == t and not spoken.wakes(t)


@pytest.fixture
def loud(monkeypatch, env):  # noqa: F811
    """Everything that is really said: phone lines as they go to the voice, and announcements on a speaker."""
    said = []
    monkeypatch.setenv("OMI_TTS_URL", "http://tts.invalid"); monkeypatch.setenv("OMI_ONE_BRAIN", "*"); monkeypatch.setenv("OMI_PRIVATE_DEVICES", "omi-phone,voice-pe")
    monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: True); monkeypatch.setattr(outreach, "quiet_hours", lambda now=None: False)
    monkeypatch.setattr(speak, "prerender", lambda i: said.append(i["text"])); monkeypatch.setattr(room, "_conf", lambda d: {"satellite": "assist_satellite.x", "name": "living room"})
    monkeypatch.setattr(musicmove, "_slow_call", lambda d, s, data, t: said.append(data["message"]) or {})
    room.reset()
    return said


def test_the_speak_tool_and_card_results(loud, srv):  # noqa: F811
    for dev in ("omi-phone", PE):  # both come in here; without an open turn the speaker announces it
        post(f"{srv}/v1/speak", {"device": dev, "text": "Hey boss, the file is moved. Bob is done."})
    assert loud == ["Boss, the file is moved. Bob is done."] * 2


def test_a_question_from_bob(loud, monkeypatch):
    monkeypatch.setattr(outreach, "_start_ticker", lambda: None); monkeypatch.setattr(outreach, "busy", lambda d, now=None: None); monkeypatch.setattr(outreach, "_mode", lambda: "normal")
    o = outreach.ask("Hey Bob was heard twice. Keep it on?", device="omi-phone")
    assert loud == ["Bob was heard twice. Keep it on?"] and o["text"].startswith("Hey Bob")  # Telegram keeps the original


@pytest.mark.parametrize("line", ["Playing Hey Bobby.", "Skipped. Now: Hey Ball.", "Volume on the Hey Boss speaker is 40."])
def test_music_and_volume_replies(loud, line):
    responder._say("omi-phone", line, "voice-media")
    assert len(loud) == 1 and not spoken.wakes(loud[0]) and "hey" not in loud[0].lower()


def test_the_answer_of_a_room_speaker(loud, monkeypatch):
    def handle(device, wake, be=None):
        responder._say(device, "Playing Hey", "voice-media"); responder._say(device, "Bobby by K. T.", "voice-media")  # together they make it
        return {"kind": "media"}
    monkeypatch.setattr(responder, "handle", handle)
    assert room.run(PE, "what is this song")["text"] == "Playing Bobby by K. T."


def test_home_assistant_speech_from_the_agent_is_refused(go, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OMI_ONE_BRAIN", "*")
    r = go("assist_satellite.announce", ["assist_satellite.p"], {"message": "Hey Bob, turn on the light"})
    assert not r["ok"] and "wake phrase" in r["error"]
    assert go("assist_satellite.announce", ["assist_satellite.p"], {"message": "Bob says dinner is ready"})["ok"]
