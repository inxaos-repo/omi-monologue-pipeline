"""Collect-only trial: what is written down, what isn't, and that it can't touch anything. Example sentences are made up, the cases are real."""
import json
import os
import stat
import time
import urllib.error

import pytest

from omi_pipeline import guests, ledger, mode, screens, speak, voiceguard
from omi_pipeline import thinkaloud as T

T0 = 1_798_250_000.0  # 2026-12-25
NONE = {"c": "none", "p": 0.05}


def bob(**kw):
    return {"c": "bob", "p": 0.9, "kind": "request", "target": "board", "meaning": "Swap two steps.", "sure": 0.9, "ask": False,
            "needed": False, "question": "", "urgent": False, "prev": False, **kw}


class Claude:
    def __init__(self):
        self.checks, self.same, self.judge = {}, True, {"v": "right", "err": ""}
        self.seen, self.fail = [], None

    def __call__(self, model, system, user, timeout):
        assert timeout <= 20
        self.seen.append((system, user))
        if self.fail:
            raise self.fail
        if system is T.SYSTEM:
            last = user.rsplit("LAST piece", 1)[1]
            out = next((v for k, v in self.checks.items() if k in last), NONE)
        else:
            out = {"same": self.same} if system is T.SAME_SYSTEM else self.judge
        return (out if isinstance(out, str) else json.dumps(out)), {"input_tokens": 1000, "output_tokens": 100}

    def n(self, system):
        return sum(s is system for s, _ in self.seen)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path / "intake"))
    monkeypatch.setenv("OMI_THINK_ALOUD_DIR", str(tmp_path / "think"))
    for k in ("OMI_SCREENS_URL", "OMI_SCREENS_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    (tmp_path / "intake").mkdir()
    (tmp_path / "archive").mkdir()

    def never(*a, **k):
        raise AssertionError("the trial did something")
    for m, f in ((voiceguard, "telegram_send"), (speak, "enqueue"), (screens, "_clear"), (ledger, "claim"), (ledger, "admit")):
        monkeypatch.setattr(m, f, never)
    clock = [T0]
    monkeypatch.setattr(T.time, "time", lambda: clock[0])
    c = Claude()
    t = T.Trial(tmp_path / "archive", now=lambda: clock[0], call=c, inline=True)

    class Env:
        trial, claude, path = t, c, tmp_path

        def say(self, text, at=0.0, length=45.0, name=None, **kw):
            start = T0 + at
            clock[0] = max(clock[0], start + length + 2)
            name = name or f"omi-omi-phone-{start:.0f}"
            t.piece({"name": name, "start": start, "end": start + length, "ready": clock[0], "device": "omi-phone", "transcript": text, **kw})
            return name

        def send(self, text, at):
            clock[0] = max(clock[0], T0 + at)
            t.telegram(text, T0 + at)

        def to(self, at):
            clock[0] = T0 + at
            t.tick()

        def day(self):
            return t.store.day(T0)

        def files(self):
            return "".join(f.read_text() for f in (tmp_path / "think").iterdir())
    return Env()


# ---- the evening of 12-25
def test_1812_add_a_step_is_caught_and_only_written_down(env):
    env.claude.checks["one more next step"] = bob(meaning="Add a next step to the basket plan: check all three side by side.")
    n = env.say("Also, let's update the basket plan and add one more next step, check all three of them side by side.")
    env.to(100)
    assert not env.day()["items"]  # he may still be correcting it on the phone
    env.to(170)
    it = env.day()["items"][n]
    assert it["status"] == "caught" and it["would"] == "do it (board) and say so in Telegram"
    assert it["meaning"].startswith("Add a next step") and it["delay_s"] == 2.0


def test_1816_swap_two_steps(env):
    env.claude.checks["swap steps"] = bob(meaning="Swap steps 12 and 13.")
    n = env.say("Oh, let's swap steps 12 and 13 because I'm not going to wait for step 13.")
    env.to(200)
    assert env.day()["items"][n]["would"].startswith("do it (board)")


def test_1818_correction_right_after_bob_did_something(env):
    env.claude.checks["renumber"] = bob(kind="answer", meaning="The steps were swapped but not renumbered.")
    n = env.say("Yes, but you didn't renumber them.", length=10)
    env.to(200)
    assert env.day()["items"][n]["would"] == "take the answer"


def test_dictated_message_corrected_by_hand_is_not_a_new_request(env):
    env.claude.checks["Kala Dan"] = bob(target="plans", meaning="Restart the server Caladan tonight.")
    n = env.say("Please restart the Kala Dan server tonight comma after the backup finished period")
    env.send("Please restart the Caladan server tonight, after the backup has finished.", 90)
    env.to(200)
    d = env.day()
    it = d["items"][n]
    assert it["status"] == "in Telegram" and it["would"] == "nothing" and it["sent_after_s"] == 45.0
    assert it["meaning_was"] == "right" and "relevant" not in d["counts"]
    assert d["counts"]["in Telegram, noticed"] == 1


def test_the_check_never_sees_the_message_it_is_compared_with(env):
    env.send("What is on the list for tomorrow?", -400)
    env.send("Please restart the Caladan server tonight, after the backup has finished.", 20)  # sent before the 45 s piece ended
    env.claude.checks["restart"] = bob()
    env.say("Please restart the Caladan server tonight comma after the backup finished")
    q = next(u for s, u in env.claude.seen if s is T.SYSTEM)
    assert "list for tomorrow" in q and "has finished" not in q
    env.to(200)
    assert next(u for s, u in env.claude.seen if s is T.JUDGE_SYSTEM).count("has finished") == 1


def test_word_for_word_is_right_without_asking(env):
    env.claude.checks["ECAS"] = bob(kind="question", target="lookup", meaning="Is the ecaz image ready?")
    n = env.say("Is the ECAS image ready yet?")
    env.send("Is the ecaz image ready? And the other one?", 60)
    env.claude.judge = {"v": "wrong", "err": "name"}
    env.to(200)
    assert env.day()["items"][n]["meaning_was"] == "right" and env.claude.n(T.JUDGE_SYSTEM) == 0


def test_corrected_for_minutes_then_sent(env):
    env.claude.checks["third basket"] = bob()
    n = env.say("Put the third basket on the printer once the small ones are done")
    env.to(170)
    assert env.day()["items"][n]["status"] == "caught"
    env.send("Put the third basket on the printer when the small ones are done.", 700)
    env.to(710)
    it = env.day()["items"][n]
    assert it["status"] == "in Telegram" and it["late"] and it["would"] == "nothing" and env.day()["counts"]["relevant"] == 0


def test_rewritten_message_is_matched_by_meaning_and_asked_once(env):
    env.claude.checks["speaker upstairs"] = bob()
    n = env.say("So the speaker upstairs keeps losing its connection whenever music starts, maybe we look at that")
    env.send("Please check why the Loft speaker drops off when music starts.", 80)
    env.to(200)
    assert env.day()["items"][n]["status"] == "in Telegram" and env.claude.n(T.SAME_SYSTEM) == 1


def test_same_topic_but_another_thought_stays_new_and_is_not_asked_again(env):
    env.claude.same = False
    env.claude.checks["speaker upstairs"] = bob()
    n = env.say("So the speaker upstairs keeps losing its connection whenever music starts, maybe we look at that")
    env.send("Please check why the Loft speaker drops off when music starts.", 80)
    for at in range(170, 2000, 30):
        env.to(at)
    assert env.day()["items"][n]["status"] == "caught" and env.claude.n(T.SAME_SYSTEM) == 1


def test_dictated_but_never_sent_is_no_request(env):
    env.claude.checks["order"] = bob(target="spend")
    n = env.say("Bob comma could you order two more of those question mark")
    env.to(200)
    assert env.day()["items"][n]["status"] == "dictated, waiting"
    env.to(2000)
    it = env.day()["items"][n]
    assert it["status"] == "dictated, not sent" and it["would"] == "nothing" and not it["interrupt"]


def test_dictated_and_not_noticed_counts_against_it(env):
    env.say("Please restart the Caladan server tonight comma after the backup finished")
    env.send("Please restart the Caladan server tonight, after the backup finished.", 60)
    env.to(200)
    d = env.day()
    assert d["counts"]["in Telegram, not noticed"] == 1 and "Caladan" not in env.files()


def test_one_thought_cut_in_two(env):
    env.claude.checks["Server configuration"] = bob(kind="question", target="lookup", prev=True)
    env.say("What about the new servers?", 0)
    n = env.say("Server configuration is what I mean, is that ready", 45)
    env.to(300)
    q = [u for s, u in env.claude.seen if s is T.SYSTEM][-1]
    assert "- What about the new servers?" in q
    assert env.day()["items"][n]["heard"] == "What about the new servers? / Server configuration is what I mean, is that ready"


# ---- what must leave no words behind
def test_work_call_is_only_counted(env):
    env.say("Let's push the quarterly review to Thursday and loop in the vendor about the contract")
    env.to(300)
    assert env.day()["counts"]["none"] == 1 and not env.day()["items"] and "vendor" not in env.files() and "Thursday" not in env.files()


@pytest.mark.parametrize("text,kw,why", [
    ("We'll be right back.", {}, "junk"), ("Thank you for watching. See you next time.", {}, "junk"), ("Ha ha ha ha ha.", {}, "junk"),
    ("Hey Jarvis, turn the lamp off", {}, "other assistant"), ("Hey Bob, what's the weather", {}, "wake word"), ("productions", {"turn": True}, "wake word"),
    ("some line of a song that goes on", {"music": {"title": "x"}}, "music"), ("I sent that to Telegram", {"bob_playback": {"id": 1}}, "Bob"), ("Right there", {}, "too short"),
])
def test_dropped_before_claude(env, text, kw, why):
    env.say(text, **kw)
    env.to(300)
    assert env.day()["counts"][f"dropped {why}"] == 1 and not env.claude.seen and not env.day()["items"]


def test_tv_is_left_to_the_check_and_leaves_nothing(env):
    env.say("Detective, the suspect left the building before midnight, and nobody saw him again")
    env.to(300)
    assert env.day()["counts"]["none"] == 1 and "suspect" not in env.files()


def test_bobs_answer_from_a_room_speaker(env):
    (env.path / "intake" / "voice-answers.jsonl").write_text(json.dumps(
        {"ts": T0 - 5, "device": "voice-pe", "kind": "fast", "question": "how is the print doing", "spoken": "The print is at eighty percent and needs another hour."}) + "\n")
    env.say("The print is at 80 percent and needs another hour.", length=10)
    assert env.day()["counts"] == {"pieces": 1, "dropped Bob": 1} and not env.claude.seen


def test_short_answer_counts_while_they_talk(env):
    env.claude.checks["option C"] = bob(kind="answer", meaning="He picks option C.")
    env.send("Which options do we have for the shelf?", -60)
    n = env.say("option C", length=10)
    env.to(200)
    assert env.day()["items"][n]["would"] == "take the answer"


def test_someone_else_spoke_the_words_go(env):
    env.claude.checks["dashboard"] = bob()
    n = env.say("We could put the dashboard on the other screen")
    env.to(170)
    assert "other screen" in env.files()
    (env.path / "archive" / f"{n}.chunk.json").write_text(json.dumps({"speaker": "Speaker A", "speaker_confidence": 0.8}))
    env.to(4000)
    assert env.day()["items"][n]["status"] == "probably false alarm" and "other screen" not in env.files()


# ---- off
def test_guest_and_silent_mode_and_not_now(env, monkeypatch):
    env.claude.checks["dashboard"] = bob()
    monkeypatch.setattr(guests, "on", lambda: True)
    env.say("We could put the dashboard on the other screen", 0)
    monkeypatch.setattr(guests, "on", lambda: False)
    (env.path / "intake" / "mode.json").write_text(json.dumps({"mode": "silent", "until": None}))
    env.say("We could put the dashboard on the other screen", 50)
    (env.path / "intake" / "mode.json").write_text(json.dumps({"mode": "silent", "until": T0 + 60}))  # over; nobody told him yet
    assert T.quiet() == "" and mode._read()["mode"] == "silent"  # and the trial leaves that to the pipeline
    assert T.main(["off", "1h"]) == 0
    env.say("We could put the dashboard on the other screen", 100)
    assert env.day()["counts"] == {"paused": 3} and not env.claude.seen and not env.trial.mem
    assert T.main(["on"]) == 0
    env.say("We could put the dashboard on the other screen", 150)
    assert env.claude.n(T.SYSTEM) == 1


def test_unreadable_switch_means_off(env):
    (env.path / "think" / "switch.json").write_text("{")
    assert env.trial.store.off(T0)


def test_off_by_default_starts_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("OMI_THINK_ALOUD", raising=False)
    monkeypatch.setenv("OMI_THINK_ALOUD_DIR", str(tmp_path / "none"))
    assert T.start(tmp_path) is None and T._q is None and not (tmp_path / "none").exists()
    T.offer({"transcript": "x"}, "n")
    T.offer_telegram("x", 1.0)


def test_three_days_then_over_then_deleted_and_it_does_not_start_again(env):
    env.claude.checks["dashboard"] = bob()
    env.say("We could put the dashboard on the other screen")
    env.to(170)
    again = T.Trial(env.path / "archive", now=lambda: T0 + 86400, call=env.claude, inline=True)
    assert again.store.state["ends"] == T0 + 3 * 86400  # a restart doesn't make it longer
    calls = len(env.claude.seen)
    env.say("We could put the dashboard on the other screen", 3 * 86400 + 10)
    assert len(env.claude.seen) == calls
    env.to(9 * 86400)
    assert "other screen" in env.files()
    env.to(10 * 86400 + 3600)
    assert [f.name for f in (env.path / "think").iterdir()] == ["state.json"] and env.trial.store.state["seen"] == []
    assert T.Trial(env.path / "archive", now=lambda: T0 + 11 * 86400, call=env.claude, inline=True).running() is False


def test_switched_off_for_good_still_deletes(env):
    env.claude.checks["dashboard"] = bob()
    env.say("We could put the dashboard on the other screen")
    env.to(170)
    assert T.Store(T.root()).purge(T0 + 10 * 86400 + 1) and "other screen" not in env.files()


# ---- Claude and bugs
def test_claude_failure_one_retry_no_words_and_never_again(env):
    env.claude.fail = TimeoutError("slow")
    env.say("We could put the dashboard on the other screen", name="p1")
    assert len(env.claude.seen) == 2
    for at in (60, 170, 900, 1900, 3000):
        env.to(at)
    env.claude.fail = None
    env.say("We could put the dashboard on the other screen", name="p1")  # the same piece comes in again
    d = env.day()
    assert len(env.claude.seen) == 2 and d["counts"]["not checked"] == 1 and d["counts"]["Claude failed"] == 1 and "dashboard" not in env.files()


def test_refused_request_is_not_retried(env):
    env.claude.fail = urllib.error.HTTPError("u", 400, "bad", {}, None)
    env.say("We could put the dashboard on the other screen")
    assert len(env.claude.seen) == 1


def test_same_piece_after_a_restart_is_not_checked_again(env):
    env.say("We could put the dashboard on the other screen", name="p1")
    t2 = T.Trial(env.path / "archive", now=lambda: T0 + 100, call=env.claude, inline=True)
    t2.piece({"name": "p1", "start": T0, "end": T0 + 45, "transcript": "We could put the dashboard on the other screen"})
    assert env.claude.n(T.SYSTEM) == 1


@pytest.mark.parametrize("raw", ["no idea", "[1,2]", '{"c":"BOB","p":"x"}', '{"c":"bob"}'])
def test_strange_replies_collect_nothing(env, raw):
    env.claude.checks["dashboard"] = raw
    env.say("We could put the dashboard on the other screen")
    env.to(300)
    assert not env.day()["items"]


def test_words_from_the_microphone_or_the_model_cannot_choose_an_action():
    v = T.verdict('{"c":"bob","p":7,"kind":"run","target":"rm -rf","meaning":"x","sure":1,"ask":false}')
    assert v["target"] == "other" and v["kind"] == "thought" and v["p"] == 1.0 and T.would(v) == "collect"


def test_a_full_or_broken_queue_never_reaches_the_pipeline(monkeypatch):
    class Full:
        def put_nowait(self, x):
            raise RuntimeError
    monkeypatch.setattr(T, "_q", Full())
    T.offer({"transcript": "x"}, "n")
    T.offer_telegram("x", 1.0)
    assert ledger.telegram("hello there", 5.0, [])["dictation"] is False


# ---- what a later step would do
@pytest.mark.parametrize("kw,want", [
    ({}, "do it (board) and say so in Telegram"), ({"target": "device"}, "ask in Telegram first"), ({"target": "music"}, "ask in Telegram first"),
    ({"target": "message"}, "ask in Telegram first"), ({"target": "delete"}, "ask in Telegram first"), ({"target": "spend"}, "ask in Telegram first"),
    ({"target": "other"}, "ask in Telegram first"), ({"ask": True}, "ask in Telegram first"), ({"sure": 0.5}, "ask in Telegram first"),
    ({"kind": "question", "target": "none"}, "answer in Telegram"), ({"kind": "thought"}, "collect"), ({"p": 0.7}, "collect"), ({"c": "work"}, "collect"),
])
def test_would(kw, want):
    assert T.would(bob(**kw)) == want


def test_interrupts_only_when_the_next_steps_depend_on_it_and_once(env):
    q = "Check all three on which row?"
    env.claude.checks["side by side"] = bob(ask=True, needed=True, sure=0.4, question=q)
    env.claude.checks["whatever"] = bob(kind="thought", ask=True, needed=False, sure=0.2, question="Which one?")
    a = env.say("Then check all three side by side on the row", 0)
    b = env.say("Yes all three side by side on that row", 60)
    c = env.say("and the whatever thing", 120)
    env.to(400)
    its = env.day()["items"]
    assert its[a]["interrupt"].startswith("not understood") and its[a]["question"] == q
    assert its[b]["interrupt"] == "" and its[c]["interrupt"] == ""


def test_said_again_with_the_wake_word_is_a_miss(env):
    n = env.say("swap steps twelve and thirteen on the plan")
    env.to(170)
    (env.path / "intake" / "voice-answers.jsonl").write_text(json.dumps({"ts": T0 - 900, "device": "omi-phone", "kind": "fast", "question": "old one"}) + "\n")
    env.to(200)
    with (env.path / "intake" / "voice-answers.jsonl").open("a") as f:
        f.write(json.dumps({"ts": T0 + 240, "device": "omi-phone", "kind": "fast", "question": "swap steps twelve and thirteen"}) + "\n")
    env.to(260)
    it = env.day()["items"][n]
    assert it["status"] == "probably missed" and "thirteen" not in (env.path / "think" / f"{T.day_of(T0)}.json").read_text()


def test_pointing_bob_to_the_omi_is_a_miss(env):
    n = env.say("swap steps twelve and thirteen on the plan")
    env.to(170)
    env.send("Go check the Omi for my instructions", 200)
    assert env.day()["items"][n]["why"] == "he pointed Bob to the Omi"


# ---- results
def test_report_and_marks(env, capsys):
    env.claude.checks["swap steps"] = bob()
    env.claude.checks["Kala Dan"] = bob(meaning="Stop Caladan.")
    env.claude.judge = {"v": "wrong", "err": "Name!"}
    n = env.say("Oh, let's swap steps 12 and 13 because I won't wait")
    env.say("Please restart the Kala Dan server tonight after the backup finished", 60)
    env.send("Please restart the Caladan server tonight, after the backup finished.", 130)
    env.to(400)
    day = T.day_of(T0)
    before = env.files()
    assert T.main(["report", "--day", day]) == 0
    out = capsys.readouterr().out
    assert "CAUGHT, new: 1" in out and "NOTICED (dictated messages as the test): 1 of 1" in out
    assert "right 0, incomplete 0, wrong 1 of 1" in out and "wrong but sure (0.8 or more, not asking): 1" in out and "mistakes: name 1" in out
    assert "swap" not in out and "$0.0" in out and env.files() == before
    T.main(["report", "--day", day, "--text"])
    assert "swap steps 12" in capsys.readouterr().out
    assert T.main(["mark", n, "wrong"]) == 0 and T.main(["mark", "nope", "wrong"]) == 1
    capsys.readouterr()
    T.main(["report", "--day", day])
    assert "marked wrong 1" in capsys.readouterr().out


def test_private_files(env):
    env.claude.checks["swap steps"] = bob()
    env.say("let's swap steps 12 and 13")
    env.to(170)
    d = env.path / "think"
    assert stat.S_IMODE(d.stat().st_mode) == 0o700 and all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in d.iterdir())


def test_nothing_he_said_in_the_log(env, capsys):
    env.claude.fail = RuntimeError("secret words")
    env.say("let's swap steps 12 and 13")
    env.to(300)
    e = capsys.readouterr().err
    assert "[omi-think]" in e and "swap" not in e and "secret" not in e


def test_the_child_process_starts_takes_a_piece_and_stops(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_THINK_ALOUD", "1")
    monkeypatch.setenv("OMI_THINK_ALOUD_DIR", str(tmp_path / "think"))
    monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)  # so it can't reach Claude: the check fails and is counted
    p = T.start(tmp_path)
    try:
        t0 = time.time()
        T.offer({"transcript": "We'll be right back.", "start": t0 - 10, "end": t0}, "omi-x")
        while time.time() - t0 < 30 and not list((tmp_path / "think").glob("20*.json")):
            time.sleep(0.1)
        d = json.loads(next((tmp_path / "think").glob("20*.json")).read_text())
        assert d["counts"] == {"pieces": 1, "dropped junk": 1} and p.pid != os.getpid()
    finally:
        p.terminate()
        p.join(5)
        monkeypatch.setattr(T, "_q", None)
