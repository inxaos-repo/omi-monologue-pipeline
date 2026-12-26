"""Hey Bob spoken answers (issue #49). Off unless OMI_ANSWER_ENABLED=1.

Flow, per device, run after every transcribed chunk and by a 1 s ticker:
  recent.find_wake over the last few minutes -> once the question is complete (see ready():
  an empty follow-up chunk, ~4 s quiet after the newest chunk is transcribed, or a 30 s cap)
  and not yet answered:
  1. voiceguard.classify. "action" -> confirmation request, spoken "needs a Telegram tap", stop.
  2. "read" -> backend.answer(question, context) in a thread. If nothing is back after
     OMI_ANSWER_ACK_S (1.5 s), queue a short in-character "digging" line first.
   Early ack: while the endpoint window is still open, once the newest user chunk has been quiet for
   OMI_WAKE_ACK_QUIET_S (1.5 s) after transcription, ONE digging line is queued right away (check/ack_due).
  Media commands (media.classify) never get a digging line and run at the 1.5 s quiet gap; short
  acks ("Yep.") within OMI_ACK_SUPPRESS_S (8 s) of Bob speaking / a media action are suppressed.
  Backend prompts carry the last 5 min of media actions framed as Bob's own (media_context).
  3. speak.enqueue(device, spoken). Long answers are cut to 1-2 sentences plus "details in
     Telegram" (full text sent to Damon when OMI_TELEGRAM_BOT_TOKEN is set, always kept in
     <intake>/voice-answers.jsonl and GET /v1/voice/answers).

Backends (OMI_ANSWER_BACKEND):
  anthropic (default, interim): direct Messages API call, no tools, read-only system prompt and
      the recent transcript as context. Read-only by construction.
  openclaw: POST <OMI_OPENCLAW_HOOK_URL>/hooks/agent to Bob's gateway. Needs hooks enabled in
      openclaw.json and a read-only "voice" agent (boss approval; see the plan page). The hook
      never returns model text: the agent speaks with its omi__speak MCP tool and its reply goes to
      Telegram; this backend returns None (digging line only if nothing spoken within ACK_S).
      Any hook error falls back to the anthropic backend.
"""
from __future__ import annotations

import json
import os
import random
import re
import sys
import threading
import time
import urllib.request
from pathlib import Path

from . import aloud, clock, trivia, followup, goon, guests, haact, ledger, media, mode, recent, room, roomcal, said, speak, voiceguard, musicmove, where, versions, ownwords
from . import status as qstatus
from . import turns

DIGGING = [
    "Hang on, digging.", "One sec, let me look.", "Give me a moment.", "Checking.",
    "Let me think about that.", "On it, one second.", "Hmm, let me see.", "Looking that up.",
]
ACCEPTED = ["On it.", "On it, one sec.", "Got it, working on it.", "Yep, on it.", "Sure, give me a sec."]
CONFIRM_LINES = [
    "That's an action, so I'll need you to confirm it in Telegram.",
    "I can't do that from voice. Check Telegram to confirm.",
    "Voice is read-only for actions. I've put it in Telegram for you to confirm.",
]

_lock = threading.Lock()
_done: dict[str, float] = {}       # wake key -> handled at
_acked: dict[str, float] = {}      # wake key -> early digging ack spoken at (one per wake)
_inflight: dict[str, dict] = {}    # device -> dispatched turn still inside its grace window (#97)
_ACK_RE = re.compile(r"^(?:yep|yup|yes|yeah|yea|ya|ok|okay|k|cool|nice|great|good|perfect|sure|right|"
                     r"alright|all right|thanks|thank you|thank you bob|thanks bob|cheers|got it|"
                     r"gotcha|awesome|sweet|nope|no|nah|mhm|uh huh|ok thanks|okay thanks|"
                     r"ok cool|okay cool|yep thanks|great thanks|perfect thanks|that's it|thats it)$")
MAIN_SESSION = "agent:main:telegram:direct:321403065"
_stats = {"answered": 0, "confirmations": 0, "errors": 0, "acks": 0, "last": None}


def enabled() -> bool:
    return os.environ.get("OMI_ANSWER_ENABLED", "0").lower() in ("1", "true", "yes", "on")


def _f(name: str, default: str) -> float:
    from . import env
    return env.num(name, default)


# ---------------------------------------------------------------- backends
class AnthropicAnswer:
    def answer(self, question: str, context: str, device: str) -> str | None:
        key = os.environ["ANTHROPIC_API_KEY"]
        model = os.environ.get("OMI_ANSWER_MODEL") or os.environ.get("OMI_ANTHROPIC_MODEL", "claude-sonnet-5-5")
        now = time.strftime("%A %Y-%m-%d %H:%M %Z", time.localtime())
        user = (f"Local time: {now}.\nRecent things Damon said before the question (may be noisy "
                f"speech-to-text):\n{context[-3000:] or '(nothing)'}\n\n"
                + (f"{mc}\n\n" if (mc := media_context(device)) else "") + (f"{log}\n\n" if (log := said.note(question, device)) else "") + f"Question: {question}")
        body = {"model": model, "max_tokens": int(_f("OMI_ANSWER_MAX_TOKENS", "500")),
                "system": voiceguard.room_read_only(room.name(device), not room.is_private(device)) if room.is_room(device)
                else voiceguard.READ_ONLY_SYSTEM,
                "messages": [{"role": "user", "content": user}]}  # no "tools": read-only by construction
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", json.dumps(body).encode(),
                                     {"x-api-key": key, "anthropic-version": "2023-06-01",
                                      "content-type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=_f("OMI_ANSWER_TIMEOUT_S", "25")) as r:
            d = json.loads(r.read())
        return "".join(b.get("text", "") for b in d.get("content", [])).strip() or None


# The gateway sends the final reply to Telegram unless it is exactly NO_REPLY.
FINAL = ("After your tool calls, answer with these 8 characters and nothing else: NO_REPLY\n"
         "   Everything else you write is sent to Damon's Telegram, and he does NOT want a copy of what was just said or done. So write no "
         "thoughts, plans, explanations or recaps, before, between or after tool calls; a sentence followed by NO_REPLY is sent too.\n"
         "   Write a real final reply INSTEAD of NO_REPLY only for: something that needs his OK (it ends with the APPROVAL NEEDED line), "
         "something that failed or wasn't done, an answer you may not say aloud, an answer too long to say, or when nothing could be "
         "spoken. Never use NO_REPLY to hide a failure.")
FINAL_SILENT = "Nothing is spoken now, so your final reply is the answer: it is sent to Damon's Telegram. Write it in full."


def _long() -> str:
    """Short is the rule; a story isn't. The number leaves room, so that the end is said too."""
    return (f"Length: short, as always. Only if they ask for something long (a story, reading something out, a full explanation) this wins over the "
            f"1-3 sentences rule: say all of it aloud, in ONE speak call, at most {speak.max_chars() - 100} characters, with a proper ending.")


class OpenClawAnswer:
    """One Bob voice path: POST /hooks/agent to Bob's gateway as the read-only "voice" agent.

    The agent speaks by calling its omi__speak MCP tool; its final reply (NO_REPLY when all was said or done) is
    delivered to Damon in Telegram. The hook only returns {ok, runId}, so answer() returns None
    ("delegated"). On any hook HTTP/transport error it falls back to AnthropicAnswer."""

    def __init__(self, fallback=None):
        self.fallback = fallback or AnthropicAnswer()

    def room_prompt(self, question: str, context: str, device: str) -> str:
        to = room.reply_device(device)
        speak_step = ("SILENT MODE is on: do NOT call omi__speak; answer in text only." if not mode.speech_allowed() else
                      f"Say the answer with ONE omi__speak call: text = 1-2 short plain sentences, device = \"{to}\". Copy "
                      f"that device exactly (it changes every time) and never use omi-phone. Speak first when you already "
                      f"know the answer: they are waiting and stop listening after about 20 seconds. Always say something, also to a remark or small talk "
                      f"(\"Glad to hear it.\"): without a line the speaker keeps waiting. " + _long())
        shared = not room.is_private(device)
        cal = roomcal.note(question, shared=shared, tools=False)
        handoff = ("6. This is a test turn: never use sessions_send." if room.is_test(device) else
                   f"6. Only for a lookup you can't do yourself (never the calendar), hand off with sessions_send (sessionKey {MAIN_SESSION}), message = "
                   f"\"[Room speaker handoff, speaker NOT verified as Damon] Someone at the {room.name(device)} speaker asked: '<their "
                   f"words>'. Look things up only and report in Telegram. Anything that changes, sends, spends or deletes "
                   f"something: don't do it, ask Damon for his OK in Telegram first.\" Never write that Damon said it.")
        return (f"[ROOM SPEAKER REQUEST]\n{voiceguard.room_rules(room.name(device), shared)}\n\n"
                + (f"{context[-3000:]}\n\n" if context.strip() else "")
                + (f"{mc}\n\n" if (mc := media_context(device)) else "")
                + (f"{cal}\n\n" if cal else "") +
                f"They said (speech-to-text, may be garbled; take the most likely reading): {question}\n\n"
                f"How to answer (these steps win over your AGENTS.md for this request):\n"
                f"1. {speak_step} No 'on it' lines.\n"
                f"2. {FINAL if mode.speech_allowed() else FINAL_SILENT} A real reply starts with who asked (\"{room.name(device)} speaker\").\n"
                f"   An answer you may not say aloud: FIRST call memory_search for it (then sessions_history if needed), always, before you speak. "
                f"Found: say \"I've put that in Telegram\" and write the answer itself in the final reply. You have no mailbox, only notes about some emails, so what "
                + ("you can't find there stays unanswered: say \"I couldn't find that\" and nothing about Telegram; the final reply says what was asked and "
                   f"that you did not find it.\n" if room.is_test(device) else
                   f"you can't find there goes to main Bob (step 6): say \"I've asked for that, it will come in Telegram\", {'final reply NO_REPLY' if mode.speech_allowed() else 'and write that in the final reply'}. "
                   f"If the hand-off fails, say \"I couldn't find that\", nothing about Telegram, and write in the final reply that you did not find it.\n") +
                f"   \"I've put that in Telegram\" is only for an answer you really have and write in your final reply, never for \"not found\".\n"
                f"3. If it depends on earlier conversation you may read the main Telegram session with sessions_history "
                f"(sessionKey {MAIN_SESSION}), but follow the never-say-aloud list.\n"
                f"4. Home control: use omi__ha_call with agent=\"voice\", device=\"{room.split(device)[0]}\" and the turn_id from a "
                f"[Home control: ...] note if there is one. APPROVAL NEEDED means stop: say it needs Damon's OK and end "
                f"your final reply with that line. To show something on a screen: omi__wallach_show with device=\"{room.reply_device(device)}\" (it knows this room's screen; pass screen only if they named one), then say "
                f"what its result says. A camera entity's state is only its video stream; whether a "
                f"printer is printing is in its print sensors (omi__ha_search \"k2 pro print\").\n"
                f"5. Needs Damon's OK: say \"That needs Damon's OK, I've put it in Telegram\" and end your final reply with "
                f"'APPROVAL NEEDED: <exact action>'. Don't hand it to main Bob.\n"
                + handoff)

    def one_prompt(self, question: str, context: str, device: str) -> str:
        """Every speaker, one prompt: only the facts of this turn. What Bob may do and say is in the voice AGENTS.md."""
        shared = not room.is_private(device)
        where = "his phone or pendant" if room.is_personal(device) else f"the {room.name(device)} speaker" if room.is_room(device) else f"the speaker {device}"
        cal = "" if room.is_personal(device) else roomcal.note(question, shared=shared)
        music = musicmove.target(room.music(device) or "")
        screen = room.screen(device)
        return (f"[SPOKEN REQUEST]\n"
                f"From: {where}. Heard by: {'everyone in the room' if shared else 'Damon'}. Speaker verified: no.\n"
                f"Speak to: {'nobody, SILENT MODE is on: answer in text only' if not mode.speech_allowed() else 'device = ' + chr(34) + (room.reply_device(device) if room.is_room(device) else goon.address(device)) + chr(34)}\n"
                + (f"{_long()}\n" if mode.speech_allowed() else "")
                + (f"Music asked for without a room means {music['name']}: "
                   + (f"Music Assistant music plays on {room.player(device)}; " if room.player(device) else "")
                   + f"Spotify goes there with the music_move tool; the volume is {music['volume'][0]}.\n" if music and music.get("volume") else "")
                + (f"Screen in this room: {screen.capitalize()}. That is the one to show things on, or clear, unless they name another.\n" if screen else "")
                + ("Test turn: message nobody, start no helper.\n" if room.is_test(device) else "")
                + (f"\nJust before (noisy speech-to-text):\n{context[-3000:]}\n" if context.strip() else "")
                + (f"\n{mc}\n" if (mc := media_context(device)) else "")
                + (f"\n{log}\n" if (log := said.note(question, device)) else "")
                + (f"\n{cal}\n" if cal else "")
                + ("\nThis may be no request at all. Only if it is clearly noise, a scrap of talk with someone else or a line of a song: do nothing and speak exactly: (nothing)\nIf he could be asking or telling you something (\"It's too dark in here.\", \"I need a reminder ...\"), handle it as usual; if unsure, ask him in one short question.\nNever end without speaking: nobody would know that you are done, and the speaker would say you are still working on it.\n"
                   if room.is_room(device) and (room.doubtful(question) or not versions.request(question)) and not context.strip() else "")
                + f"\nThey said: {question}")

    def prompt(self, question: str, context: str, device: str) -> str:
        if room.one_brain(device):
            return self.one_prompt(question, context, device)
        if room.is_room(device):
            return self.room_prompt(question, context, device)
        return (f"[VOICE REQUEST] {voiceguard.ACTION_SYSTEM}\n\n"
                f"Damon asked this out loud via his Omi pendant (device {device}).\n"
                f"Recent things he said before the question (noisy speech-to-text):\n"
                f"{context[-3000:] or '(nothing)'}\n\n"
                + (f"{mc}\n\n" if (mc := media_context(device)) else "")
                + (f"{log}\n\n" if (log := said.note(question, device)) else "") +
                f"Question: {question}\n\n"
                f"How to answer:\n"
                f"1. SPEED MATTERS (he is waiting, listening): if you can answer from what you already know, "
                f"speak FIRST (step 2) as your very first tool call, before any other tool. Only when the "
                f"question depends on earlier conversation, read the recent main Telegram session with "
                f"sessions_history (sessionKey {MAIN_SESSION}) first.\n"
                + (f"2. SILENT MODE is on: do NOT call omi__speak and never speak; answer in text only.\n"
                   if not mode.speech_allowed() else
                   f"2. Speak the answer by calling the omi__speak tool once with text = 1-2 short plain "
                   f"sentences (no markdown; also for a remark: \"Glad to hear it.\") and device = \"{device}\". Use the tool, never curl or HTTP. {_long()}\n") +
                f"3. {FINAL if mode.speech_allowed() else FINAL_SILENT}\n"
                f"4. If he asked for something, do it: use your own tools, or hand it off to main Bob with "
                f"sessions_send (sessionKey {MAIN_SESSION}) including his words. A short 'On it' was already spoken for you, so "
                f"don't repeat it: speak only the answer or a one-line result. You have no mailbox: for email, hand off, and say it was passed on, "
                f"not that it was answered. Never "
                f"answer 'main Bob can do that from Telegram'. Only messaging/emailing other people, spending, "
                f"deleting/overwriting data and unlock/garage/alarm need his OK: end with 'APPROVAL NEEDED: <action>'.\n"
                f"5. Home control: if the text above has a [Home control: ...] note, do that one Home "
                f"Assistant action with omi__ha_call as the note says (it is logged and gated), then speak a "
                f"one-line confirmation. If it returns APPROVAL NEEDED, say so and end your reply with that line.")

    def answer(self, question: str, context: str, device: str) -> str | None:
        url = os.environ["OMI_OPENCLAW_HOOK_URL"].rstrip("/") + "/hooks/agent"
        body = {"message": self.prompt(question, context, device), "name": "Hey Bob voice",
                "agentId": os.environ.get("OMI_OPENCLAW_AGENT", "voice"),
                "sessionKey": os.environ.get("OMI_OPENCLAW_SESSION_KEY", "hook:voice:damon"),
                "sessionMode": "persistent", "deliver": True,
                "channel": os.environ.get("OMI_OPENCLAW_CHANNEL", "telegram"),
                "to": os.environ.get("OMI_OPENCLAW_TO", "321403065"),
                "timeoutSeconds": int(_f("OMI_OPENCLAW_RUN_TIMEOUT_S", "120"))}
        if room.is_room(device):
            room.agent_running(device)
            body.update(name="Room speaker", sessionKey=room.session_key(device), deliver=not room.is_test(device))
        if room.one_brain(device):  # deliver=True also holds a helper's result back for minutes; Telegram goes through tell_damon
            body["deliver"] = False
            body["agentId"] = room.agent(device)
            if not room.is_personal(device):
                body["sessionKey"] = room.session_key(device)  # a lane of its own, apart from the phone's
            body.pop("channel"), body.pop("to")
        req = urllib.request.Request(url, json.dumps(body).encode(), {
            "Authorization": f"Bearer {os.environ['OMI_OPENCLAW_HOOK_TOKEN']}",
            "Content-Type": "application/json", "Idempotency-Key": f"omi-{device}-{int(time.time() * 1000)}"},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=_f("OMI_OPENCLAW_HOOK_TIMEOUT_S", "10")) as r:
                d = json.loads(r.read() or b"{}")
            if not d.get("ok", True):
                raise RuntimeError(f"hook not ok: {str(d.get('error'))[:120]}")
        except Exception as e:  # HTTPError/URLError/timeouts/bad JSON -> interim direct backend
            _stats["fallbacks"] = _stats.get("fallbacks", 0) + 1
            _stats["last_hook_error"] = f"{type(e).__name__}: {e}"[:200]
            return self.fallback.answer(question, context, device)
        return None  # delegated: the agent speaks via omi__speak and replies in Telegram


BACKENDS = {"anthropic": AnthropicAnswer, "openclaw": OpenClawAnswer}


def backend():
    return BACKENDS[os.environ.get("OMI_ANSWER_BACKEND", "anthropic")]()


def short_ack(text: str) -> bool:
    """'Yep.' / 'ok thanks' / 'got it': <= 3 words, no question mark, from the ack vocabulary."""
    if not text or "?" in text:
        return False
    t = " ".join(re.sub(r"[^a-z' ]+", " ", text.lower().replace("’", "'")).split())
    t = re.sub(r"^(?:hey |hi |ok |okay )?bob\b ?", "", t).strip() or t
    return bool(t) and len(t.split()) <= 3 and bool(_ACK_RE.match(t))


def media_recent(device: str | None = None, now: float | None = None) -> list[dict]:
    """Media actions from voice-answers.jsonl in the last OMI_MEDIA_CONTEXT_S (300 s)."""
    now = now or time.time()
    win = _f("OMI_MEDIA_CONTEXT_S", "300")
    try:
        recs = answers(200)
    except Exception:
        return []
    return [r for r in recs if r.get("kind") == "media" and now - (r.get("ts") or 0) <= win
            and (device is None or r.get("device") == device)]


def media_context(device: str | None = None, now: float | None = None, live: bool = True) -> str:
    """Framing + recent media actions for the backend prompt ('' when none)."""
    now = now or time.time()
    recs = media_recent(device, now)
    if not recs:
        return ""
    lines = []
    for r in recs[-5:]:
        cmd = (r.get("media_cmd") or {}).get("cmd") or r.get("service") or "media"
        ago = int(now - r["ts"])
        s = f"- {ago}s ago Damon said \"{r.get('question')}\" -> you ran {cmd}"
        s += f" ({r['service']})" if r.get("service") else ""
        s += f" on {r.get('entity')}" if r.get("entity") else ""
        s += ": ok" if r.get("ok") else f": FAILED ({r.get('error')})"
        if r.get("track_before"):
            s += f"; was playing {r['track_before']}"
        lines.append(s)
    last = next((r for r in reversed(recs) if r.get("ok") and r.get("entity")), None)
    if live and last:
        st, tr = media.now_playing(last["entity"])
        if st or tr:
            lines.append(f"- right now {last['entity']} is {st or 'unknown'}" + (f", playing {tr}" if tr else ""))
    return ("Recent playback commands. These were YOUR actions (Bob's own voice media control in the "
            "Omi pipeline): answer in first person, e.g. 'I skipped it, now playing X'. Never say you "
            "don't control media or can't tell whether it happened; use these records.\n" + "\n".join(lines))


# ---------------------------------------------------------------- shaping
def _sentences(t: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", t.strip()) if s]


def shape(answer: str) -> tuple[str, str | None]:
    """-> (spoken, details). Spoken is at most ~2 sentences / OMI_ANSWER_SPOKEN_CHARS."""
    answer = re.sub(r"[*_`#>]", "", answer or "").strip()
    head, _, details = answer.partition("---DETAILS---")
    head, details = " ".join(head.split()), details.strip() or None
    limit = int(_f("OMI_ANSWER_SPOKEN_CHARS", "260"))
    if len(head) > limit or len(_sentences(head)) > 2:
        s = _sentences(head)
        short = " ".join(s[:2]) if len(" ".join(s[:2])) <= limit else speak.shorten(s[0] if s else head, limit)
        details = (head + ("\n\n" + details if details else "")).strip()
        head = short
    return head, details


def _log(rec: dict) -> None:
    if rec.get("device"):
        turns.annotate(rec["device"], rec)
    f = Path(os.environ.get("OMI_INTAKE_DIR", "/data/intake")) / "voice-answers.jsonl"
    with _lock:
        f.parent.mkdir(parents=True, exist_ok=True)
        with f.open("a") as fh:
            fh.write(json.dumps(rec) + "\n")


def answers(limit: int = 50) -> list[dict]:
    f = Path(os.environ.get("OMI_INTAKE_DIR", "/data/intake")) / "voice-answers.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()[-limit:] if x.strip()] if f.exists() else []


def _say(device: str, text: str, source: str) -> None:
    speak.enqueue(device, text, source=source)  # splits a long text, and ends an overlong one at a sentence


def _hold_s(wake: dict) -> float:
    """Dictation hold: skipped when the phone's own end-of-utterance closed this turn and no Telegram
    message is in flight (nothing to race); otherwise at most OMI_DICTATION_HOLD_S (0.5 s)."""
    hold = _f("OMI_DICTATION_HOLD_S", "0.5")
    if hold <= 0:
        return 0.0
    eou = wake.get("endpoint_reason") == "eou" or wake.get("eou") or wake.get("early_intent")
    if eou and _f("OMI_DICTATION_EOU_SKIP", "1") and not ledger.telegram_recent(_f("OMI_DICTATION_INFLIGHT_S", "3")):
        return 0.0
    return hold


def _act_and_say(fn, provisional: str | None, device: str, source: str, kind: str | None = None) -> dict:
    """Run a fast-path HA action and speak concurrently: if the action finishes within
    OMI_ACTION_SPEAK_WAIT_S (0.3 s) speak its own confirmation; otherwise speak the provisional ack now
    and, once the action returns, speak a correction only if it failed / was a no-op."""
    box: dict = {}

    def run():
        try:
            box["r"] = fn()
        except Exception as e:  # noqa: BLE001  (execute() never raises; belt and braces)
            box["r"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:200], "spoken": "That didn't work."}

    th = threading.Thread(target=run, daemon=True, name="fast-action")
    th.start()
    th.join(_f("OMI_ACTION_SPEAK_WAIT_S", "0.3"))
    if "r" in box or not provisional:
        th.join()
        turns.mark(device, "action_done")
        r = box["r"]
        _say(device, r["spoken"], source)
        return r
    _say(room.here_tag(device), provisional, source)
    if room.is_room(device):  # its answer is that one line: the speaker must not wait, silent, for the rest (15 s on 2026-12-24)
        turns.annotate(device, {"kind": kind, "spoken": provisional})
        if room.acknowledged(device, kind):
            th.join()
            r = box["r"]
            r["provisional"] = provisional
            if (not r.get("ok") and not r.get("known") and not r.get("already")) or r.get("note"):
                r["after"] = room.after(device, r.get("note") or r["spoken"])
            return r
    th.join()
    turns.mark(device, "action_done")
    r = box["r"]
    r["provisional"] = provisional
    if not r.get("ok") or r.get("already") or r.get("note"):
        _say(device, r.get("note") or r["spoken"], source + "-correction")
    return r


# ---------------------------------------------------------------- core
def _dictated(device: str, key: str | None, rec: dict, stage: str) -> bool:
    """Retroactive cancel: a matching Telegram message (Gboard dictation) landed while this ran."""
    why = key and ledger.cancelled(key)
    if not why:
        return False
    rec.update(kind="dictation", reason=f"telegram-{why}-{stage}")
    _stats["dictation"] = _stats.get("dictation", 0) + 1
    ledger.log("cancel", f"dictation-{stage}", key=key, device=device, text=rec.get("question", "")[:200])
    _log(rec)
    turns.end(device, "dictation")
    return True


def _tg(device: str, text: str, done: bool = False) -> bool:
    if done and room.one_brain(device):
        return False  # simply done and said aloud: no copy
    return not room.is_test(device) and voiceguard.telegram_send(text)


def _needs_ok(device: str, q: str) -> bool:
    if room.one_brain(device):
        return False  # judged by what a tool would do, not by the words: the tools hold what needs an OK
    return voiceguard.room_gated(q) if room.is_room(device) else voiceguard.gated(q)


def _confirm_line(device: str, c: dict) -> str:
    if not room.is_room(device):
        return random.choice(CONFIRM_LINES)
    return "That needs Damon's OK. I've asked him in Telegram." if c.get("telegram") or room.is_test(device) \
        else "That needs Damon's OK, and I couldn't reach him in Telegram."


def handle(device: str, wake: dict, be=None) -> dict:
    """One turn. However it ends, the music comes back: at once when nothing will be said, else when it was said."""
    where.asked(device, str(wake.get("question") or ""))
    rec = None
    try:
        rec = _handle(device, wake, be)
        return rec
    finally:
        if ctl := wake.get("_grace"):
            ctl["rec"] = rec
            ctl["over"].set()
        try:
            if room.is_acknowledged(device):
                pass  # the speaker was free long ago: a dip now belongs to his next question, and ends with that
            elif rec is None or not turns.awaits_voice(device) and (rec.get("kind") != "delegated" or not mode.speech_allowed()):
                from . import duck
                duck.on_turn_end(device)
        except Exception as e:  # noqa: BLE001
            print(f"[duck] end of turn: {e}", flush=True)


def _new_request(device: str, wake: dict) -> None:
    """He asked something new: an answer that still waits is no longer wanted."""
    if str(wake.get("_lkey") or "").endswith(":and"):
        return  # the second half of one sentence
    where.went_on(device)


def _handle(device: str, wake: dict, be=None) -> dict:
    t0 = time.time()
    q = wake["question"]
    rec = {"ts": t0, "device": device, "question": q, "chunk": wake.get("chunk"),
           "detected_at": wake.get("detected_at")}
    if not room.is_private(device):
        rec["shared"] = True  # perhaps a guest: not quoted later as something Damon asked
    tr = turns.start(device, wake, t0)
    tid = tr.get("turn_id")
    if wake.get("ledger"):
        rec["ledger"] = wake["ledger"]
    lk = wake.get("_lkey")
    if lk:
        ledger.bind(lk, (tr or {}).get("turn_id"))
    if wake.get("followup"):
        rec["followup"] = wake["followup"]
        rec["parent_turn_id"] = wake["followup"].get("parent_turn_id")
    hold = _hold_s(wake)  # let a racing Telegram copy of this speech land first (event wait, not a sleep)
    if lk and hold > 0:
        ledger.wait_cancelled(lk, hold)
    if _dictated(device, lk, rec, "before-action") or _graced(wake, rec):
        return rec
    rec["mode"] = mode.current()
    turns.annotate(device, {"mode": rec["mode"]})
    went = wake.get("went_on")
    if went:
        busy = not went["over"].wait(_f("OMI_FIRST_PART_S", "12"))  # the first part reaches the agent first, or has done what it does
    mcmd = None if went or room.is_test(device) else mode.handle_command(
        q, source="room" if room.is_room(device) else "voice", device=device)
    if mcmd:  # "Bob, silent mode" / "no glasses" / "what mode are you in": confirmed in Telegram only
        _new_request(device, wake)
        rec.update(kind="mode", mode_cmd=mcmd.get("action"), mode=mcmd.get("mode", rec["mode"]))
        if mcmd.get("refused"):  # not done, so never "Okay."
            rec["mode_refused"] = "That only works from Telegram." if "Telegram" in mcmd["refused"] else "Guest mode isn't in use yet."
            if not room.is_room(device):
                _say(device, rec["mode_refused"], "voice-mode")
        _stats["mode"] = _stats.get("mode", 0) + 1
        _log(rec)
        return rec
    if not went and not wake.get("expects_reply") and not short_reply(wake) and suppressed(device, wake, t0):  # 'Yep.' right after Bob spoke / a media action: not a question
        rec.update(kind="suppressed", reason="short-ack")
        _stats["suppressed"] = _stats.get("suppressed", 0) + 1
        _log(rec)
        return rec
    if not went:  # else below, once the first answer is taken back
        _new_request(device, wake)
    mm = musicmove.classify(q) if not went and musicmove.enabled() and haact.enabled() else None
    here = musicmove.target(room.music(device) or "") if not went and musicmove.enabled() and haact.enabled() else None
    own = room.player(device)
    if here and not mm and (media.classify(q) or {}).get("cmd") == "play" and (haact.state_of(own) or {} if own else {}).get("state") not in ("playing", "paused") and not media.to_resume(q):
        # "play some music" in a room with its own receiver, and nothing there or paused by voice to go on with
        mm = {"action": "music_move", **here}
    if mm:  # 'play in the media room' / 'move the music to the loft': Spotify source switch, no LLM
        turns.mark(device, "dispatch")
        r = _act_and_say(lambda: musicmove.execute(mm, device=device, turn_id=tid, transcript=q),
                         musicmove.first_words(mm), device, "voice-music-move", kind="music_move")
        tg = False if r.get("after") or r.get("known") else _tg(  # he was told already, or ended it himself
            device, f"🎵 {q} -> {r.get('source') or mm['source']}: {'ok' if r['ok'] else r.get('error')}", done=r['ok'])
        rec.update(kind="music_move", music_cmd=mm, ok=r["ok"], error=r.get("error"), spoken=r["spoken"], service=r.get("service"), after=r.get("after"),
                   telegram=tg, answer_latency_s=round(time.time() - t0, 2))
        _stats["music_move"] = _stats.get("music_move", 0) + 1
        _log(rec)
        _stats["last"] = {k: rec.get(k) for k in ("ts", "kind", "answer_latency_s", "ack")}
        return rec
    mc = None if went else wake.get("media_cmd") or _media(q)
    if mc:  # voice media transport control: act on HA directly, no LLM round-trip
        turns.mark(device, "dispatch")
        def _media_run():
            if mc.get("cmd") in media.VOLUME:
                from . import duck  # the command owns the volume now: un-duck first, no later restore
                duck.release_for_volume(device)
            return media.execute(mc, device=device, turn_id=tid, transcript=q,
                                 room_player=own, volume_player=here["volume"][0] if here and here.get("volume") else None)
        r = _act_and_say(_media_run, None, device, "voice-media")  # "Skipped." only once Home Assistant has done it
        if r.get("already"):
            ledger.already_done(wake.get("ledger"), r["already"])
        rec.update(kind="media", media_cmd=mc, ok=r["ok"], service=r.get("service"), entity=r.get("entity"),
                   data=r.get("data"), track_before=r.get("track_before"), error=r.get("error"), spoken=r["spoken"])
        turns.annotate(device, rec)  # before Telegram: the turn closes as soon as the answer was heard, and then lost its result
        rec["telegram"] = _tg(device, f"🎙️ {q} -> {r.get('service') or 'media'} "
                                      f"{r.get('entity') or ''}: {'ok' if r['ok'] else r.get('error')}", done=r['ok'])
        rec["answer_latency_s"] = round(time.time() - t0, 2)
        _stats["media"] = _stats.get("media", 0) + 1
        _log(rec)
        _stats["last"] = {k: rec.get(k) for k in ("ts", "kind", "answer_latency_s", "ack")}
        return rec
    sc = qstatus.classify(q) if not went and qstatus.enabled() and haact.enabled() else None
    if sc:  # read-only quick status ("what's playing", "is the media room tv on"): no LLM round-trip
        spoken = qstatus.answer(sc, device=device)
        if spoken:
            _say(device, spoken, "voice-status")
            rec.update(kind="status", status_cmd=sc, spoken=spoken, answer_latency_s=round(time.time() - t0, 2))
            _stats["status"] = _stats.get("status", 0) + 1
            turns.annotate(device, rec)
            _log(rec)
            _stats["last"] = {k: rec.get(k) for k in ("ts", "kind", "answer_latency_s", "ack")}
            return rec
    hc = haact.classify(q) if not went and haact.enabled() else None
    if (not went and not hc and wake.get("endpoint_reason") in ("silence", "max", "eou") and fragment(q) and not short_reply(wake)
            and os.environ.get("OMI_DROP_FRAGMENTS", "1") not in ("0", "false", "no")):
        # truncated half-sentence ("turn off the", "can you") that never finished: a whole agent turn
        # on it is slow and useless; ask once to repeat instead
        _say(device, "Sorry, I missed the end of that.", "voice-fragment")
        rec.update(kind="fragment", spoken="Sorry, I missed the end of that.",
                   answer_latency_s=round(time.time() - t0, 2))
        _stats["fragment"] = _stats.get("fragment", 0) + 1
        turns.annotate(device, rec)
        _log(rec)
        return rec
    triv = None if hc or went else trivia.answer(q)
    if triv:  # "what time is it?": answer locally, no agent round-trip
        turns.mark(device, "dispatch")
        _say(device, triv, "voice-fast")
        rec.update(kind="fast", spoken=triv, answer_latency_s=round(time.time() - t0, 2))
        _stats["fast"] = _stats.get("fast", 0) + 1
        turns.annotate(device, {**rec, "path": "fast"})
        _log(rec)
        return rec
    ha_hint = ""
    if hc:  # direct home control (lights/switch/climate/scene/cover): act on HA, no LLM round-trip
        turns.mark(device, "dispatch")
        r = haact.fast(hc, device=device, turn_id=tid, transcript=q, source_event=wake.get("ledger"))
        if r.get("handled"):
            turns.mark(device, "action_done")
            _say(device, r["spoken"], "voice-ha")
            tg = _tg(device, f"🏠 {q} -> {r.get('service')} {', '.join(r.get('entities') or [])}: "
                                          f"{r.get('already') or ('ok' if r['ok'] else r.get('error'))}", done=r['ok'])
            rec.update(kind="ha_done" if r.get("already") else "ha", ha_cmd=hc, ok=r["ok"], service=r.get("service"),
                       entities=r.get("entities"), data=r.get("data"), context_id=r.get("context_id"),
                       already=r.get("already"), error=r.get("error"), spoken=r["spoken"], telegram=tg,
                       answer_latency_s=round(time.time() - t0, 2))
            _stats["ha"] = _stats.get("ha", 0) + 1
            turns.annotate(device, rec)
            _log(rec)
            _stats["last"] = {k: rec.get(k) for k in ("ts", "kind", "answer_latency_s", "ack")}
            return rec
        rec.update(ha_cmd=hc, ha_fallback=r.get("fallback_reason"))
        turns.annotate(device, {"kind": "answer", "ha_cmd": hc, "ha_fallback": r.get("fallback_reason")})
        _stats["ha_fallback"] = _stats.get("ha_fallback", 0) + 1
        ha_hint = (f"\n[Home control: the fast path could not do this ({r.get('fallback_reason')}). Do it with the "
                   f"omi__ha_call tool, agent=\"voice\", turn_id=\"{tid}\", device=\"{device}\". Use omi__ha_search "
                   f"to find the entity. "
                   + ("If it returns APPROVAL NEEDED, send a card.]" if room.one_brain(device) else
                      "Unlock, garage open, alarm disarm and deletes return APPROVAL NEEDED: say that and stop.]"))
    if not hc and musicmove.looks_like_move(q):  # 09:48: agent only ha_search'd and never moved the music
        ha_hint = (ha_hint or "") + (
            f"\n[Music move: this asks to move his music somewhere. Call the omi__music_move tool with "
            f"target=<place> (one of: {', '.join(musicmove.target_names())}), turn_id=\"{tid}\", "
            f"device=\"{device}\". Do not search entities first; if the place is unclear, ask where. "
            f"His phone is a place like any other, and in the car it plays there: say what the tool answers, never that you can't.]")
    be = be or backend()
    # The action-capable gateway agent handles ordinary actions itself; only the hard-gated ones
    # (other people, money, deletes, unlock/garage/alarm) and toolless backends get a confirmation.
    asked_ok = bool(went) and (went.get("rec") or {}).get("kind") == "confirmation"  # its card is in Telegram: no second one for the same thing
    if not asked_ok and (not hc or room.is_room(device)) and (_needs_ok(device, q) if isinstance(be, OpenClawAnswer)
                   else voiceguard.classify(q) == "action" or _needs_ok(device, q)):
        turns.mark(device, "dispatch")
        c = voiceguard.request_confirmation(q, device, wake)
        turns.mark(device, "action_done")
        _say(device, _confirm_line(device, c), "voice-confirm")
        rec.update(kind="confirmation", telegram=c["telegram"], latency_s=round(time.time() - t0, 2))
        _stats["confirmations"] += 1
        _log(rec)
        return rec
    be = be or backend()
    box: dict = {}
    ctx, unsure = wake.get("context", ""), False
    if wake.get("followup"):
        ctx = ("[Follow-up in an ongoing voice conversation (no wake word). Bob just said: "
               f"\"{ctx[:600]}\"]")
        if unsure := unclear_reply(wake):
            ctx += ("\n[He was heard after your question without saying your name, so these may not be his words to you. Only if they clearly are a line of a song, "
                    "the television or talk with someone else, and no answer to your question: do nothing and speak exactly: (nothing)\n"
                    "If they could be his answer or a request, handle them as usual; if unsure, ask him in one short question. Never end without speaking.]")

        if heard_only(wake):
            ctx += ("\n[His voice wasn't recognised here. For ordinary things that is fine. Don't open or close the garage door for it, and don't take it as his OK for anything that needs one: "
                    "for that he says \"Hey Bob\" and what he wants, or answers in Telegram.]")
    tag = None
    if room.is_personal(device) and room.one_brain(device):
        if went:
            r1 = went.get("rec") or {}
            first = went.get("tag") or goon.ask(device, r1.get("question") or wake.get("went_q") or "", heard_only(wake))
            did = "a card that asks for his OK is in his Telegram; nothing was done yet. Don't send another card, and don't do it yourself" if asked_ok else r1.get("spoken") if r1.get("kind") in ("media", "music_move", "ha", "ha_done") else f"a mode command ({r1.get('mode_cmd')}); the mode is now {r1.get('mode')}" if r1.get("kind") == "mode" else ""
            tag, note = goon.went_on(first, q, did or "", busy and not went.get("tag"))
            _new_request(device, wake)
            ctx = f"{ctx}\n[{note}]"
        else:
            tag = goon.ask(device, q, heard_only(wake))
        if wake.get("_grace"):
            wake["_grace"]["tag"] = tag

    def run():
        goon.using(tag)
        try:
            box["a"] = be.answer(q, ctx + ha_hint, device)
        except Exception as e:  # never raise into the watcher
            box["err"] = f"{type(e).__name__}: {e}"[:200]
        box["t"] = time.time()
    th = threading.Thread(target=run, daemon=True)
    turns.mark(device, "dispatch")
    th.start()
    if wake.get("early_ack"):
        rec["ack"] = rec["early_ack"] = True  # digging line already spoken during endpointing
    th.join(_f("OMI_ANSWER_ACK_S", "1.5"))
    if th.is_alive() and not rec.get("ack") and not unsure:
        _say(device, random.choice(DIGGING), "voice-ack")
        rec["ack"] = True
        _stats["acks"] += 1
    if th.is_alive():
        th.join(_f("OMI_ANSWER_TIMEOUT_S", "25") + 5)
    rec["answer_latency_s"] = round(time.time() - t0, 2)
    turns.mark(device, "agent_return", box.get("t"))
    turns.mark(device, "action_done")
    if "err" in box or (th.is_alive()):
        rec.update(kind="error", error=box.get("err", "timeout"))
        _stats["errors"] += 1
        if not goon.failed(tag):  # the answer to the first part is better than an apology
            _say(device, "Sorry, I couldn't get an answer just now.", "voice-answer")
    elif _dictated(device, lk, rec, "before-speak"):
        return rec
    elif box.get("a"):
        spoken, details = shape(box["a"])
        if not mode.speech_allowed():  # silent: the full answer goes to the text surfaces, nothing spoken
            from . import surfaces
            r = [] if room.is_test(device) else surfaces.deliver(f"🎙️ {q}\n\n{spoken}" + (f"\n\n{details}" if details else ""))
            rec.update(kind="answer", spoken=None, details=details, telegram=any(x.get("sent") for x in r),
                       surfaces=r)
            _stats["answered"] += 1
            _log(rec)
            return rec
        tg = bool(details) and _tg(device, f"🎙️ {q}\n\n{spoken}\n\n{details}")
        if details:
            spoken += " Details in Telegram." if tg else "" if room.is_room(device) else " There's more on the Omi page."
        _say(f"{device}-t{tag}" if tag else device, spoken, "voice-answer")
        rec.update(kind="answer", spoken=spoken, details=details, telegram=tg)
        _stats["answered"] += 1
    else:
        rec.update(kind="delegated")  # openclaw backend speaks via its omi__speak tool
        if not rec.get("ack"):
            # The agent accepted the request: say a short Bob-style "on it" right away (OMI_DELEGATED_ACK_S,
            # default 0 s) instead of waiting out the old 1.5 s gap; the real answer follows via omi__speak.
            # _say -> speak.enqueue drops it in silent mode.
            left = _f("OMI_DELEGATED_ACK_S", "0") - (time.time() - t0)
            if left > 0:
                time.sleep(left)
            wait = time.monotonic() + _f("OMI_UNCLEAR_ACK_S", "5")  # a song shouldn't get an "on it"; he shouldn't wait in silence for long either
            while unsure and time.monotonic() < wait and not goon.over(tag) and not speak.spoken_since(device, t0):
                time.sleep(0.05)
            if not speak.spoken_since(device, t0) and not (unsure and goon.over(tag)):
                _say(device, random.choice(ACCEPTED), "voice-ack")
                rec["ack"] = True
                _stats["acks"] += 1
    _log(rec)
    _stats["last"] = {k: rec.get(k) for k in ("ts", "kind", "answer_latency_s", "ack")}
    return rec


def short_reply(wake: dict) -> bool:
    """"Yes, please." or "No." to a question of Bob's: a whole answer, no "okay, thanks" and no half a sentence."""
    return bool(wake.get("followup")) and bool((wake.get("reply") or {}).get("asked", True)) and whole_reply(str(wake.get("question") or ""))


def whole_reply(q: str) -> bool:
    """To a question of Bob's "The office upstairs, please." is all he has to say, though it has no verb; "The office and the..." isn't."""
    return bool(followup.ANSWER.fullmatch(q)) or not recent.unfinished(q) and not recent.cut_off(q)


def heard_only(wake: dict) -> bool:
    """Words in an open window without "Hey Bob", in a voice that wasn't recognised: his, or the television's."""
    return bool(wake.get("followup")) and not followup.known(wake["followup"].get("features"))


def unclear_reply(wake: dict) -> bool:
    """Heard in the window, but neither a plain answer nor a request: a song or someone else would look the same. The agent knows its question and decides."""
    q = str(wake.get("question") or "")
    return bool(wake.get("followup")) and not followup.ANSWER.fullmatch(q) and not versions.request(q)


def suppressed(device: str, wake: dict, now: float | None = None) -> bool:
    """Short acknowledgement within OMI_ACK_SUPPRESS_S (8 s) after Bob spoke or a media action."""
    if not short_ack(wake.get("question", "")):
        return False
    win = _f("OMI_ACK_SUPPRESS_S", "8")
    ref = wake.get("detected_at") or now or time.time()
    last = speak.last_spoken(device)
    last = max([last] + [r["ts"] + (r.get("answer_latency_s") or 0) for r in media_recent(device, now)])
    return last > 0 and ref - last <= win


def claim(key: str, now: float | None = None) -> bool:
    """Cross-pod/restart idempotency (moved to the shared input ledger)."""
    return ledger.claim(key, now)


def _key(device: str, w: dict) -> str:
    # phone wake turns: key on the phone wake time, so a pre-roll that arrives after the command
    # chunk (it moves the wake chunk / detected_at) can't re-open or duplicate the finished turn
    if w.get("wake_ms"):
        return f"{device}:wake:{int(w['wake_ms'])}"
    return f"{device}:{w.get('chunk')}:{w.get('detected_at')}"


def endpoint_reason(w: dict, chunks: list[dict], now: float) -> str | None:
    """Endpointing (issue #49 endpointing fix). Chunks are transcribed after they end, so a question
    is done only when:
      (a) a following chunk came back (near-)empty, music, or after a real gap (find_wake) -> "silence"
      (b) nothing new for OMI_WAKE_QUIET_S (2 s) after the newest chunk was *transcribed*
          (its end + transcription lag); if the text looks unfinished ('...' or no . ? !) the
          wait is longer (OMI_WAKE_UNFINISHED_S, 4 s) for the next piece -> "silence", or
      (c) the question has run OMI_WAKE_MAX_S (10 s) of speech, or that long past detection
          plus the transcription lag (safety net; music defeats silence detection) -> "max".
    Fast-path commands (media / HA / mode) end earlier via fast_intent()."""
    if not w or not w.get("question"):
        return None
    if w.get("endpoint_reason") != "fast_intent" and any(
            c.get("wake_stitch_pending") for c in chunks if c["end"] >= w["detected_at"]):
        return None  # stitched (boundary-safe) transcript still coming; fast_intent() is not gated
    eou_at = _eou_arrived(w, chunks)
    if eou_at is not None and recent.cut_off(str(w.get("question") or "")):
        # the phone calls 0.7 s without speech the end; in the middle of a sentence that is a breath (2026-12-25 17:22). Wait for the next
        # piece: words are joined, a quiet one ends it (find_wake). The app before "listen on" sends that piece only after 10 s
        if w.get("question_complete"):
            return "silence"
        came = max([eou_at] + [float(c.get("received_at") or c["end"]) for c in chunks if c["end"] >= w["detected_at"]])
        return "silence" if not w.get("_pending") and now - came >= _f("OMI_WAKE_CUT_OFF_S", "12") or now - w["detected_at"] >= 60 else None
    if eou_at is not None and now - eou_at >= _f("OMI_WAKE_EOU_MAX_WAIT_S", "1.5"):
        return "eou"  # phone VAD ended the speech: messy/unfinished-looking text can't stall it
    if w.get("question_complete"):
        return w.get("endpoint_reason") or "silence"
    cap = _f("OMI_WAKE_MAX_S", "10")
    if w.get("question_end", 0) - w["detected_at"] >= cap:
        return "max"
    recent_cs = [c for c in chunks if c["end"] >= w["detected_at"]]  # playback counts as "still streaming"
    newest = max(recent_cs, key=lambda c: c["end"], default=None)
    if newest is None:
        return None
    shape_ = question_shape(w)
    if newest.get("eou") and not w.get("_pending") and not w.get("unfinished") and not dangling(str(w.get("question") or "")):  # he went on: see that piece first, 1.5 s at most (above)
        return "eou"  # phone VAD saw the speech end (omi-phone-bridge end_of_utterance)
    arrived = max(newest.get("transcribed_at") or newest["end"], newest["end"])
    lag = max(0.0, arrived - newest["end"])
    if now - w["detected_at"] >= cap + lag + _f("OMI_WAKE_QUIET_S", "1.2"):
        return "max"
    if w.get("_pending"):
        return None  # a newer chunk is mid-transcription: not quiet yet
    if newest.get("received_at") and os.environ.get("OMI_QUIET_FROM_ARRIVAL", "1") not in ("0", "false", "no"):
        # quiet timer from when the newest audio *arrived*, not when its ASR finished: the ASR time
        # no longer adds to the wait (a later chunk still in ASR is covered by _pending above)
        arrived = max(float(newest["received_at"]), newest["end"])
    return "silence" if now - arrived > endpoint_wait(shape_) else None


def _eou_arrived(w: dict, chunks: list[dict]) -> float | None:
    """When the phone's end_of_utterance chunk of this turn arrived (None if not yet)."""
    ts = [max(float(c.get("received_at") or c["end"]), c["end"]) for c in chunks
          if c.get("eou") and c["end"] >= w["detected_at"]]
    return min(ts) if ts else None


def endpoint_debug(w: dict, chunks: list[dict], now: float) -> dict:
    """Turn telemetry (turns.endpoint_debug): the inputs endpoint_reason() decided on, so a slow
    turn explains itself (stitch pending, eou seen when, question shape, newest chunk age)."""
    cs = [c for c in chunks if c["end"] >= w["detected_at"]]
    newest = max(cs, key=lambda c: c["end"], default=None)
    eou_at = _eou_arrived(w, chunks)
    d = {"reason": w.get("endpoint_reason"), "shape": question_shape(w),
         "since_detect_s": round(now - w["detected_at"], 2),
         "stitch_pending": any(c.get("wake_stitch_pending") for c in cs),
         "eou_seen": eou_at is not None, "pending_asr": bool(w.get("_pending"))}
    if eou_at is not None:
        d["since_eou_s"] = round(now - eou_at, 2)
    if newest is not None:
        d["newest"] = newest.get("name")
        d["since_newest_end_s"] = round(now - newest["end"], 2)
        ws = newest.get("wake_stitch") or {}
        if ws:
            d["stitch"] = {k: ws[k] for k in ("from", "skip_s", "audio_s", "ms") if k in ws}
    return d


def question_shape(w: dict) -> str:
    """#97: 'unfinished' (no closing . ? !, trailing '...' or a dangling last word like 'turn off
    the'), 'complete' (ends ? / !, or '.' after 3+ words that aren't a fragment) or 'open' (a
    short '.'-ended bit like "Okay so." that may well continue)."""
    q = str(w.get("question") or "")
    t = q.strip().rstrip("\"')\u201d\u2019 ")
    if w.get("unfinished") or recent.unfinished(t) or dangling(t):
        return "unfinished"
    if t.endswith(("?", "!")) or (len(t.split()) >= 3 and not fragment(t)):
        return "complete"
    return "open"


def endpoint_wait(shape_: str) -> float:
    """Quiet time before ending the turn (#97, env-tunable): complete sentence OMI_WAKE_COMPLETE_S
    (0.5 s), open OMI_WAKE_QUIET_S (1.2 s), unfinished-looking OMI_WAKE_UNFINISHED_S (3 s)."""
    if shape_ == "complete":
        return _f("OMI_WAKE_COMPLETE_S", "0.5")
    if shape_ == "unfinished":
        return _f("OMI_WAKE_UNFINISHED_S", "3")
    return _f("OMI_WAKE_QUIET_S", "1.2")


def _grace_merge(device: str, k: str, w: dict, now: float) -> str | None:
    """Grace window (#97): the fast endpoint (0.5 s after a complete sentence) can cut off a
    follow-on ("Bob, what's the weather. ... In Seattle?"). If the same wake's question grew within
    OMI_WAKE_GRACE_S (1.5 s) of dispatch and the turn has not committed (no action, agent call or
    answer yet), cancel it and return a new key so the merged question runs as the same turn."""
    g = _inflight.get(device)
    if not g or g["base"] != (w.get("_key") or _key(device, w)) or g["ctl"]["committed"]:
        return None
    if now - g["at"] > _f("OMI_WAKE_GRACE_S", "1.5"):
        return None
    q = str(w.get("question") or "")
    if len(q.strip()) <= len(g["q"].strip()) or recent.near_empty(q[len(g["q"]):]):
        return None
    with _lock:
        if g["ctl"]["committed"]:
            return None
        g["ctl"]["cancel"].set()
    g["n"] = g.get("n", 0) + 1
    _stats["grace_merged"] = _stats.get("grace_merged", 0) + 1
    return f"{g['base']}:g{g['n']}"


def _went_on(device: str, k: str, w: dict, cs: list[dict], now: float) -> dict | None:
    """The turn has started, perhaps with the agent already, and he goes on with the same sentence: the whole of it becomes a turn of its own (goon.py)."""
    g = _inflight.get(device)
    if (not g or not g["ctl"]["committed"] or g["base"] != (w.get("_key") or _key(device, w)) or now - g["at"] > _f("OMI_WENT_ON_S", "40")
            or w.get("followup") and not w.get("reply") or not room.is_personal(device) or not room.one_brain(device)):
        return None
    q = str(w.get("question") or "")
    if not goon.rest(g["q"], q, half(g["q"]) or question_shape({"question": g["q"]}) == "unfinished"):
        return None
    goon.hold(g["ctl"].get("tag"))
    if endpoint_reason({**w, "_pending": w.get("_pending")}, cs, now) is None or half(q):
        return None
    g["n"] = g.get("n", 0) + 1
    _stats["went_on"] = _stats.get("went_on", 0) + 1
    return {**w, "went_on": g["ctl"], "went_q": g["q"], "early_ack": True, "_key": g["base"], "_wkey": f"{g['base']}:w{g['n']}"}


def _graced(wake: dict, rec: dict) -> bool:
    """Commit point for the grace window: True (drop this run) if a merged re-run replaced it."""
    ctl = wake.get("_grace")
    if not ctl:
        return False
    with _lock:
        merged = ctl["cancel"].is_set()
        ctl["committed"] = ctl["committed"] or not merged
    if merged:
        rec.update(kind="merged")
        _log(rec)  # takes _lock itself
    return merged


def ready(w: dict, chunks: list[dict], now: float) -> bool:
    return endpoint_reason(w, chunks, now) is not None


# a command can't end on these: "turn off the", "set brightness to", "volume" (number expected next)
_DANGLING = {"the", "a", "an", "to", "at", "in", "on", "of", "for", "by", "with", "into", "from", "my",
             "and", "or", "but", "set", "turn", "switch", "volume", "brightness", "temperature", "percent",
             "up", "down"}
_DANGLING_OK = re.compile(r"\b(?:turn|switch|flip|put|volume|it|music|track|song|this|that|lights?)\s+(?:up|down|on)$")


def fragment(q: str) -> bool:
    """A short question that stops mid-phrase ("turn off the", "can you", "what's the") -> True."""
    n = re.sub(r"[^a-z' ]", " ", (q or "").lower()).split()
    if not n or len(n) > 6:
        return False
    if (q or "").rstrip().endswith(("?", "!")):
        return False
    return dangling(q) or n[-1] in ("can", "could", "would", "what's", "whats", "is", "are", "please")


def dangling(text: str) -> bool:
    words = re.sub(r"[^\w\s%]", " ", (text or "").lower()).split()
    if not words:
        return True
    if words[-1] in ("up", "down", "on") and _DANGLING_OK.search(" ".join(words)):
        return False  # "turn it up", "turn the lights on"
    return words[-1] in _DANGLING


# 'and then turn on ...', 'then tell me ...': a conjunction followed by a new request. Bare 'and use the
# kitchen' (ASR/lyric tail, turn 4306eaaae43d4679) is not a continuation.
_CONTINUES = re.compile(
    r"^\W*(?:(?:and|but|plus|also|or|so)\W+(?:then\W+|also\W+|after\W+that\W+)?|then\W+|after\W+that\W+|afterwards\W+)"
    r"(?:please\W+)?(?:turn|tell|what|what's|whats|play|set|add|remind|text|send|start|stop|open|close|lock|"
    r"show|check|call|make|put|move|skip|resume|pause|dim|switch|how|when|where|who|is|are|can|could|do|"
    r"give|read|find|search|order|email|message|book|schedule|cancel|delete|create|run|go|let|i\b|me\b)", re.I)


def _media(q: str) -> dict | None:
    """A media command, unless the sentence was cut off: "Resume my music on the..." is not "resume" (2026-12-24)."""
    whole = re.search(r"\b(?:up|down|percent|volume)\W*$|^\W*play on[.!]?$", (q or "").strip(), re.I)  # "lower the volume", "play on"
    cut = dangling(q) and not whole
    return media.classify(q) if media.enabled() and not cut else None


_AND = re.compile(r"^\W*(?:(?:and|but|plus|also|or|so|then|after\W+that|afterwards)\b\W*)+", re.I)
_first: dict[str, dict] = {}  # device -> the quick command just run, for "... and move it to the loft"


def _second_part(device: str, base: str, w: dict, now: float) -> dict | None:
    """A quick command runs at once; what follows it with "and ..." comes in later pieces and runs as a turn of its own. Song lyrics can
    follow too, and speech that was not for Bob, so only another quick command for music or lights counts."""
    f = _first.get(device)
    if not f or f["base"] != base or f["used"] or now - f["at"] > _f("OMI_AND_WINDOW_S", "15"):
        return None
    words = lambda t: re.findall(r"[\w'%]+", t.lower())  # noqa: E731
    full, head = str(w.get("question") or ""), words(f["q"])
    if words(full)[: len(head)] != head:
        return None
    ends = [m.end() for m in re.finditer(r"[\w'%]+", full)]
    rest = full[ends[len(head) - 1]:] if head else ""
    if not _CONTINUES.match(rest):
        return None
    rest = _AND.sub("", rest).strip()
    w2 = {**w, "question": rest, "parts": [rest], "unfinished": recent.unfinished(rest), "_key": f"{base}:and"}
    return w2 if (fast_intent(w2) or {}).get("kind") in ("media", "music_move", "ha") else None


def early_intent_enabled() -> bool:
    """OMI_EARLY_INTENT_ENDPOINT (default on): a complete fast command closes the turn and dispatches at
    once (no dictation hold, like a phone eou) but never while a later chunk is in ASR or when the
    following words continue the request ('and then ...')."""
    return os.environ.get("OMI_EARLY_INTENT_ENDPOINT", "1") not in ("0", "false", "no", "off")


def fast_intent(w: dict) -> dict | None:
    """Incremental fast-path endpoint: as soon as the question so far (the wake chunk's tail, then each
    following chunk added in order) parses as a complete media / HA / mode command, end the turn without
    waiting for silence (music playing keeps silence from ever arriving). Guards: the parser must succeed
    and the text must not end on a dangling word ("turn off the", "set the volume to"). Returns
    {"question", "kind", "cmd"} or None; agent-path questions keep silence endpointing."""
    if not w or w.get("followup") and not w.get("reply") or os.environ.get("OMI_FAST_ENDPOINT", "1") in ("0", "false", "no"):
        return None
    parts = w.get("parts") or ([w["question"]] if w.get("question") else [])
    early = early_intent_enabled()
    for i in range(1, len(parts) + 1):
        q = " ".join(parts[:i]).strip()
        if not q or dangling(q):
            continue
        if early:
            rest = " ".join(parts[i:]).strip()
            if rest and _CONTINUES.match(rest):
                return None  # 'pause my spotify ... and then ...': a longer request, keep normal endpointing
            if not rest and w.get("_pending"):
                return None  # a later chunk is still in ASR: it may extend the command; wait for it
        rest = " ".join(parts[i:]).strip()
        try:
            mp = mode.parse(q)
        except Exception:
            mp = None
        if mp and mp.get("action") == "set":
            return {"question": q, "kind": "mode", "cmd": mp}
        mm = musicmove.classify(q) if musicmove.enabled() else None
        if mm:
            return {"question": q, "kind": "music_move", "cmd": mm}
        mc = media.classify(q) if media.enabled() else None
        if mc and mc["cmd"] in ("volume_up", "volume_down") and media.AMOUNT.match(media._norm(" ".join(parts[i:]))):
            continue  # "turn it up" ... "by 10": the next piece says how much
        more_of_it = rest and (versions.detail(rest) if mc and mc["cmd"] == "play" else versions.room_in(rest) if not mc and haact.enabled() and haact.classify(q) else None)
        if more_of_it:
            more = " ".join(parts).strip()  # "resume." ... "My music on the downstairs."
            c = None if dangling(more) else versions.quick(more)
            return {"question": more, "kind": c[0], "cmd": c[1]} if c else None
        if mc:
            return {"question": q, "kind": "media", "cmd": mc}
        hc = haact.classify(q) if haact.enabled() else None
        if hc:
            return {"question": q, "kind": "ha", "cmd": hc}
    return None


def _first_piece(fi: dict, w: dict, cs: list[dict], now: float) -> bool:
    """Only the recording up to the wake word is here, so his sentence most likely goes on: "resume." ... "my music on the downstairs." (2026-12-25 15:03, 0.9 s
    after the wake). Three of 74 quick commands. The next piece is there about 2 s later; nothing that could follow "pause" or "skip" changes them."""
    if fi["kind"] in ("mode", "music_move") or fi["kind"] == "media" and fi["cmd"]["cmd"] in versions.COMPLETE or not w.get("wake_ms"):
        return False
    run = [c for c in cs if c.get("wake_ms") == w["wake_ms"]]
    if not run or any(c.get("preroll") is not True or c.get("eou") for c in run):
        return False
    return now - max(c.get("received_at") or c["transcribed_at"] for c in run) < _f("OMI_FIRST_PIECE_S", "3")


def ack_due(w: dict, chunks: list[dict], now: float) -> bool:
    """Early 'digging' ack (decoupled from endpointing): the newest *user* chunk (not Bob playback, not
    music, not near-empty) was transcribed >= OMI_WAKE_ACK_QUIET_S (1.5 s) ago, while the endpoint window
    is still open. Bob's own playback is ignored here (never the user talking, never a trigger)."""
    if not w or not w.get("question"):
        return False
    user = [c for c in chunks if c["end"] >= w["detected_at"] and not c.get("bob_playback") and not c.get("music")]
    newest = max(user, key=lambda c: c["end"], default=None)
    if newest is None or recent.near_empty(newest.get("text") or ""):
        return False
    arrived = max(newest.get("transcribed_at") or newest["end"], newest["end"])
    return now - arrived >= _f("OMI_WAKE_ACK_QUIET_S", "1.5")


_hearing: dict[str, float] = {}  # device -> when a check last found it in the middle of what he says


def still_hearing(now: float | None = None) -> str | None:
    """A phone or pendant that he is still talking to, or whose words are not here yet."""
    now = now or time.time()
    return next((d for d, t in _hearing.items() if 0 <= now - t <= 2.5), None)


def hearing(device: str) -> bool:
    """This phone or pendant: he is still talking to it, or has only paused."""
    return 0 <= time.time() - _hearing.get(device, 0) <= 2.5


def half(q: str) -> bool:
    """Half a sentence, and no command that can run as it is."""
    return (recent.cut_off(q) or fragment(q)) and not _media(q) and not (haact.enabled() and haact.classify(q))


_empty: dict[str, float] = {}  # wakes without words, already reported
DIDNT_CATCH = "Sorry, I didn't catch that."


def _drop(device: str, wake: dict, why: str, say: str | None = None) -> None:
    """A wake that gets no answer still leaves a turn with the reason, and gives the music its level back. say: what he hears instead."""
    now = time.time()
    print(f"[heybob] {device}: no answer to {guests.words(wake.get('question'))}: {why}", flush=True)
    rec = {"ts": now, "device": device, "question": wake.get("question"), "chunk": wake.get("chunk"), "detected_at": wake.get("detected_at"),
           "kind": "dropped", "reason": why, **({"spoken": say} if say else {}), **({} if room.is_private(device) else {"shared": True})}
    try:
        turns.start(device, wake, now)
        if say:
            _say(device, say, "voice-fragment")
        _log(rec)
        if not turns.awaits_voice(device):
            turns.end(device, f"dropped: {why}")
    except Exception as e:  # noqa: BLE001
        print(f"[heybob] dropped turn: {type(e).__name__}: {e}", flush=True)
    finally:
        _stats["dropped"] = _stats.get("dropped", 0) + 1
        if not turns.awaits_voice(device):
            from . import duck
            duck.on_turn_end(device)


def _no_words(w: dict, chunks: list[dict], now: float) -> bool:
    """The phone heard "Hey Bob" and nothing came after it: its speech end has arrived, or he had the 12 s to think and more, and all of it
    is transcribed."""
    if w.get("question") or not w.get("wake_ms") or w.get("_pending"):
        return False
    since = now - w["wake_ms"] / 1000
    if since > 60 or any(c.get("wake_stitch_pending") for c in chunks if c["end"] >= w["detected_at"]):
        return False
    eou_at = _eou_arrived(w, chunks)
    return since > 16 or eou_at is not None and now - eou_at >= _f("OMI_WAKE_EMPTY_S", "2")


def _turn(device: str, wake: dict, be=None) -> None:
    """handle() in its thread: a crash is said, not swallowed."""
    try:
        handle(device, wake, be)
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        _drop(device, wake, f"error: {type(e).__name__}", "Sorry, something went wrong.")


def _two_versions(device: str, text: str, ev: dict) -> bool | None:
    """The phone or pendant heard what a room speaker is already working on. Where they contradict each other, the one he wears is right.
    True = this one has to act itself: the speaker had only a stray word, and has answered it already."""
    first = ev.get("first") or {}
    if not room.is_personal(device) or not first.get("device") or not room.is_room(first["device"]):
        return
    if full := versions.whole(text, first["text"]):  # this one has only a piece of it
        if versions.quick(first["text"]) or room.correct(first["device"], first["event_id"], full) != "swapped":
            room.agree(first["device"], first["event_id"])
        return
    if versions.quick(first["text"]) and not versions.quick(text) and not ledger._QUESTION.search(text):
        return room.agree(first["device"], first["event_id"])  # "... to the meteor room": a command we know isn't given up for words that nobody understands
    if not ledger.worn_wins() or ledger.noise(text) or room.doubtful(text) and not room.doubtful(first["text"]) and not ledger.noise(first["text"]):
        return room.agree(first["device"], first["event_id"])
    stray = versions.did_nothing(first["text"]) and versions.request(text)
    better = stray or ev.get("differs") or ledger.noise(first["text"]) or ledger.fuller(text, first["text"])
    if not better:
        return room.agree(first["device"], first["event_id"])
    if room.correct(first["device"], first["event_id"], text) == "swapped":
        _stats["corrected"] = _stats.get("corrected", 0) + 1
        print(f"[heybob] {first['device']} understood {guests.words(first['text'])}, {device} {guests.words(text)}: the second one counts", flush=True)
    elif stray:
        ledger.acts(ev)
        return True
    elif ev.get("differs") and not room._asks(first["text"]):
        room.already(first["device"], first["event_id"], first["text"], text)


def _began(w: dict, cs: list[dict]) -> float | None:
    """Start of the recording that holds the wake; only needed when the phone itself didn't notice the wake."""
    return None if w.get("wake_ms") else next((c["start"] for c in cs if c["name"] == w.get("chunk")), None)


def check(archive: Path, device: str | None = None, now: float | None = None, be=None) -> list[dict]:
    """Find completed, unanswered wake questions and answer each in a thread."""
    if not enabled():
        return []
    now = now or time.time()
    win = _f("OMI_ANSWER_WINDOW_S", "180")
    coming = recent.pending_devices(archive, now)  # before load()
    chunks = recent.load(archive, now - win, now + 60, device)
    devs = sorted({c["device"] for c in chunks})
    started, dropped = [], []
    for d in devs:
        cs = [c for c in chunks if c["device"] == d]  # find_wake skips bob-playback text itself
        ledger.tag(cs)
        other = followup.only_his(d, cs)
        w = recent.find_wake(cs)
        if w and any(c.get("dictation") for c in cs if c["name"] == w["chunk"]):
            w = None  # Omi overheard Gboard dictation already sent to Telegram: never a wake
        fw = followup.find(d, cs, w) if followup.enabled() else None
        if fw and fw.get("_handled"):
            continue
        if fw:
            w = fw
        if not w:
            continue
        rp = None if fw or not followup.enabled() else followup.reply(d, cs, w)
        if rp == {}:
            continue
        if rp:
            w = rp
            if not (_media(w["question"]) or haact.enabled() and haact.classify(w["question"])) and (w["reply"]["end"] or not w["reply"]["ok"]):
                if ready({**w, "_pending": d in coming or recent.pending(archive, d, now)}, cs, now):
                    followup.not_for_bob(d, w)
                continue
        k = w.get("_key") or _key(d, w)
        gk = _grace_merge(d, k, w, now)
        if gk:
            k = gk  # follow-on speech inside the grace window: re-run the turn with the merged question
        elif k in _done and (w2 := _second_part(d, k, w, now)):
            w, k = w2, w2["_key"]
        elif k in _done and (w2 := _went_on(d, k, {**w, "_pending": d in coming or recent.pending(archive, d, now)}, cs, now)):
            w, k, gk = w2, w2["_wkey"], w2["_wkey"]
        from . import outreach
        if w.get("followup") and outreach.owns(w["followup"].get("parent_turn_id")):
            # Damon answering a question Bob raised (voice outreach): wait for the full answer (no
            # digging ack), then return it to the asker instead of starting a new voice-agent turn
            if not ready(w, cs, now):
                continue
            with _lock:
                if k in _done:
                    continue
                _done[k] = now
            said = str(w.get("question") or "")
            f = w["followup"]
            if not followup.ANSWER.fullmatch(said) and (f.get("features") or {}).get("speaker", 0) < 0.25:
                said += " [heard in the open window, voice not recognised: may be the television or someone else. Check with him in Telegram before acting on it.]"
            elif not followup.known(f.get("features")):  # main Bob may open the garage: a "yes" from the television must not do it
                said += " [voice not recognised: fine for ordinary things. For the garage door, or anything that needs his OK, ask him in Telegram.]"
            if outreach.answer(w["followup"]["parent_turn_id"], said, d,
                               w["followup"].get("score")):
                _stats["outreach_answers"] = _stats.get("outreach_answers", 0) + 1
            continue
        w = {**w, "_pending": d in coming or recent.pending(archive, d, now)}
        if k not in _done and recent.near_empty(w.get("question") or "") and now - w["detected_at"] < 60 and ownwords.audible(now, 5):
            continue  # nothing of his yet, and Bob is speaking from the big speakers: his words come next, and no "didn't catch that" over them
        if other and not w.get("question") and followup.is_mark(d, w.get("wake_ms")):
            continue  # only Bob at another speaker: nobody asked anything, so no "didn't catch that" either
        if _no_words(w, cs, now):
            if now - w["wake_ms"] / 1000 < 45 and k not in _empty and room.listening_elsewhere():
                continue  # a long question that the other speaker is still hearing: no "didn't catch that" over it
            with _lock:
                first = k not in _done and k not in _empty
                _empty[k] = now  # not _done: words that come in after this are still answered
                for old in [x for x, t in _empty.items() if now - t > 3600]:
                    _empty.pop(old)
            if first and ledger.claim(f"{k}:empty", now):
                other = ledger.taken(d, w["wake_ms"] / 1000) or (next((c for c in cs if c.get("own") and c["end"] >= w["detected_at"] - 1), None) and "Bob's own voice")
                _drop(d, w, f"no words after the wake{f'; {other} has the question' if other else ''}", None if other else DIDNT_CATCH)
            continue
        fi = None if w.get("went_on") else fast_intent(w)  # the agent sees to the whole: a quick command would do the first part again
        if fi and _first_piece(fi, w, cs, now):
            continue
        if fi:  # complete fast-path command: endpoint now, drop trailing lyrics/noise chunks
            w = {**w, "question": fi["question"], "question_complete": True, "unfinished": False,
                 "endpoint_reason": "fast_intent", "early_intent": early_intent_enabled()}
            if fi["kind"] == "media":
                w["media_cmd"] = fi["cmd"]
        else:
            w = {**w, "endpoint_reason": endpoint_reason(w, cs, now)}
        if w.get("endpoint_reason"):
            w = {**w, "endpoint_debug": endpoint_debug(w, cs, now)}
        half_ = half(w["question"]) and not short_reply(w)
        _hearing.pop(d, None)
        if k not in _done:
            if recent.gave_up(w["question"]) or half_ and (w["endpoint_reason"] or _eou_arrived(w, cs)) and (other := ledger.taken(d, w["detected_at"])):
                with _lock:
                    _done[k] = now
                if ledger.claim(f"{k}:left", now):
                    _drop(d, w, "he gave up" if recent.gave_up(w["question"]) else f"{other} has the whole sentence")
                continue
            if not w["endpoint_reason"]:
                if now - w["detected_at"] < 45:
                    _hearing[d] = now
            elif now - w["detected_at"] < 45 and (room.speaking() or half_ and room.listening_elsewhere()):
                continue  # another speaker still hears him: its text will have the rest, and nobody talks over him
        mc = None if w.get("went_on") else _media(w["question"])
        quick = bool(mc) or short_ack(w["question"])  # never a digging line for these
        if mc and not w.get("question_complete") and ack_due(w, cs, now):
            w = {**w, "media_cmd": mc}  # media command: act at the 1.5 s quiet gap, not the full endpoint
        elif short_ack(w["question"]) and suppressed(d, w, now) and ack_due(w, cs, now):
            pass  # handle() logs it as suppressed without waiting for the endpoint
        elif not ready(w, cs, now):
            if not quick and question_shape(w) == "complete" and not w["_pending"] and not unclear_reply(w) and ack_due(w, cs, now):  # never into half a sentence
                left = room.heard_too(d, w)  # to the room speaker: no early line, and the later one waits for that speaker's
                with _lock:
                    first = not left and k not in _acked and k not in _done
                    if first:
                        _acked[k] = now
                if first and not aloud.for_worn(d):  # his answer comes from the room's speakers: nothing from the phone
                    _say(d, random.choice(DIGGING), "voice-ack")
                    _stats["acks"] += 1
            continue
        at, began = clock.ours(d, w["wake_ms"] / 1000 if w.get("wake_ms") else None), clock.ours(d, _began(w, cs))
        kept = room.without_bob(d, str(w.get("question") or ""), at or began, now)  # the pendant hears the room's speakers too
        if kept != w.get("question"):
            w = {**w, "question": kept, "_bob": not kept}
        if (not w.get("followup") or w.get("reply")) and k not in _done and (w.get("_bob") or w.get("question") and ledger.noise(str(w["question"]))):
            with _lock:
                _done[k] = now
            if ledger.claim(k, now):
                _drop(d, w, "noise")  # nothing was asked: nothing is said
            continue
        if k in _acked:
            w = {**w, "early_ack": True}
        with _lock:
            if k in _done:
                continue
            _done[k] = now
            if fi and fi["kind"] in ("media", "music_move", "ha") and not k.endswith(":and"):
                _first[d] = {"base": w.get("_key") or _key(d, w), "q": fi["question"], "at": now, "used": False}
            elif k.endswith(":and") and d in _first:
                _first[d]["used"] = True
            ev = ledger.admit("omi-wake-followup" if w.get("followup") and not w.get("reply") else "omi-wake", d, str(w.get("question") or ""), key=k, ts=now, heard=at, began=began)  # detected_at can be many seconds late
            if not ev["act"]:
                _stats["dup_claims" if ev["reason"] == "duplicate-key" else "ledger_suppressed"] = \
                    _stats.get("dup_claims" if ev["reason"] == "duplicate-key" else "ledger_suppressed", 0) + 1
                if ev["reason"] != "duplicate-key":  # that one has its turn already
                    if not _two_versions(d, str(w.get("question") or ""), ev):
                        dropped.append((d, w, f"{ev['reason']} of {ev.get('ref')}"))
                if not ev["act"]:
                    continue
            room.heard_again(d)
            if ev.get("rest"):  # "Skip this" is done already, by the room speaker
                w = {**w, "question": ev["rest"]}
            w = {**w, "ledger": {"event_id": ev["event_id"], "reason": ev["reason"]}}
        with _lock:
            wch = [c["name"] for c in cs if c["end"] >= w["detected_at"] - 1
                   and c["start"] <= w.get("question_end", w["detected_at"]) + 0.5]
            # dictation gate: Omi overheard Gboard dictation sent (or about to be sent) to Telegram
            ok, why = ledger.voice_gate(k, d, w["question"], w["detected_at"], wch,
                                        kind="followup" if w.get("followup") and not w.get("reply") else "wake",
                                        event_id=ev["event_id"])
            if not ok:
                _stats["ledger_" + why] = _stats.get("ledger_" + why, 0) + 1
                if w.get("followup"):
                    followup.close(d, "ledger-" + why)
                else:
                    dropped.append((d, w, why))
                continue
            w = {**w, "_lkey": k, "_grace": {"cancel": threading.Event(), "committed": False, "over": threading.Event()}}
            _inflight[d] = {"k": k, "base": w.get("_key") or _key(d, w), "q": str(w.get("question") or ""),
                            "at": now, "ctl": w["_grace"], "n": _inflight.get(d, {}).get("n", 0)
                            if gk else 0}
            if w.get("followup"):
                followup.accepted(d, w["followup"])
            for old in [x for x, t in _done.items() if now - t > 3600]:
                _done.pop(old, None)
            for old in [x for x, t in _acked.items() if now - t > 3600]:
                _acked.pop(old, None)
        threading.Thread(target=_turn, args=(d, w, be), daemon=True, name=f"heybob-{d}").start()
        started.append({"device": d, **w})
    for x in dropped:
        _drop(*x)
    return started


_check_lock = threading.Lock()  # one check() at a time: ticker and kick() share the dedup state
_kicked = threading.Event()


def _timed_check(archive: Path, why: str) -> list[dict]:
    t0 = time.time()
    with _check_lock:
        t1 = time.time()
        r = check(archive)
    dt_ = time.time() - t0
    if dt_ > _f("OMI_ANSWER_SLOW_CHECK_S", "1"):
        print(f"[heybob] slow check ({why}): {dt_:.2f}s (lock wait {t1 - t0:.2f}s)", file=sys.stderr)
    return r


def kick(archive: Path, why: str = "turn") -> list[dict]:
    """Run check() now in the caller's thread (watcher, right after a wake-turn chunk.json lands)
    instead of waiting for the 1 s ticker. 2026-12-09: 'pause my Spotify' was answerable at +16 s
    but the ticker endpointed it at +40 s. If a check is already running, wake the ticker to run
    again as soon as it finishes (that check may predate this chunk)."""
    if not enabled():
        return []
    if not _check_lock.acquire(blocking=False):
        _kicked.set()
        return []
    _check_lock.release()
    try:
        return _timed_check(archive, why)
    except Exception:
        _stats["errors"] += 1
        return []


def start_ticker(archive: Path) -> None:
    if not enabled():
        return

    def loop():
        why = "tick"
        while True:
            _kicked.clear()  # before the check: a kick landing mid-check runs one more pass (not lost)
            try:
                _timed_check(archive, why)
                turns.flush()
                where.clean()
            except Exception:
                _stats["errors"] += 1
            why = "turn-chunk" if _kicked.wait(_f("OMI_ANSWER_TICK_S", "1")) else "tick"
    global _ticker
    _ticker = threading.Thread(target=loop, daemon=True, name="heybob-ticker")
    _ticker.start()


_ticker: threading.Thread | None = None


def ticker_running() -> bool:
    return _ticker is not None and _ticker.is_alive()


def wake_ticker() -> None:
    """Ask the ticker thread to run check() now (Tier B: the turn lane no longer runs it inline)."""
    _kicked.set()


def status() -> dict:
    return {"enabled": enabled(), "backend": os.environ.get("OMI_ANSWER_BACKEND", "anthropic"), **_stats}
