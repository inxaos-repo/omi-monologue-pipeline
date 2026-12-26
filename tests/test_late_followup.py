"""What he says in the window after a question of Bob's. The app's recording of it has a wake time of its own, so it came in as a new "Hey Bob" or as a follow-up,
whichever was noticed first. As a "Hey Bob", "Yes, please." was half a sentence and "No." nothing at all; as a follow-up, an ordinary answer after 4 s scored 0.40 of 0.50."""
import time

import pytest
from test_one_voice import AHEAD, ASKS, PHONE, asked, looks, opens, piece, sat, spoken, v  # noqa: F401
from test_one_voice import b, env  # noqa: F401
from test_room import post, srv  # noqa: F401

from omi_pipeline import followup, goon, responder, turns

STARTS = [0.3, 1.1, 1.9, 2.7, 3.6, 4.8, 6.0, 7.2]


def hears(v, m, s, text, stamp=True, frac=0.55, until=26, question=ASKS, **k):
    """He talks from `s` seconds into the window, in the pieces of the app: 2 s each for 10 s, then one of 10. A piece is named in whole seconds."""
    v.S = int(v.S); N = 57 + frac; assert opens(m, v, N - 0.15, question)
    w = text.split(); word = [(N + s + (i + .5) / 3.2, x) for i, x in enumerate(w)]; a = 0; ps = []
    for e in (2, 4, 6, 8, 10, 20): ps.append((N + a, N + e, " ".join(x for at, x in word if N + a <= at < N + e))); a = e
    t, i = N + .5, 0
    while t < N + until:
        while i < len(ps) and ps[i][1] + .7 <= t:
            p = ps[i]; st = int(v.at(p[0]) + AHEAD) - v.S
            piece(m, v, st, st + p[1] - p[0], p[1] + .25, p[2], N + AHEAD, **({"turn": True} if stamp and i < 5 else {"turn": False, "wake_ms": None, "preroll": None}), **(k if p[2] else {})); i += 1
        looks(m, v, t); t += .4
    return [q.strip() for q in asked(v)]


@pytest.fixture(autouse=True)
def quick(monkeypatch): monkeypatch.setenv("OMI_UNCLEAR_ACK_S", "0")


def plain(t): return "".join(c for c in t.lower() if c.isalnum())


@pytest.mark.parametrize("stamp", [True, False])
@pytest.mark.parametrize("s", STARTS)
@pytest.mark.parametrize("text", ["The plan for the workshop.", "Yes, please.", "No.", "Yes.", "The second one.", "I think the calendar and the weather would be nice."])
def test_his_reply_arrives_whenever_he_starts(v, monkeypatch, text, s, stamp):
    if not stamp and s + len(text.split()) / 3.2 > 8 or s > 7 and len(text.split()) > 8: pytest.skip("past the window: its end comes with the ordinary recording")
    got = hears(v, monkeypatch, s, text, stamp); t = plain(text).removeprefix("ithink"); assert got and t in plain(got[-1]) and not any("Sorry" in x for x in spoken(v))


@pytest.mark.parametrize("s", [0.3, 4.8])
def test_the_agent_knows_what_he_answers(v, monkeypatch, s):
    hears(v, monkeypatch, s, "Yes, please."); p = v.agent.asked[0]["prompt"]; assert ASKS in p and "(nothing)" not in p


@pytest.mark.parametrize("text", ["", "Hmm.", "Thanks.", "Never mind.", "That's all."])
def test_silence_and_an_end_stay_silent(v, monkeypatch, text):
    """No "Sorry, I didn't catch that" about a window in which he didn't want anything."""
    assert hears(v, monkeypatch, 2.0, text) == [] and spoken(v) == []


def test_yes_after_a_statement_is_still_only_yes(v, monkeypatch):
    monkeypatch.setenv("OMI_FOLLOWUP_OPEN", "always"); assert hears(v, monkeypatch, 1.0, "Okay, thanks.", question="It is on the list now.") == []


@pytest.mark.parametrize("k", [{"music": True}, {"bob_playback": True}])
def test_what_is_known_as_a_song_or_as_bob(v, monkeypatch, k):
    assert hears(v, monkeypatch, 2.0, "The plan for the workshop.", **k) == [] and spoken(v) == []


@pytest.mark.parametrize("text", ["We'll be right back.", "She said it was fine.", "The plan for the workshop."])
def test_the_agent_decides_what_may_not_be_his(v, monkeypatch, text):
    """It can't be told apart here. The agent knows its question; and no "on it" before that."""
    monkeypatch.setattr(goon, "over", lambda tag: True); got = hears(v, monkeypatch, 4.8, text); assert len(got) == 1
    p = v.agent.asked[0]["prompt"]; assert "speak exactly: (nothing)" in p and "handle them as usual; if unsure, ask him" in p and ASKS in p and spoken(v) == []


@pytest.mark.parametrize("text", ["Turn on the office light.", "What about the second one?", "Yes, please.", "Put the calendar on there."])
def test_a_plain_answer_or_request_is_never_offered_silence(v, monkeypatch, text):
    hears(v, monkeypatch, 4.8, text); assert all("(nothing)" not in x["prompt"] for x in v.agent.asked)


def test_what_he_adds_belongs_to_it(v, monkeypatch):
    got = hears(v, monkeypatch, 3.2, "The plan for the workshop and also the open items of the smart home list."); assert "smarthomelist" in plain(got[-1])


@pytest.mark.parametrize("s", [0.5, 4.5])
def test_hey_bob_in_the_window(v, monkeypatch, s):
    got = hears(v, monkeypatch, s, "Hey Bob, what time does the concert start?"); assert "concert" in got[-1] and all("(nothing)" not in x["prompt"] for x in v.agent.asked)


def test_bobs_own_voice_still_never(v, monkeypatch):
    m = monkeypatch; v.S = int(v.S); assert opens(m, v)["open"]; sat(m, v, 57.5, "processing"); sat(m, v, 59.9, "responding")
    piece(m, v, 61.0, 63.0, 62.4, "I'm not sure how it should be.", 56.898); looks(m, v, 62.9, 64.2, 66, 70, 76); assert asked(v) == [] and spoken(v) == []


# --- the agent found that nothing was asked
def test_nothing_ends_the_turn_and_is_not_read_out(v, monkeypatch):
    ended = []; monkeypatch.setattr(turns, "end", lambda d, why: ended.append((d, why))); t = goon.ask(PHONE, "Baby, one more time."); goon.nothing(f"{PHONE}-t{t}"); assert ended == [(PHONE, "nothing-asked")]


def test_it_never_ends_a_newer_request(v, monkeypatch):
    ended = []; monkeypatch.setattr(turns, "end", lambda d, why: ended.append(d)); old = goon.ask(PHONE, "Baby, one more time."); goon.ask(PHONE, "What time is it?"); goon.nothing(f"{PHONE}-t{old}"); assert ended == []


@pytest.mark.parametrize("nothing", [True, False])
def test_on_it_waits_until_the_agent_knows(v, monkeypatch, nothing):
    """A song gets no "on it". His own words do, when the answer takes long."""
    monkeypatch.setenv("OMI_UNCLEAR_ACK_S", "5"); real = time.monotonic; k = [0.0]; monkeypatch.setattr(responder.time, "sleep", lambda x: k.__setitem__(0, k[0] + x)); monkeypatch.setattr(time, "monotonic", lambda: real() + k[0])
    at = []; o = goon.over

    def over(tag):
        at.append(k[0])
        if nothing and k[0] > 3: goon.nothing(f"{PHONE}-t{tag}")
        return o(tag)
    monkeypatch.setattr(goon, "over", over); assert hears(v, monkeypatch, 2.0, "She said it was fine.") == ["She said it was fine."]; assert bool(spoken(v)) is not nothing and max(at) > (3 if nothing else 4.9)


@pytest.mark.parametrize("text", ["(nothing)", "(Nothing).", "It is on the board."])
def test_over_the_real_route(env, srv, text):  # noqa: F811
    code, r = post(f"{srv.url if hasattr(srv, 'url') else srv}/v1/speak?device={PHONE}-t{goon.ask(PHONE, 'x')}", {"text": text}); assert code in (200, 202) and (r["id"] is None) is ("othing" in text)


# --- nobody knows whose voice it is (review of #185)
@pytest.mark.parametrize("text", ["Yes.", "Yes, please.", "We'll be right back."])
def test_the_agent_is_told_that_the_voice_was_not_recognised(v, monkeypatch, text):
    monkeypatch.setattr(goon, "over", lambda t: True); hears(v, monkeypatch, 2.0, text); p = v.agent.asked[0]["prompt"]; assert "voice wasn't recognised" in p and "garage door" in p and goon.unsure(PHONE)


def test_his_recognised_voice_and_hey_bob_are_sure(v, monkeypatch):
    hears(v, monkeypatch, 2.0, "Yes, please.", speaker="damon"); assert "voice wasn't recognised" not in v.agent.asked[0]["prompt"] and not goon.unsure(PHONE)


def test_hey_bob_in_the_window_is_sure(v, monkeypatch):
    hears(v, monkeypatch, 2.0, "Hey Bob, open the garage door."); assert v.agent.asked and "voice wasn't recognised" not in v.agent.asked[-1]["prompt"] and not goon.unsure(PHONE)


@pytest.mark.parametrize("text,warns", [("Yes.", "For the garage door, or anything that needs his OK, ask him in Telegram"), ("We'll be right back after this.", "may be the television or someone else")])
def test_an_answer_to_a_question_of_main_bob(v, monkeypatch, text, warns):
    """omi__ask: it was stored as Damon's answer, without a word about it."""
    from omi_pipeline import outreach
    got = []; monkeypatch.setattr(outreach, "owns", lambda t: True); monkeypatch.setattr(outreach, "answer", lambda t, said, d, s: got.append(said) or {}); hears(v, monkeypatch, 2.0, text)
    assert len(got) == 1 and got[0].startswith(text) and warns in got[0] and asked(v) == []
    got.clear()


def test_his_own_answer_to_main_bob_has_no_warning(v, monkeypatch):
    from omi_pipeline import outreach
    got = []; monkeypatch.setattr(outreach, "owns", lambda t: True); monkeypatch.setattr(outreach, "answer", lambda t, said, d, s: got.append(said) or {}); hears(v, monkeypatch, 2.0, "Yes, do it.", speaker="damon"); assert got == ["Yes, do it."]


def played(unsure, text="Which one do you mean?", dev=PHONE):
    followup.close(dev, "test"); followup.note_reply(dev, "t", text, "voice"); return followup.on_played({"device": dev, "turn_id": "t", "followup_unsure": unsure, "t": {"playback_end": time.time() * 1000}})


@pytest.mark.parametrize("unsure,opened", [(0, True), (1, True), (2, False), (3, False)])
def test_two_windows_in_a_row_at_most(v, monkeypatch, unsure, opened):
    sent = []; monkeypatch.setattr(responder.voiceguard, "telegram_send", lambda m: sent.append(m) or True); assert bool(played(unsure)) is opened; time.sleep(0.1)
    assert len(sent) == (not opened) and all("Which one do you mean?" in m and "Hey Bob" in m for m in sent)


def test_no_question_nothing_in_telegram(v, monkeypatch):
    monkeypatch.setenv("OMI_FOLLOWUP_OPEN", "always"); sent = []; monkeypatch.setattr(responder.voiceguard, "telegram_send", lambda m: sent.append(m) or True); assert played(2, "It is on the board.") is None; time.sleep(0.1); assert sent == []


@pytest.mark.parametrize("k,n", [({}, 1), ({"speaker": "damon"}, 0)])
def test_the_turn_counts_on(v, monkeypatch, k, n):
    """Through the real turn: an unknown voice counts, his own starts again."""
    seen = []; o = turns.start; monkeypatch.setattr(turns, "start", lambda *a, **kw: seen.append(o(*a, **kw)) or seen[-1]); hears(v, monkeypatch, 2.0, "Yes, please.", **k); assert seen[-1]["followup_unsure"] == n


def test_hey_bob_starts_again(v, monkeypatch):
    seen = []; o = turns.start; monkeypatch.setattr(turns, "start", lambda *a, **kw: seen.append(o(*a, **kw)) or seen[-1]); hears(v, monkeypatch, 2.0, "Hey Bob, what time does the concert start?"); assert not seen[-1].get("followup_unsure")


@pytest.mark.parametrize("known_before", [True, False])
@pytest.mark.parametrize("text,wanted", [("The weather tonight is mild. He went home early.", 0), ("Hey Bob, what time does the concert start?", 1)])
def test_a_late_piece_of_the_window_before(v, monkeypatch, text, wanted, known_before):
    """The next window was open already, so its stamp was forgotten: it passed for a "Hey Bob", with every right that has, and the count began again."""
    m = monkeypatch; v.S = int(v.S); assert opens(m, v, 56.75); first = 56.898
    if known_before: assert followup.is_mark(PHONE, int(v.at(first) * 1000)); assert opens(m, v, 62.0, ASKS)
    else: assert opens(m, v, 62.0, ASKS)
    piece(m, v, 57.0, 61.0, 63.5, text, first); looks(m, v, 64, 65, 67, 70, 76); assert len(asked(v)) == wanted and not any("Sorry" in x for x in spoken(v))
