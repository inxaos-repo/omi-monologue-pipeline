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


# --- the review of 2026-12-25: his words were dropped when they were like Bob's
W, SARAH, DENTIST = "Should I put Wisdom of the Council on the list?", "The meeting with Sarah starts at 3 PM tomorrow in the big conference room.", "I can remind you to call the dentist tomorrow morning."
RAIN, PACK, LIST = "It is currently 58 degrees and cloudy in Portland, with rain later tonight.", "Do you want me to order the Delta Squad pack for $32.99?", "Should I add milk, eggs and bread to the shopping list?"
THREE, BEST = "I found three: Andor, Shogun and Severance. Which one should I start?", "The best price is thirty five dollars at the shop in Beaverton."
HIS = [(W, "Yes, put Wisdom of the Council on the list."), (PACK, "Yes, order the Delta Squad pack."), (SARAH, "Move the meeting with Sarah to 4 PM."), (SARAH, "The meeting with Sarah starts at 4 PM."),
       (SARAH, "No, the meeting with Sarah starts at 4 PM."), (DENTIST, "Remind me to call the dentist tomorrow morning."), (DENTIST, "Yes, remind me to call the dentist tomorrow morning."), (RAIN, "Rain later tonight?"),
       (RAIN, "What did you say about rain later tonight?"), (THREE, "Start Severance."),
       (RAIN, "You said cloudy in Portland, with rain later tonight, what about tomorrow?"), ("I'll set a timer for ten minutes.", "Set a timer for twenty minutes."), (BEST, "Best price is thirty five dollars, really?")]
SAME = [(W, "Put Wisdom of the Council on the list."), (PACK, "Order the Delta Squad pack."), ("Say stop if you want me to stop reading the list.", "Stop reading the list."),
        ("Would you like the first one or the second one?", "The second one."),
        (LIST, "Milk, eggs and bread."), (LIST, "Add eggs and bread to the shopping list."), (THREE, "Andor, Shogun and Severance."), ("Tell me more about the plan and I will write it down.", "Tell me more about the plan.")]


OVER_HIM = [("Call Sarah.", "Call Sarah."), ("Lead by Example, 35.99. Call Sarah.", "Call Sarah."), ("Delta Squad, 32.99. Order it.", "Order it."), 
            ("Order Delta Squad.", "Order Delta Squad."), ("I said Delta Squad, not Stronger Than Fear.", "I said Delta Squad, not Stronger Than Fear.")]


def at_the_pinevoice(n, bob, his, ended=None, began=3.0):
    """Through room.run: Bob's clip ended `ended` s before this speaker began to listen, None = it still plays."""
    t = time.time(); said(t - 15, None if ended is None else t - began - ended, bob); room._woke[PINE] = t - began
    out = room.run(PINE, his, be=n.agent, wait=0.1); return [a["q"] for a in n.agent.asked], out["kind"]


def on_the_phone(n, bob, his, ended=None, ahead=0.0):
    """Through responder.check: his words come in the piece after "Hey Bob."; the phone's clock is `ahead`."""
    n.t = time.time() - 6; n.wakes(); true = n.t; n.t += ahead
    said(true - 15, None if ended is None else true - ended, bob); n.says(his, received_at=true + 2.1); return [a["q"] for a in n.agent.asked]


@pytest.mark.parametrize("bob,his", HIS)
@pytest.mark.parametrize("where", [at_the_pinevoice, on_the_phone])
def test_like_bobs_and_still_his(n, bob, his, where):
    got = where(n, bob, his); assert (got[0] if where is at_the_pinevoice else got) == [his]


@pytest.mark.parametrize("his,want", OVER_HIM)
def test_he_talks_over_a_list(n, his, want):
    assert at_the_pinevoice(n, BOB, his)[0] == [want]


@pytest.mark.parametrize("his,kind", [("Lead by Example, 35.99. Stop.", "media"), ("Lead by Example, 35.99. What time is it?", "fast"), ("Louder.", "media")])
def test_he_talks_over_a_list_and_no_agent_is_needed(n, his, kind):
    assert at_the_pinevoice(n, BOB, his)[1] == kind


def test_please_is_his():
    assert ownwords.rest("The second one, please.", ["Would you like the first one or the second one?"]) == "The second one, please."


def test_he_quotes_and_then_asks(n):
    assert at_the_pinevoice(n, BEST, "The best price is thirty five dollars. What about Amazon?")[0] == ["What about Amazon?"]


@pytest.mark.parametrize("bob,his", HIS + SAME)
@pytest.mark.parametrize("where", [at_the_pinevoice, on_the_phone])
def test_said_after_the_clip_nothing_is_taken(n, bob, his, where):
    got = where(n, bob, his, ended=0.1); assert (got[0] if where is at_the_pinevoice else got) == [his]


@pytest.mark.parametrize("where", [at_the_pinevoice, on_the_phone])
def test_the_whole_answer_again_after_the_clip(n, where):
    """aloud.own_words had a second of its own on top."""
    got = where(n, "It is four in the afternoon.", "It is four in the afternoon.", ended=0.1); assert (got[0] if where is at_the_pinevoice else got) == ["It is four in the afternoon."]


@pytest.mark.parametrize("bob,his", SAME)
def test_word_for_word_during_the_clip_is_dropped_but_written_down(n, bob, his):
    """The known limit: these can't be told from an echo."""
    assert at_the_pinevoice(n, bob, his) == ([], "duplicate")
    from omi_pipeline import turns
    lines = [json.loads(x) for f in turns._dir().glob("own-words-*.jsonl") for x in f.read_text().splitlines()]; assert [(x["heard"], x["his"], x["all"], x["speaker"]) for x in lines if x["all"]] == [(his, "", True, PINE)] and lines[0]["reason"]


def test_a_phone_whose_clock_is_ahead(n):
    """0.7 s ahead, a piece from the end of the clip seems to begin after it."""
    assert ownwords.fast_by([{"end": 10.0, "received_at": 9.3}, {"end": 12.0, "received_at": 12.4}]) == pytest.approx(0.7) and ownwords.fast_by([{"end": 1.0, "received_at": 1.5}]) == 0
    assert on_the_phone(n, "Would you like the first one or the second one?", "The second one.", ended=-0.4, ahead=2.8) == []


def test_written_once_and_without_words_for_guests(n, monkeypatch):
    from omi_pipeline import guests, turns
    t = time.time(); [ownwords.note(PHONE, "Read by example, 35.", "", t, t + 2) for _ in range(5)]; monkeypatch.setattr(guests, "on", lambda: True); ownwords.note(PHONE, "Something private.", "", t, t + 2)
    f = next(turns._dir().glob("own-words-*.jsonl")).read_text(); assert f.count("\n") == 2 and "private" not in f and "Read by example" in f


@pytest.mark.parametrize("state", ['{"on": true}', '{"on": tr', "[]", ""])
@pytest.mark.parametrize("his", ["Read by example, 35. Umbrella.", "Read by example, 35.", "Lead by Example, 35.99. Pineapple umbrella."])
def test_no_spoken_word_in_the_log_with_guests_on_or_unknown(n, his, state):
    """The reason held what was left of his sentence (review, 2026-12-25). Through room.run, with the real switch on, or unreadable."""
    from omi_pipeline import guests, turns
    ownwords._noted.clear()  # each recording is written once
    guests._path().parent.mkdir(parents=True, exist_ok=True); guests._path().write_text(state); assert guests.on()
    try:
        at_the_pinevoice(n, BOB, his)
    finally:
        guests._path().unlink()
    log = "".join(f.read_text() for f in turns._dir().glob("own-words-*.jsonl")).lower(); assert '"reason"' in log
    assert not [w for w in ("read by", "lead by", "example", "35", "umbrella", "pineapple") if any(w in str(v) for x in log.splitlines() for k, v in json.loads(x).items() if k not in ("ts", "from", "to"))]
