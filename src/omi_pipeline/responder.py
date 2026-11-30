"""Hey Bob spoken answers (issue #49). Off unless OMI_ANSWER_ENABLED=1.

Flow, per device, run after every transcribed chunk and by a 1 s ticker:
  recent.find_wake over the last few minutes -> once the question is complete (see ready():
  an empty follow-up chunk, ~4 s quiet after the newest chunk is transcribed, or a 30 s cap)
  and not yet answered:
  1. voiceguard.classify. "action" -> confirmation request, spoken "needs a Telegram tap", stop.
  2. "read" -> backend.answer(question, context) in a thread. If nothing is back after
     OMI_ANSWER_ACK_S (1.5 s), queue a short in-character "digging" line first.
  3. speak.enqueue(device, spoken). Long answers are cut to 1-2 sentences plus "details in
     Telegram" (full text sent to Damon when OMI_TELEGRAM_BOT_TOKEN is set, always kept in
     <intake>/voice-answers.jsonl and GET /v1/voice/answers).

Backends (OMI_ANSWER_BACKEND):
  anthropic (default, interim): direct Messages API call, no tools, read-only system prompt and
      the recent transcript as context. Read-only by construction.
  openclaw: POST <OMI_OPENCLAW_HOOK_URL>/hooks/agent to Bob's gateway. Needs hooks enabled in
      openclaw.json and a read-only "voice" agent (boss approval; see the plan page). The hook
      never returns model text, so the agent speaks by calling back POST /v1/speak itself; this
      backend returns None and only the digging line is queued here.
"""
from __future__ import annotations

import json
import os
import random
import re
import threading
import time
import urllib.request
from pathlib import Path

from . import recent, speak, voiceguard

DIGGING = [
    "Hang on, digging.", "One sec, let me look.", "Give me a moment.", "Checking.",
    "Let me think about that.", "On it, one second.", "Hmm, let me see.", "Looking that up.",
]
CONFIRM_LINES = [
    "That's an action, so I'll need you to confirm it in Telegram.",
    "I can't do that from voice. Check Telegram to confirm.",
    "Voice is read-only for actions. I've put it in Telegram for you to confirm.",
]

_lock = threading.Lock()
_done: dict[str, float] = {}       # wake key -> handled at
_stats = {"answered": 0, "confirmations": 0, "errors": 0, "acks": 0, "last": None}


def enabled() -> bool:
    return os.environ.get("OMI_ANSWER_ENABLED", "0").lower() in ("1", "true", "yes", "on")


def _f(name: str, default: str) -> float:
    return float(os.environ.get(name, default))


# ---------------------------------------------------------------- backends
class AnthropicAnswer:
    def answer(self, question: str, context: str, device: str) -> str | None:
        key = os.environ["ANTHROPIC_API_KEY"]
        model = os.environ.get("OMI_ANSWER_MODEL") or os.environ.get("OMI_ANTHROPIC_MODEL", "claude-sonnet-5-5")
        now = time.strftime("%A %Y-%m-%d %H:%M %Z", time.localtime())
        user = (f"Local time: {now}.\nRecent things Damon said before the question (may be noisy "
                f"speech-to-text):\n{context[-3000:] or '(nothing)'}\n\nQuestion: {question}")
        body = {"model": model, "max_tokens": int(_f("OMI_ANSWER_MAX_TOKENS", "500")),
                "system": voiceguard.READ_ONLY_SYSTEM,
                "messages": [{"role": "user", "content": user}]}  # no "tools": read-only by construction
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", json.dumps(body).encode(),
                                     {"x-api-key": key, "anthropic-version": "2023-06-01",
                                      "content-type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=_f("OMI_ANSWER_TIMEOUT_S", "25")) as r:
            d = json.loads(r.read())
        return "".join(b.get("text", "") for b in d.get("content", [])).strip() or None


class OpenClawAnswer:
    """Behind a flag: needs hooks.enabled + a read-only agent in openclaw.json (boss approval)."""

    def answer(self, question: str, context: str, device: str) -> str | None:
        url = os.environ["OMI_OPENCLAW_HOOK_URL"].rstrip("/") + "/hooks/agent"
        speak_url = os.environ.get("OMI_SPEAK_CALLBACK_URL", "http://omi-ingest.omi-ingest.svc:8080")
        msg = (f"[VOICE REQUEST, READ-ONLY] {voiceguard.READ_ONLY_SYSTEM}\n\nContext: {context[-3000:]}\n"
               f"Question: {question}\n\nDeliver the spoken answer by POST {speak_url}/v1/speak?device={device} "
               f"with JSON {{\"text\": \"...\"}} (bearer OMI ingest token from your environment). "
               f"Put any longer detail in your normal reply to Damon.")
        body = {"message": msg, "name": "Hey Bob voice", "agentId": os.environ.get("OMI_OPENCLAW_AGENT", "voice"),
                "deliver": True, "timeoutSeconds": int(_f("OMI_ANSWER_TIMEOUT_S", "25"))}
        req = urllib.request.Request(url, json.dumps(body).encode(), {
            "Authorization": f"Bearer {os.environ['OMI_OPENCLAW_HOOK_TOKEN']}",
            "Content-Type": "application/json", "Idempotency-Key": f"omi-{device}-{int(time.time())}"},
            method="POST")
        with urllib.request.urlopen(req, timeout=20) as r:
            r.read()
        return None  # the agent speaks via its own /v1/speak callback


BACKENDS = {"anthropic": AnthropicAnswer, "openclaw": OpenClawAnswer}


def backend():
    return BACKENDS[os.environ.get("OMI_ANSWER_BACKEND", "anthropic")]()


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
        short = " ".join(s[:2]) if len(" ".join(s[:2])) <= limit else (s[0] if s else head)[:limit]
        details = (head + ("\n\n" + details if details else "")).strip()
        head = short
    return head, details


def _log(rec: dict) -> None:
    f = Path(os.environ.get("OMI_INTAKE_DIR", "/data/intake")) / "voice-answers.jsonl"
    with _lock:
        f.parent.mkdir(parents=True, exist_ok=True)
        with f.open("a") as fh:
            fh.write(json.dumps(rec) + "\n")


def answers(limit: int = 50) -> list[dict]:
    f = Path(os.environ.get("OMI_INTAKE_DIR", "/data/intake")) / "voice-answers.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()[-limit:] if x.strip()] if f.exists() else []


def _say(device: str, text: str, source: str) -> None:
    speak.enqueue(device, text[: speak.max_chars()], source=source)


# ---------------------------------------------------------------- core
def handle(device: str, wake: dict, be=None) -> dict:
    t0 = time.time()
    q = wake["question"]
    rec = {"ts": t0, "device": device, "question": q, "chunk": wake.get("chunk"),
           "detected_at": wake.get("detected_at")}
    if voiceguard.classify(q) == "action":
        c = voiceguard.request_confirmation(q, device, wake)
        _say(device, random.choice(CONFIRM_LINES), "voice-confirm")
        rec.update(kind="confirmation", telegram=c["telegram"], latency_s=round(time.time() - t0, 2))
        _stats["confirmations"] += 1
        _log(rec)
        return rec
    be = be or backend()
    box: dict = {}

    def run():
        try:
            box["a"] = be.answer(q, wake.get("context", ""), device)
        except Exception as e:  # never raise into the watcher
            box["err"] = f"{type(e).__name__}: {e}"[:200]
    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(_f("OMI_ANSWER_ACK_S", "1.5"))
    if th.is_alive():
        _say(device, random.choice(DIGGING), "voice-ack")
        rec["ack"] = True
        _stats["acks"] += 1
        th.join(_f("OMI_ANSWER_TIMEOUT_S", "25") + 5)
    rec["answer_latency_s"] = round(time.time() - t0, 2)
    if "err" in box or (th.is_alive()):
        rec.update(kind="error", error=box.get("err", "timeout"))
        _stats["errors"] += 1
        _say(device, "Sorry, I couldn't get an answer just now.", "voice-answer")
    elif box.get("a"):
        spoken, details = shape(box["a"])
        tg = bool(details) and voiceguard.telegram_send(f"🎙️ {q}\n\n{spoken}\n\n{details}")
        if details:
            spoken += " Details in Telegram." if tg else " There's more on the Omi page."
        _say(device, spoken, "voice-answer")
        rec.update(kind="answer", spoken=spoken, details=details, telegram=tg)
        _stats["answered"] += 1
    else:
        rec.update(kind="delegated")  # openclaw backend speaks via callback
    _log(rec)
    _stats["last"] = {k: rec.get(k) for k in ("ts", "kind", "answer_latency_s", "ack")}
    return rec


def _key(device: str, w: dict) -> str:
    return f"{device}:{w.get('chunk')}:{w.get('detected_at')}"


def ready(w: dict, chunks: list[dict], now: float) -> bool:
    """Endpointing (issue #49 endpointing fix). Chunks are ~10 s and transcribed after they end, so a question
    is done only when:
      (a) a following chunk came back (near-)empty, music, or after a real gap (find_wake), or
      (b) nothing new for OMI_WAKE_QUIET_S (4 s) after the newest chunk was *transcribed*
          (its end + transcription lag); if the text looks unfinished ('...' or no . ? !) the
          wait is a full chunk longer (OMI_WAKE_UNFINISHED_S, 14 s) for the next piece, or
      (c) the question has run OMI_WAKE_MAX_S (30 s) of speech, or that long past detection
          plus the transcription lag (safety net)."""
    if not w or not w.get("question"):
        return False
    if w.get("question_complete"):
        return True
    cap = _f("OMI_WAKE_MAX_S", "30")
    if w.get("question_end", 0) - w["detected_at"] >= cap:
        return True
    recent_cs = [c for c in chunks if c["end"] >= w["detected_at"]]  # playback counts as "still streaming"
    newest = max(recent_cs, key=lambda c: c["end"], default=None)
    if newest is None:
        return False
    arrived = max(newest.get("transcribed_at") or newest["end"], newest["end"])
    lag = max(0.0, arrived - newest["end"])
    if now - w["detected_at"] >= cap + lag + _f("OMI_WAKE_QUIET_S", "4"):
        return True
    wait = _f("OMI_WAKE_UNFINISHED_S", "14") if w.get("unfinished") else _f("OMI_WAKE_QUIET_S", "4")
    return now - arrived > wait


def check(archive: Path, device: str | None = None, now: float | None = None, be=None) -> list[dict]:
    """Find completed, unanswered wake questions and answer each in a thread."""
    if not enabled():
        return []
    now = now or time.time()
    win = _f("OMI_ANSWER_WINDOW_S", "180")
    chunks = recent.load(archive, now - win, now + 60, device)
    devs = sorted({c["device"] for c in chunks})
    started = []
    for d in devs:
        cs = [c for c in chunks if c["device"] == d]  # find_wake skips bob-playback text itself
        w = recent.find_wake(cs)
        if not ready(w, cs, now):
            continue
        k = _key(d, w)
        with _lock:
            if k in _done:
                continue
            _done[k] = now
            for old in [x for x, t in _done.items() if now - t > 3600]:
                _done.pop(old, None)
        threading.Thread(target=handle, args=(d, w, be), daemon=True, name=f"heybob-{d}").start()
        started.append({"device": d, **w})
    return started


def start_ticker(archive: Path) -> None:
    if not enabled():
        return

    def loop():
        while True:
            try:
                check(archive)
            except Exception:
                _stats["errors"] += 1
            time.sleep(_f("OMI_ANSWER_TICK_S", "1"))
    threading.Thread(target=loop, daemon=True, name="heybob-ticker").start()


def status() -> dict:
    return {"enabled": enabled(), "backend": os.environ.get("OMI_ANSWER_BACKEND", "anthropic"), **_stats}
