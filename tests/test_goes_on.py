"""He goes on with the same sentence after Bob has started on the first part. Nothing said twice, nothing done twice, never silence (goon.py)."""
import json
import re
import threading
import time

import pytest

from omi_pipeline import duck, goon, haact, ledger, media, recent, responder, room, speak, turns
from test_room import env  # noqa: F401

PHONE, PINE = "omi-phone", "pinevoice"


class Agent(responder.OpenClawAnswer):
    """The gateway: takes the prompt, and speaks when the test says so, to the address in that prompt."""
    def __init__(self): self.asked = []
    def answer(self, q, ctx, device):
        p = self.one_prompt(q, ctx, device)
        self.asked.append({"q": q, "to": re.search(r'device = "([^"]+)"', p)[1], "prompt": p}); return None
    def speaks(self, n, text): return speak.enqueue(self.asked[n]["to"], text)


@pytest.fixture
def b(tmp_path, monkeypatch, env):  # noqa: F811
    arch = tmp_path / "archive"; arch.mkdir()
    for k, v in {"OMI_TELEMETRY_DIR": tmp_path / "tel", "OMI_INTAKE_DIR": tmp_path / "in", "OMI_ANSWER": "1", "OMI_TELEGRAM_GATE": "0", "OMI_LEDGER_ASYNC": "0", "OMI_ONE_BRAIN": "*", "OMI_HELD_S": "0.6", "OMI_ANSWER_ACK_S": "0"}.items():
        monkeypatch.setenv(k, str(v))
    monkeypatch.setattr(responder, "enabled", lambda: True); monkeypatch.setattr(responder.followup, "enabled", lambda: False)
    monkeypatch.setattr(speak, "prerender", lambda i: None); monkeypatch.setattr(responder.voiceguard, "telegram_send", lambda *a, **k: True); monkeypatch.setattr(duck, "on_turn_end", lambda d: None)
    monkeypatch.setattr(recent, "pending", lambda *a, **k: False); monkeypatch.setattr(responder, "_needs_ok", lambda *a: False)
    ledger.reset(); turns.reset(); room.reset(); goon.reset()
    for d in (responder._done, responder._acked, responder._inflight, responder._first, responder._empty, responder._hearing): d.clear()
    o = type("O", (), {})(); o.agent, o.arch, o.t, o.n, o.wake, o.heard = Agent(), arch, time.time(), 0, None, []

    def check(at): responder.check(arch, now=at, be=o.agent); [th.join(3) for th in threading.enumerate() if th.name.startswith("heybob-omi")]

    def piece(text, s=2.0, **k):
        d = {"device": PHONE, "start": o.t, "end": o.t + s, "transcript": text, "received_at": o.t + s + 0.1, "turn": True, "wake_ms": int(o.wake * 1000), **k}
        o.t += s; o.n += 1; fn = f"omi-{PHONE}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(d['start']))}-{o.n}.chunk.json"; (arch / fn).write_text(json.dumps(d)); recent.note(arch, fn)

    def wake(): o.wake = o.t + 0.2; piece("Hey Bob.", 1.0, preroll=True)
    def says(text, **k): piece(text, eou=True, **k); [check(o.t + x) for x in (0.2, 0.8, 1.6)]
    def quiet(s=3.0): piece("", s); check(o.t + 0.2)

    def fetched(play=True):
        """What the phone gets now, without Bob's fillers."""
        out = []
        while i := speak.next_item(PHONE, 0):
            if i["source"] != "voice-ack": out.append(i["text"])
        o.heard += out; return out
    o.check, o.wakes, o.says, o.quiet, o.fetched, o.piece = check, wake, says, quiet, fetched, piece
    yield o
    end = time.time() + 8  # a worker that is still at it would speak in the next test
    while any(th.is_alive() for th in threading.enumerate() if th.name.startswith("heybob-omi")) and time.time() < end: time.sleep(0.02)
    goon.reset(); ledger.reset(); turns.reset(); room.reset()


FIRST, MORE = "Tell me about the plan for the workshop.", "And what it is going to cost."


def test_the_first_answer_waits_and_the_whole_is_answered(b):
    b.wakes(); b.says(FIRST); b.says(MORE); a = b.agent.asked
    assert [x["q"] for x in a] == [FIRST, f"{FIRST} {MORE}"] and a[0]["to"] != a[1]["to"] and "only the first part" in a[1]["prompt"]
    b.agent.speaks(0, "The plan is short."); assert b.fetched() == []
    b.agent.speaks(1, "The plan is short, and it costs 90 dollars."); assert b.fetched() == ["The plan is short, and it costs 90 dollars."]
    time.sleep(0.8); assert b.fetched() == [] and not goon._file().exists()


def test_no_answer_to_the_whole_says_the_one_held_back(b):
    b.wakes(); b.says(FIRST); b.says(MORE); b.agent.speaks(0, "The plan is short."); assert b.fetched() == []; time.sleep(0.9); assert b.fetched() == ["The plan is short."]
    b.agent.speaks(1, "And it costs 90 dollars."); assert b.fetched() == ["And it costs 90 dollars."]


def test_an_answer_the_phone_has_not_fetched_is_taken_back(b):
    b.wakes(); b.says(FIRST); b.agent.speaks(0, "The plan is short."); b.says(MORE)
    assert 'NOT said aloud' in b.agent.asked[1]["prompt"] and b.fetched() == []; b.agent.speaks(1, "Short, and 90 dollars."); assert b.fetched() == ["Short, and 90 dollars."]


def test_an_answer_that_is_playing_stays_and_the_agent_knows_it(b):
    b.wakes(); b.says(FIRST); i = b.agent.speaks(0, "The plan is short."); assert b.fetched() == ["The plan is short."]; b.says(MORE); turns.on_tts(i["id"]); turns.on_played(i["id"], time.time() - 1, time.time())
    assert 'already said aloud: "The plan is short."' in b.agent.asked[1]["prompt"]; b.agent.speaks(1, "It costs 90 dollars."); assert b.fetched() == ["It costs 90 dollars."]


def test_the_answer_comes_while_he_is_speaking_again(b):
    """The next piece is here, but it isn't the end yet."""
    b.wakes(); b.says(FIRST); b.piece("And what it costs with the"); b.check(b.t + 0.2); assert len(b.agent.asked) == 1
    b.agent.speaks(0, "The plan is short."); assert b.fetched() == []; b.says("new lamps."); assert b.agent.asked[1]["q"].endswith("And what it costs with the new lamps.")
    assert "NOT said aloud" in b.agent.asked[1]["prompt"]; b.agent.speaks(1, "90 dollars."); assert b.fetched() == ["90 dollars."]


def test_three_parts(b):
    b.wakes(); b.says(FIRST); b.says(MORE); b.agent.speaks(0, "One."); b.says("And when it can start."); a = b.agent.asked; assert len(a) == 3
    b.agent.speaks(1, "Two."); assert b.fetched() == []; b.agent.speaks(2, "All three."); assert b.fetched() == ["All three."]; time.sleep(0.8); assert b.fetched() == []


def test_three_parts_and_no_answer_to_the_last(b):
    b.wakes(); b.says(FIRST); b.says(MORE); b.agent.speaks(0, "One."); b.says("And when it can start."); assert b.fetched() == []; time.sleep(0.9); assert b.fetched() == ["One."]


# --- what isn't the same question
def test_talk_to_somebody_else_changes_nothing(b):
    b.wakes(); b.says(FIRST); b.says("Did you feed the dog?"); assert len(b.agent.asked) == 1; b.agent.speaks(0, "The plan is short."); assert b.fetched() == ["The plan is short."]


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_two_questions_close_together_are_both_answered(b, order):
    b.wakes(); b.says(FIRST); b.wakes(); b.says("What is next on my calendar?"); assert len(b.agent.asked) == 2 and "first part" not in b.agent.asked[1]["prompt"]
    for n in order: b.agent.speaks(n, f"Answer {n}.")
    assert b.fetched() == [f"Answer {n}." for n in order]


def test_a_second_question_that_starts_with_and(b):
    b.wakes(); b.says(FIRST); b.wakes(); b.says("And what is next on my calendar?"); b.agent.speaks(0, "A."); b.agent.speaks(1, "B."); assert b.fetched() == ["A.", "B."]


def test_a_line_without_an_address_is_said(b):
    b.wakes(); b.says(FIRST); b.says(MORE); speak.enqueue(PHONE, "Your download is ready."); assert b.fetched() == ["Your download is ready."]


# --- actions
def test_a_light_is_not_switched_twice(b, monkeypatch):
    did = []; monkeypatch.setattr(haact, "enabled", lambda: True); monkeypatch.setattr(haact, "classify", lambda q: {"q": q} if q.startswith("Turn on the light") else None)
    monkeypatch.setattr(haact, "fast", lambda c, **k: did.append(c["q"]) or {"handled": True, "ok": True, "spoken": "The Loft light is on.", "service": "light.turn_on", "entities": ["light.loft"]})
    b.wakes(); b.says("Turn on the light."); assert b.fetched() == ["The Loft light is on."]; b.says("But only at 20 percent.")
    assert did == ["Turn on the light."] and len(b.agent.asked) == 1; p = b.agent.asked[0]["prompt"]
    assert "already done this for the first part: The Loft light is on." in p and "never do it a second time" in p


def test_music_is_not_skipped_twice(b, monkeypatch):
    did = []; monkeypatch.setattr(media, "execute", lambda c, **k: did.append(c) or {"ok": True, "spoken": "Skipped.", "service": "media_next_track"})
    b.wakes(); b.says("Skip this song."); assert len(did) == 1; b.fetched(); b.says("Because I have heard it too often."); assert len(did) == 1


def test_what_the_agent_did_is_not_repeated(b):
    b.wakes(); b.says("Restart Jellyfin."); b.says("And tell me when it is back."); assert "Anything you or the system already did for the first part is done" in b.agent.asked[1]["prompt"]


def test_no_second_card(b, monkeypatch):
    cards = []; monkeypatch.setattr(responder, "_needs_ok", lambda d, q: "nlock" in q); monkeypatch.setattr(responder.voiceguard, "request_confirmation", lambda q, d, w: cards.append(q) or {"telegram": True, "id": "1"})
    b.wakes(); b.says("Unlock the front door."); assert cards == ["Unlock the front door."]; b.fetched(); b.says("And tell me who is there."); assert len(cards) == 1 and "Don't send another card" in b.agent.asked[0]["prompt"]


# --- old app, room speaker, restart
def test_the_old_app(b):
    """It sends the rest with its ordinary 10 s recording, without the turn's mark. By then the first answer has usually been said."""
    b.wakes(); b.says(FIRST); b.agent.speaks(0, "The plan is short."); b.fetched()
    d = {"device": PHONE, "start": b.t, "end": b.t + 10, "transcript": MORE, "received_at": b.t + 10.1}; fn = f"omi-{PHONE}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(b.t))}-9.chunk.json"; (b.arch / fn).write_text(json.dumps(d)); recent.note(b.arch, fn)
    b.t += 10; b.check(b.t + 0.3); b.check(b.t + 2); assert len(b.agent.asked) == 2 and "already said aloud" in b.agent.asked[1]["prompt"]; b.agent.speaks(1, "90 dollars."); b.fetched(); assert b.heard == ["The plan is short.", "90 dollars."]


def test_the_room_speaker_heard_the_same(b):
    """It is answered there: the phone's version, longer or not, starts nothing of its own."""
    room._woke[PINE] = b.t + 0.2; th = threading.Thread(target=room.run, args=(PINE, FIRST), kwargs={"be": b.agent, "wait": 0.1}); th.start(); th.join(3); n = len(b.agent.asked)
    b.wakes(); b.says(FIRST); assert len(b.agent.asked) == n == 1 and b.fetched() == []


def test_the_room_speaker_after_the_phone(b):
    b.wakes(); b.says(FIRST); room._woke[PINE] = b.wake; out = room.run(PINE, FIRST, be=b.agent, wait=0.1); b.says(MORE); assert out["text"] == "" and [x["q"] for x in b.agent.asked] == [FIRST, f"{FIRST} {MORE}"]
    b.agent.speaks(0, "Short."); b.agent.speaks(1, "Short, 90 dollars."); assert b.fetched() == ["Short, 90 dollars."]


def test_a_restart_while_an_answer_is_held(b):
    b.wakes(); b.says(FIRST); b.says(MORE); b.agent.speaks(0, "The plan is short."); assert b.fetched() == []; saved = goon._file().read_text(); goon.reset(); goon._file().write_text(saved)
    assert goon.recover() == 1; time.sleep(1.4); assert b.fetched() == ["The plan is short."] and not goon._file().exists()


def test_a_restart_and_the_whole_answer_still_comes(b):
    b.wakes(); b.says(FIRST); b.says(MORE); b.agent.speaks(0, "The plan is short."); saved = goon._file().read_text(); goon.reset(); goon._file().write_text(saved); goon.recover()
    b.agent.speaks(1, "Short, 90 dollars."); time.sleep(1.4); assert b.fetched() == ["Short, 90 dollars."]


def test_two_processes_say_it_once(b):
    b.wakes(); b.says(FIRST); b.says(MORE); b.agent.speaks(0, "The plan is short."); tag = room.split(b.agent.asked[0]["to"])[1]
    [goon._say_held(PHONE, tag, [{"text": "The plan is short."}]) for _ in range(2)]; assert b.fetched() == ["The plan is short."]


def test_silent_mode_while_held(b, monkeypatch):
    b.wakes(); b.says(FIRST); b.says(MORE); b.agent.speaks(0, "The plan is short."); monkeypatch.setattr(speak, "_silenced", lambda d, t, s: b.heard.append(("telegram", t)) or {})
    from omi_pipeline import mode
    monkeypatch.setattr(mode, "speech_allowed", lambda *a, **k: False); time.sleep(0.9); assert b.heard == [("telegram", "The plan is short.")] and b.fetched() == []


@pytest.mark.parametrize("first,whole,half,want", [
    (FIRST, f"{FIRST} {MORE}", False, MORE), (FIRST, FIRST, False, None), (FIRST, f"{FIRST} Did you feed the dog?", False, None), ("Pull up the", "Pull up the Bob plan.", True, "Bob plan."),
    ("Tell me about the plan", "Tell me about a plan and what it costs", False, "and what it costs"), ("What time is it?", "The dog is in the garden and wants food", False, None), ("", "and so on", False, None)])
def test_does_it_go_on(first, whole, half, want):
    assert goon.rest(first, whole, half) == want


# --- the review of 2026-12-25
@pytest.mark.parametrize("state", ["rendering", "cancelled", "playing"])
def test_he_goes_on_while_the_receiver_gets_the_first_answer(b, monkeypatch, state):
    """Still being rendered, or cancelled because he spoke again: NOT said. Only once the clip is on its way it counts as said."""
    from omi_pipeline import aloud
    told, jobs = [], []; monkeypatch.setattr(aloud, "for_worn", lambda d, t=None: {"room": "Loft"}); monkeypatch.setattr(speak, "_instead", lambda i, why: told.append(why))
    monkeypatch.setattr(aloud, "start", lambda t, text, done, told=False, may=None: jobs.append((text, done, may)))
    b.wakes(); b.says(FIRST); b.agent.speaks(0, "The plan is short.")
    if state == "playing": assert jobs[0][2]()
    if state == "cancelled": jobs[0][1]("overtaken", time.time(), time.time())
    b.says(MORE); p = b.agent.asked[1]["prompt"]; assert ("already said aloud" in p) == (state == "playing") and ("NOT said aloud" in p) == (state != "playing")
    if state != "cancelled": assert jobs[0][2]() == (state == "playing"); jobs[0][1]("said" if state == "playing" else "overtaken", time.time(), time.time()); assert told == []
    b.agent.speaks(1, "90 dollars."); assert [j[0] for j in jobs] == ["The plan is short.", "90 dollars."]


def test_the_real_path_to_the_receiver(b, monkeypatch):
    """With aloud.py itself: he goes on during the rendering, and no clip goes out."""
    from omi_pipeline import aloud, clips
    sent = []; gate = threading.Event(); t = {"room": "Loft", "player": "media_player.ma", "volume": "media_player.rx", "level": 0.75}
    monkeypatch.setattr(aloud, "for_worn", lambda d, x=None: dict(t)); monkeypatch.setattr(aloud, "ready", lambda *a: gate.wait(3)); monkeypatch.setattr(aloud, "usable", lambda r: True); monkeypatch.setattr(clips, "let_through", lambda p: False)
    monkeypatch.setattr(duck, "hold_voice", lambda *a, **k: "k"); monkeypatch.setattr(duck, "release_voice", lambda *a: None); monkeypatch.setattr(duck, "before_clip", lambda *a: None); monkeypatch.setattr(haact, "call", lambda d, s, data, **k: sent.append(data["message"]) or {"ok": True})
    b.wakes(); b.says(FIRST); b.agent.speaks(0, "The plan is short."); b.says(MORE); assert "NOT said aloud" in b.agent.asked[1]["prompt"]; gate.set(); time.sleep(0.2); assert sent == []
    b.agent.speaks(1, "90 dollars."); time.sleep(0.2); assert sent == ["90 dollars."]


def test_an_action_that_is_still_running(b, monkeypatch):
    """Was: after 12 s the agent got an empty first part, and did it again."""
    did, gate = [], threading.Event(); monkeypatch.setenv("OMI_FIRST_PART_S", "0.2"); monkeypatch.setattr(haact, "enabled", lambda: True); monkeypatch.setattr(haact, "classify", lambda q: {"q": q} if q.startswith("Open the") else None)
    monkeypatch.setattr(haact, "fast", lambda c, **k: did.append(c["q"]) or gate.wait(5) and {"handled": True, "ok": True, "spoken": "It is open.", "service": "cover.open_cover", "entities": ["cover.x"]})
    join = threading.Thread.join; monkeypatch.setattr(threading.Thread, "join", lambda self, t=None: join(self, min(t or 0.6, 0.6)))
    b.wakes(); b.says("Open the blinds."); b.says("And tell me when they are open."); end = time.time() + 3
    while not b.agent.asked and time.time() < end: time.sleep(0.02)
    p = b.agent.asked[0]["prompt"]; gate.set(); assert did == ["Open the blinds."] and '"Open the blinds."' in p and "still busy doing the first part" in p


def test_an_unrelated_line_does_not_throw_the_held_answer_away(b):
    b.wakes(); b.says(FIRST); b.says(MORE); b.agent.speaks(0, "The plan is short."); speak.enqueue(PHONE, "Your download is ready."); assert b.fetched() == ["Your download is ready."]; time.sleep(0.9); assert b.fetched() == ["The plan is short."]


@pytest.mark.parametrize("line", ["One moment.", "Okay, let me check.", "Just a second, I'm looking that up.", "Working on it."])
def test_one_moment_is_no_answer(b, line):
    b.wakes(); b.says(FIRST); b.says(MORE); b.agent.speaks(0, "The plan is short."); b.agent.speaks(1, line); assert b.fetched() == [line]; time.sleep(0.9); assert b.fetched() == ["The plan is short."]


@pytest.mark.parametrize("line", ["One moment in 1969 changed everything, and it was watched by six hundred million people.", "It costs 90 dollars.", "Looking good: it costs 90 dollars and takes two weekends of work."])
def test_and_an_answer_is_one(b, line):
    b.wakes(); b.says(FIRST); b.says(MORE); b.agent.speaks(0, "The plan is short."); b.agent.speaks(1, line); b.fetched(); time.sleep(0.9); assert b.fetched() == []


def test_the_agent_fails_on_the_whole(b, monkeypatch):
    b.wakes(); b.says(FIRST); b.piece("And what it costs with the"); b.check(b.t + 0.2); b.agent.speaks(0, "The plan is short.")
    real = b.agent.answer; monkeypatch.setattr(b.agent, "answer", lambda *a: real(*a) or (_ for _ in ()).throw(OSError("gone"))); b.says("new lamps."); assert b.fetched() == ["The plan is short."]; time.sleep(0.8); assert b.fetched() == []


def test_the_agent_fails_and_nothing_is_held(b, monkeypatch):
    b.wakes(); b.says(FIRST); monkeypatch.setattr(b.agent, "answer", lambda *a: (_ for _ in ()).throw(OSError("gone"))); b.says(MORE); assert b.fetched() == ["Sorry, I couldn't get an answer just now."]


def test_the_other_process_had_the_answer(b):
    """Deploy: the old process has said the whole answer and taken the held one out of the file."""
    b.wakes(); b.says(FIRST); b.says(MORE); b.agent.speaks(0, "The plan is short."); goon._file().unlink(); time.sleep(0.9); assert b.fetched() == []


def test_a_mode_command_is_told(b, monkeypatch):
    from omi_pipeline import mode
    monkeypatch.setattr(mode, "handle_command", lambda q, **k: {"action": "guests_on", "mode": "normal"} if q == "Turn on guest mode." else None)
    b.wakes(); b.says("Turn on guest mode."); b.says("And tell me what is next."); assert "a mode command (guests_on)" in b.agent.asked[0]["prompt"]


@pytest.mark.parametrize("text,half", [("Tell me what this is for.", False), ("I want to know who this belongs to.", False), ("Tell me what this is for", True), ("Tell me about the", True), ("Set a timer for.", True), ("Tell me what is in the.", True)])
def test_a_question_inside_a_sentence(text, half):
    assert recent.cut_off(text) == half
