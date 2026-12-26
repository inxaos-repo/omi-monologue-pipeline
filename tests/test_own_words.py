"""2026-12-25 21:09, Loft, music on: Bob reads a list of prices from the receiver, and both microphones take a piece of it for a question. Then Damon speaks over it.
Texts and times as recorded. Bob's text is put together from what was heard; only its middle is known word for word."""
import json
import threading
import time

import pytest

from omi_pipeline import aloud, ownwords, recent, room
from test_goes_on import PHONE, PINE, b  # noqa: F401
from test_room import env  # noqa: F401

BOB = ("The latest check from December 21st puts your eight remaining Shatterpoint packs at $334.20 total at best price. It's $469.92 at pool price. That's up 27 cents from the check before. "
       "Best per pack: We Are Brave, $39.99, Delta Squad, $32.99, Stronger Than Fear, $38.99, Lead by Example, $35.99, Wisdom of the Council, $44.99.")
REAL = "I wanted you to go fetch the latest prices and then report it back to me, preferably on screen."


@pytest.mark.parametrize("heard", ["Read by example, 35.", "Lead by Example, 35.", "Lead by Example, 3599", "That's up 27 cents from the check before. Best per pack. We are brave.", "Delta Squad, 32-99, Stronger Than..."])
def test_a_passage_of_his_is_no_request(heard):
    assert ownwords.rest(heard, [BOB]) == ""


@pytest.mark.parametrize("heard,his", [("Lead by Example, 3599, Wisdom of the... I actually...", "I actually..."), ("Lead by Example, 35.99. No, stop, I want the live prices.", "No, stop, I want the live prices."),
                                       ("Turn it down. Delta Squad, 32.99, Stronger Than Fear.", "Turn it down."), ("Lead by Example, 35. Hey Bob, what time is it?", "Hey Bob, what time is it?")])
def test_what_is_left_is_damons(heard, his):
    assert ownwords.rest(heard, [BOB]) == his


@pytest.mark.parametrize("his", [REAL, "What is the best price?", "How much is Delta Squad?", "Order Lead by Example.", "Buy Stronger Than Fear and We Are Brave.", "Is that from December 21st?", "I actually", "Pause.", "Best price.", "Stop.",
                                 "Put Wisdom of the Council on the list.", "Tell me more about We Are Brave."])
def test_his_own_sentences_stay_whole(his):
    assert ownwords.rest(his, [BOB]) == his


@pytest.mark.parametrize("bob,his", [("Shall I skip this song?", "Skip this song."), ("Do you want me to turn off the light?", "Turn off the light."), ("I can move the music to the loft.", "Move the music to the loft.")])
def test_a_command_the_server_knows_is_always_his(bob, his, monkeypatch):
    monkeypatch.setattr(ownwords, "known", lambda t: t == his); assert ownwords.rest(his, [bob]) == his


def said(t0, end=None, text=BOB, where="Loft"):
    aloud.said.append({"room": where, "text": text, "t0": t0, "end": end})


@pytest.fixture
def n(b):  # noqa: F811
    aloud.reset(); yield b
    aloud.reset()


@pytest.mark.parametrize("ago,end,want", [(20, None, ""), (40, 1, ""), (90, 40, "Read by example, 35."), (1, None, "Read by example, 35.")])
def test_only_while_he_can_be_heard(n, ago, end, want):
    t = time.time(); said(t - ago, end and t - end); assert ownwords.heard(PINE, "Read by example, 35.", t - 4, t) == want


def test_the_pinevoice_answers_nothing(n):
    """21:10:01.62. And it doesn't count as asked: the same words from another device are no duplicate of it."""
    t = time.time(); said(t - 33); room._woke[PINE] = t - 4; out = room.run(PINE, "Read by example, 35.", be=n.agent, wait=0.1); assert out["text"] == "" and out["kind"] == "duplicate" and n.agent.asked == []
    from omi_pipeline import ledger
    assert not [r for r in ledger._recent if r.get("device") == PINE]


def test_the_pinevoice_hears_damon_over_it(n):
    t = time.time(); said(t - 40); room._woke[PINE] = t - 12; room.run(PINE, f"Lead by Example, 35.99. {REAL}", be=n.agent, wait=0.1); assert [a["q"] for a in n.agent.asked] == [REAL]


def pieces(n, shift=0.0):
    """The phone, seconds after 21:09:00: start, end, text, received, tagged with the wake (57.0)."""
    n.t0 = time.time() - 80
    for i, (s, e, x, got, turn, st) in enumerate([(51.0, 55.74, "I-99, Delta Squad, 32-99, Stronger Than...", 56.0, False, None), (55.0, 57.54, "Hey Bob.", 57.6, True, None), (58.0, 60.02, "Lead by Example, 35.", 60.2, True, "Hey Bob."),
                                                  (60.0, 62.02, "I actually", 62.2, True, "Lead by Example, 3599, Wisdom of the... I actually..."), (62.0, 63.68, "I really wanted, hey Bob.", 63.9, True, None),
                                                  (64.0, 74.1, REAL, 74.3, False, f"Hey Bob. {REAL}"), (74.0, 84.06, "", 84.2, False, None)]):
        d = {"device": PHONE, "start": n.t0 + s + shift, "end": n.t0 + e + shift, "transcript": x, "received_at": n.t0 + got}
        if turn: d.update(turn=True, wake_ms=int((n.t0 + 57.0) * 1000), preroll=s == 55.0)
        if st: d["wake_stitch"] = {"from": f"omi-{PHONE}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(n.t0 + (55.0 if i == 2 else 58.0 if i == 3 else 62.0) + shift))}-{ {2: 1, 3: 2, 5: 4}[i]}", "text": st}
        yield got + 1.2, f"omi-{PHONE}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(d['start']))}-{i}.chunk.json", d


@pytest.mark.parametrize("shift", [0.0, 0.7])  # the phone's clock is ahead
def test_the_phone_replay(n, monkeypatch, shift):
    """Was: answered "Lead by Example, 35.", said "Hmm, let me see.", and lost his request."""
    todo = list(pieces(n, shift)); aloud.said.append({"room": "Loft", "text": BOB, "t0": n.t0 + 28.05, "end": n.t0 + 75.3})
    real = ownwords.audible; now = [0.0]; monkeypatch.setattr(ownwords, "audible", lambda t=None, a=0.0: real(now[0], a))
    for k in range(int(55 / 0.5), int(90 / 0.5)):
        now[0] = n.t0 + k * 0.5
        for x in [x for x in todo if n.t0 + x[0] <= now[0]]: todo.remove(x); (n.arch / x[1]).write_text(json.dumps(x[2])); recent.note(n.arch, x[1])
        n.check(now[0])
        if n.agent.asked and not hasattr(n, "when"): n.when = k * 0.5
    assert [a["q"] for a in n.agent.asked] == [REAL] and n.fetched() == [] and n.when <= 78.5  # 4 s after his last word was transcribed


def test_only_bobs_words_and_nothing_after(n, monkeypatch):
    """A false wake by Bob's own voice: nothing is answered. After he has finished it is over."""
    todo = [x for x in pieces(n) if x[2]["start"] < n.t0 + 59]; aloud.said.append({"room": "Loft", "text": BOB, "t0": n.t0 + 28.05, "end": n.t0 + 75.3})
    real = ownwords.audible; now = [0.0]; monkeypatch.setattr(ownwords, "audible", lambda t=None, a=0.0: real(now[0], a))
    for x in todo: (n.arch / x[1]).write_text(json.dumps(x[2])); recent.note(n.arch, x[1])
    for k in range(120, 200): now[0] = n.t0 + k * 0.5; n.check(now[0])
    assert n.agent.asked == [] and n.fetched() == []


@pytest.mark.parametrize("his,ok", [("I actually", False), ("", False), ("What time is it?", True), (REAL, True), ("Stronger than", False), ("Stop.", True), ("No, stop.", True)])
def test_what_is_left_is_enough(his, ok):
    assert ownwords.enough(his) == ok


def test_the_agent_calls_with_the_phones_tag(n):
    """A tool call that names "omi-phone-t1a2b3c4d" belongs to the phone's open question."""
    n.wakes(); n.says("Tell me about the plan for the workshop."); to = n.agent.asked[0]["to"]
    from omi_pipeline import turns
    assert to.startswith(f"{PHONE}-t") and turns.open_turn(to) is None and room.plain(to) == PHONE and turns.open_turn(room.plain(to)) is not None
