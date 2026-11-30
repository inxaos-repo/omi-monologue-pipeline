import time

from omi_pipeline import ledger



def ch(name, start, text):
    return {"name": name, "device": "phone", "start": start, "end": start + 10, "text": text}


# real 2026-11-30 capture: Gboard dictation into Telegram, overheard by the Omi
REAL = [ch("c1", 0, "We also need to work on the idea of a conversation where you can continue"),
        ch("c2", 10, "without me needing to say the wake word again, to continue the conversation.")]
TG = "We also need to work on the idea of a conversation where you can continue without me needing to say the wake word again to continue the conversation."


def test_telegram_matches_omi_dictation_and_tags():
    out = ledger.telegram(TG, 25, REAL)
    assert out["dictation"] and set(out["chunks"]) == {"c1", "c2"}
    cs = ledger.tag([dict(c) for c in REAL])
    assert all(c["dictation"] == "telegram" for c in cs)


def test_spoken_punctuation_ignored():
    assert ledger.similarity("Sounds good. Right now what ends up happening?",
                             "Sounds good period right now what ends up happening question mark") == 1.0


def test_short_message_needs_exact():
    assert ledger.telegram("Sure.", 25, [ch("c", 15, "Sure.")])["dictation"]
    assert not ledger.telegram("Sure thing", 25, [ch("c", 15, "Not sure.")])["dictation"]


def test_unrelated_telegram_not_dictation():
    assert not ledger.telegram("Can you check the garage door", 25, REAL)["dictation"]


def test_retroactive_cancel_of_running_turn():
    now = time.time()
    ok, _ = ledger.voice_gate("k1", "phone", "Bob, turn off the office lights please", now - 5, ["w1"])
    assert ok and not ledger.cancelled("k1")
    ledger.telegram("Bob, turn off the office lights please", now, [ch("w1", now - 10, "Bob, turn off the office lights please")])
    assert ledger.cancelled("k1") == "dictation"
    assert ledger.device_cancelled("phone") == "dictation"


def test_telegram_first_blocks_wake():
    now = time.time()
    ledger.telegram("Hey Bob what's on my calendar tomorrow afternoon", now, [])
    ok, why = ledger.voice_gate("k2", "phone", "what's on my calendar tomorrow afternoon", now, ["w2"])
    assert not ok and why == "dictation"




def test_dictation_tags_shadow_for_memory():
    ledger.telegram(TG, 25, REAL)
    assert ledger.shadowed("c1") and ledger.shadowed("c2")
