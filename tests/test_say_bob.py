"""Bob's own voice saying "say Bob" woke the speaker in every simulated room, and "Say hey Bob" had become just that."""
import time

import pytest

from omi_pipeline import speak, spoken
from test_own_wake_word import loud  # noqa: F401
from test_room import env  # noqa: F401


@pytest.mark.parametrize("t,want", [
    ("Say hey Bob.", "Say hey plus Bob."), ("Just say \u201cHey Bob\u201d, then ask.", "Just say \u201chey plus Bob\u201d, then ask."), ("Say **Hey, Bob** to wake me.", "Say **hey plus Bob** to wake me."), ("I heard hey Bob twice.", "I heard hey plus Bob twice."),
    ("The wake word is Hey Bob now.", "The wake word is hey plus Bob now."), ("Wake word: hey Bob", "Wake word: hey plus Bob"), ("You said hey Bob, and hey Google.", "You said hey plus Bob, and Google."),
    ("Say Bob.", "Say the name Bob."), ("You can say Bob to wake me.", "You can say the name Bob to wake me."), ("Did you say Bob?", "Did you say the name Bob?"), ('Say "Bob" again.', 'Say the name "Bob" again.'),
    ("Did you say Bob Marley?", "Did you say the name Bob Marley?"), ("They say Bob Marley is great.", "They say that Bob Marley is great."), ("Try Hey Bob.", "Try hey plus Bob."), ("Use the phrase Hey Bob.", "Use the phrase hey plus Bob."),
    ("Try saying \u201cHey Bob\u201d.", "Try saying \u201chey plus Bob\u201d."), ("Use hey Bob from now on.", "Use hey plus Bob from now on."),
    ("They say Bob is nice.", "They say that Bob is nice."), ("I'd say Bob did it.", "I'd say that Bob did it."), ("Just say Bob sent you.", "Just say that Bob sent you.")])
def test_the_same_in_words_that_do_not_wake(t, want):
    assert spoken.reword(t) == want and not spoken.wakes(want) and spoken.reword(want) == want


@pytest.mark.parametrize("t,want", [("Hey Bob is on.", "Bob is on."), ("Hey Bob's here", "Bob's here"), ("They say hey Bobby is a song.", "They say Bobby is a song."), ("Hey boss, they agreed.", "Boss, they agreed."), ("I say hey boss", "I say boss")])
def test_elsewhere_the_hey_goes_as_before(t, want):
    assert spoken.reword(t) == want


@pytest.mark.parametrize("t", ["I pay Bob every week.", "May Bob come too?", "Stay, Bob is coming.", "He said Bob was here.", "Bob says hello.", "Say that Bob is late.", "Say hello to Bob.", "Essay Bob wrote.", "I say, bobbing is fun.", "Say bobsled.", "Bob, say something.", "Did you say Bob's name?", "Some say Bob's late.", "Kabob for dinner, two kabobs.", "I could say Bob Dylan songs all day."])
def test_what_stays(t):
    assert spoken.reword(t) == t


def test_telegram_keeps_the_original(loud, env):  # noqa: F811
    line = "To wake me, say Hey Bob. They say Bob is quick, and the kabobs are done."
    item = speak.enqueue("omi-phone", line, source="voice-answer")
    assert loud == ["To wake me, say hey plus Bob. They say that Bob is quick, and the kabobs are done."]
    speak._on_expired(item, time.time())
    end = time.time() + 3
    while not env and time.time() < end:
        time.sleep(0.02)
    assert len(env) == 1 and env[0].endswith(line)
