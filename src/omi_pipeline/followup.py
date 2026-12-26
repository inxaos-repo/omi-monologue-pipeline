"""Conversation mode: a short follow-up window after Bob finishes speaking.

After a reply plays (phone POST /v1/speak/played), the device's window opens for OMI_FOLLOWUP_WINDOW_S
(8 s). Speech starting within OMI_FOLLOWUP_START_S (3 s) of playback end that looks addressed to Bob
becomes a new turn without a wake word, chained to the previous turn (parent_turn_id, same
conversation_id, same voice session). Each reply restarts the window. Closed by: timeout, an end phrase
("thanks", "that's all", "never mind", "stop"), a fresh wake word, a media/confirmation reply, or speech
that does not look like it is for Bob (dropped and logged). TTS echo (bob_playback chunks, or text that
matches what Bob just said) never counts.

Settings: OMI_FOLLOWUP (1; 0 disables), OMI_FOLLOWUP_WINDOW_S (8), OMI_FOLLOWUP_START_S (3),
OMI_FOLLOWUP_OPEN (always | question: only after replies ending in "?"), OMI_FOLLOWUP_THRESHOLD (0.5),
OMI_FOLLOWUP_SPEAKER (wearer label, default "damon"), OMI_FOLLOWUP_CLASSIFIER (rules | haiku).
Every open/accept/drop/close is logged to the ledger telemetry with the parent turn_id.
"""
from __future__ import annotations

import os
import re
import threading
import time

from . import clock, guests, ledger, recent, voices

_lock = threading.Lock()
_win: dict = {}     # device -> window state
_opened: dict = {}  # device -> {"at": when we told it that the window is open, "mark": the wake time the app put on that recording}
_before: dict = {}  # device -> the same of the windows before, 10 minutes: pieces of them can still come, and are no "Hey Bob" either
_reply: dict = {}   # device -> {"turn_id", "text", "source"} for the reply now queued/playing

END_RE = re.compile(r"^\W*(?:ok(?:ay)?\W+|cool\W+|great\W+|perfect\W+|alright\W+)*(?:thanks?(?: you)?(?: bob)?|thank you(?: bob)?|cheers"
                    r"|that'?s (?:all|it|everything)(?: for now)?|never ?mind|nevermind|stop|no(?:pe)?,? (?:that'?s|i'?m) (?:good|fine|all)"
                    r"|(?:i'?m )?(?:good|done)(?: thanks?)?|forget it|cancel)\W*(?:bob)?\W*$", re.I)
NO_OPEN = ("queued for your ok", "reply ok", "want me to")  # gated replies: OK comes via Telegram
_NOT_BOB = re.compile(r"^\W*(?:hey |hi )?(?:honey|babe|baby|mom|dad|dude|guys|sweetie|kids?)\b", re.I)
_QUESTIONY = re.compile(r"\b(what|why|how|when|where|who|which|can you|could you|would you|will you|do you|did you|"
                        r"is it|are there|is there|and|also|what about|how about|tell me|turn|set|play|make|add|remind|"
                        r"check|show|open|send|yes|yeah|yep|no|nope|sure|ok|okay|do it|go ahead|please|bob|you|it|that)\b", re.I)


def _f(name: str, default: str) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


def enabled() -> bool:
    if os.environ.get("OMI_FOLLOWUP", "1").lower() in ("0", "false", "no", "off"):
        return False
    from . import mode
    return mode.followup_allowed()  # silent mode: window stays closed (nothing is spoken to follow up on)


def note_reply(device: str, turn_id: str | None, text: str, source: str) -> None:
    with _lock:
        _reply[device] = {"turn_id": turn_id, "text": text or "", "source": source}


def on_played(tr: dict) -> dict | None:
    """Called by turns when a reply finished playing. Opens (or restarts) the window."""
    dev = tr.get("device")
    if not enabled() or not dev:
        return None
    end = (tr.get("t") or {}).get("playback_end")
    end = end / 1000 if end else time.time()
    with _lock:
        rep = _reply.pop(dev, None) or {}
    text = rep.get("text", "")
    kind = tr.get("kind")
    why = None
    if kind in ("media", "confirmation", "suppressed"):
        why = f"kind-{kind}"
    elif any(p in text.lower() for p in NO_OPEN):
        why = "gated-reply"
    elif os.environ.get("OMI_FOLLOWUP_OPEN", "always") == "question" and not text.rstrip().endswith("?"):
        why = "not-a-question"
    elif int(tr.get("followup_unsure") or 0) >= _f("OMI_FOLLOWUP_UNSURE_MAX", "2"):
        why = "nobody-recognised"  # the television can keep a conversation going: the next words need a "Hey Bob"
        if text.rstrip().endswith("?"):
            threading.Thread(target=_in_telegram, args=(text,), daemon=True, name="followup-telegram").start()
    elif other := _busy():
        why = f"{other}-has-the-word"  # it would hear Bob there, or what he says to that one
    if why:
        close(dev, why, quiet=dev not in _win)
        ledger.log("skip", "followup-not-opened:" + why, turn_id=tr.get("turn_id"), device=dev)
        return None
    w = {"device": dev, "state": "open", "parent_turn_id": tr.get("turn_id"),
         "conversation_id": tr.get("conversation_id") or tr.get("turn_id"),
         "depth": int(tr.get("followup_depth") or 0), "unsure": int(tr.get("followup_unsure") or 0), "playback_end": end,
         "until": end + _f("OMI_FOLLOWUP_WINDOW_S", "8"), "reply_text": text[:500],
         "reply_question": text.rstrip().endswith("?"), "opened_at": time.time()}
    with _lock:
        _win[dev] = w
        _before[dev] = [o for o in [*_before.get(dev, []), *([_opened[dev]] if dev in _opened else [])] if time.time() - o["at"] < 600]
        _opened[dev] = {"at": time.time(), "mark": None, "his": None}
    ledger.log("open", "followup-window", turn_id=w["parent_turn_id"], conversation_id=w["conversation_id"],
               device=dev, until=round(w["until"], 3), window_s=_f("OMI_FOLLOWUP_WINDOW_S", "8"))
    return public(w)


def _in_telegram(text: str) -> None:
    from . import voiceguard
    voiceguard.telegram_send(f"🎙️ Bob asked: {text}\nI've stopped listening: I couldn't tell whether the last answers were yours. Answer here, or say \"Hey Bob\".")


def public(w: dict | None) -> dict:
    if not w:
        return {"open": False}
    now = time.time()
    return {"open": w["state"] in ("open", "pending"), "state": w["state"], "turn_id": w["parent_turn_id"],
            "conversation_id": w["conversation_id"], "until": round(w["until"], 3),
            "remaining_s": round(max(0.0, w["until"] - now), 2)}


def state(device: str) -> dict:
    tick()
    with _lock:
        w = _win.get(device)
    return {**public(w), "open": False} if w and w["state"] == "open" and _busy() else public(w)  # it stops recording; what it has is still looked at


def close(device: str, reason: str, quiet: bool = False) -> None:
    with _lock:
        w = _win.pop(device, None)
    if w and not quiet:
        ledger.log("close", "followup-" + reason, turn_id=w["parent_turn_id"],
                   conversation_id=w["conversation_id"], device=device,
                   open_s=round(time.time() - w["playback_end"], 2))


def tick(now: float | None = None) -> None:
    now = now or time.time()
    with _lock:
        late = [d for d, w in _win.items() if now > w["until"] + (30 if w["state"] == "open" else 0)]
    # +30 s: let late transcription of speech that started inside the window still arrive
    for d in late:
        close(d, "timeout")


def _busy() -> str | None:
    from . import room
    return room.busy()


def is_mark(device: str, wake_ms) -> bool:
    """Not a "Hey Bob": the app puts a wake time on the recording of the follow-up window as well, the moment it hears from us that the window is open. A real one in the
    window comes later and has a time of its own."""
    if not wake_ms:
        return False
    with _lock:
        return bool(o := _opened.get(device)) and _marks(device, o, wake_ms)


def _marks(device: str, o: dict, wake_ms) -> bool:
    if o["mark"] is None:
        t = float(wake_ms) / 1000
        if -0.3 <= (clock.ours(device, t) or 0) - o["at"] <= 1.0 or -0.3 <= t - o["at"] <= 1.0:
            o["mark"] = int(wake_ms)
    return o["mark"] == int(wake_ms)


def past_mark(device: str, wake_ms) -> bool:
    """The recording of a window before this one."""
    with _lock:
        return bool(wake_ms) and any(_marks(device, o, wake_ms) for o in _before.get(device, []))


def not_his(device: str, c: dict) -> bool:
    """Heard while another device was talking, and no "Hey Bob" in it."""
    if not (c.get("text") or "").strip() or recent.has_wake(c["text"]):
        return False
    a, b = clock.ours(device, float(c["start"])), clock.ours(device, float(c["end"]))
    if float(c["start"]).is_integer() and c.get("received_at"):  # the app names whole seconds: it may have ended up to 1 s later, but not after it arrived
        b = max(b, min(b + 1, float(c["received_at"]) - clock.FLIGHT_S))
    return voices.over(device, a, b) >= 0.2


def only_his(device: str, cs: list[dict]) -> bool:
    """Takes such words out of the recording of the follow-up window. Joined texts of it go as well, they hold the same sound. -> something was taken out"""
    mine = [c for c in cs if is_mark(device, c.get("wake_ms"))]
    bad = [c for c in mine if not_his(device, c)]
    for c in bad:
        text = c["text"]
        c.update(text="", other_voice=True)
        with _lock:
            new = c["name"] not in _told
            _told[c["name"]] = time.time()
            for k in [k for k, t in _told.items() if time.time() - t > 3600]:
                _told.pop(k)
        if new:
            ledger.log("drop", "followup-another-speaker-talks", device=device, chunk=c["name"], **({} if guests.on() else {"text": text[:200]}))
    if bad:
        for c in mine:
            if not recent.has_wake((c.get("wake_stitch") or {}).get("text") or ""):
                c["wake_stitch"] = None
    return bool(bad)


_told: dict[str, float] = {}


def is_echo(text: str, reply: str) -> bool:
    if not text or not reply:
        return False
    return ledger.similarity(text, reply) >= 0.6


def score(text: str, start_delta: float, speaker: str | None, reply_question: bool) -> tuple[float, dict]:
    """Rules classifier, 0..1. Timing + speaker + addressed-to-Bob plausibility."""
    f = {}
    s = 0.0
    # late in the window counts a little less, not more and more: he was asked, and may think first. An ordinary answer after 4 s was lost
    f["timing"] = 0.35 if start_delta <= _f("OMI_FOLLOWUP_START_S", "3") else 0.25 if start_delta <= _f("OMI_FOLLOWUP_WINDOW_S", "8") else 0.0
    me = os.environ.get("OMI_FOLLOWUP_SPEAKER", "damon").lower()
    sp = (speaker or "unlabeled").lower()
    f["speaker"] = 0.25 if sp == me else (0.1 if sp in ("unlabeled", "", "unknown") else -0.6)
    w = ledger.words(text)
    t = text.strip()
    p = 0.0
    if _QUESTIONY.search(t):
        p += 0.2
    if t.endswith("?"):
        p += 0.1
    if reply_question and len(w) <= 12:
        p += 0.15  # an answer to Bob's question
    if _NOT_BOB.search(t):
        p -= 0.6
    if len(w) > 40:
        p -= 0.15   # long monologue: likely talking to someone else / dictating
    f["plausible"] = round(p, 2)
    s = f["timing"] + f["speaker"] + p
    return max(0.0, min(1.0, s)), f


def _haiku(text: str, reply: str) -> float | None:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    try:
        import json, urllib.request
        body = {"model": os.environ.get("OMI_FOLLOWUP_MODEL", "claude-haiku-4-5"), "max_tokens": 5,
                "messages": [{"role": "user", "content":
                              f"An assistant named Bob just said: \"{reply[:400]}\"\nRight after, the user said: \"{text[:400]}\"\n"
                              "Is the user talking to Bob (a follow-up), not someone else? Answer only a probability 0-1."}]}
        r = urllib.request.Request("https://api.anthropic.com/v1/messages", json.dumps(body).encode(),
                                   {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        out = json.load(urllib.request.urlopen(r, timeout=2.5))
        return float(re.findall(r"[01](?:\.\d+)?", out["content"][0]["text"])[0])
    except Exception:
        return None


def find(device: str, cs: list[dict], wake: dict | None) -> dict | None:
    """Look for a follow-up in the open window. Returns a wake-shaped dict (with "followup") or None.
    A real wake word after playback closes the window: it is a fresh turn."""
    tick()
    with _lock:
        w = _win.get(device)
        if not w or w["state"] != "open":
            return None
        w = dict(w)
    if wake and is_mark(device, wake.get("wake_ms")) and not said_wake(device, cs):
        return None  # not a "Hey Bob" but this window's own recording: reply() looks at it
    if wake and float(wake.get("detected_at") or 0) >= w["playback_end"] - 1:
        close(device, "wake")
        return None
    pe = w["playback_end"]
    after = [c for c in cs if c.get("end", 0) > pe + 0.5 and c.get("start", 0) <= w["until"]]
    first = None
    for i, c in enumerate(after):
        txt = (c.get("text") or "").strip()
        if c.get("bob_playback") or c.get("music") or c.get("dictation") or not txt:
            continue
        if is_echo(txt, w["reply_text"]) or not_his(device, c):
            continue
        first = i
        break
    if first is None:
        return None
    c0 = after[first]
    parts = [c0["text"].strip()]
    names = [c0["name"]]
    for c in after[first + 1:]:
        if c.get("bob_playback") or c.get("music") or not (c.get("text") or "").strip() or not_his(device, c):
            break
        parts.append(c["text"].strip())
        names.append(c["name"])
    q = " ".join(parts)
    delta = max(0.0, float(c0["start"]) - pe)
    key = f"{device}:fu:{c0['name']}"
    base = {"parent_turn_id": w["parent_turn_id"], "conversation_id": w["conversation_id"],
            "depth": w["depth"] + 1, "start_delta_s": round(delta, 2), "playback_end": pe}
    if END_RE.match(q):
        close(device, "end-phrase")
        ledger.log("drop", "followup-end-phrase", turn_id=w["parent_turn_id"], device=device, text=q[:200], chunk=c0["name"])
        return {"_handled": key}
    sc, feats = score(q, delta, c0.get("speaker"), w["reply_question"])
    if os.environ.get("OMI_FOLLOWUP_CLASSIFIER", "rules") == "haiku" and 0.25 <= sc < 0.75:
        h = _haiku(q, w["reply_text"])
        if h is not None:
            feats["haiku"] = h
            sc = round(0.5 * sc + 0.5 * h, 3)
    thr = _f("OMI_FOLLOWUP_THRESHOLD", "0.5")
    if sc < thr or delta > _f("OMI_FOLLOWUP_WINDOW_S", "8"):
        close(device, "not-for-bob")
        ledger.log("drop", "followup-below-threshold", turn_id=w["parent_turn_id"], device=device, text=q[:200],
                   score=round(sc, 3), threshold=thr, features=feats, chunk=c0["name"])
        return {"_handled": key}
    return {"chunk": c0["name"], "detected_at": float(c0["start"]), "question": q, "chunks": names,
            "question_end": float(after[min(first + len(parts) - 1, len(after) - 1)]["end"]),
            "unfinished": recent.unfinished(q), "question_complete": False,
            "context": w["reply_text"], "followup": {**base, "unsure": 0 if known(feats) else w["unsure"] + 1, "score": round(sc, 3), "features": feats}, "_key": key}


def said_wake(device: str, cs: list[dict]) -> bool:
    """He says "Hey Bob" in the window."""
    return any(recent.has_wake(c.get("text") or "") for c in cs if not c.get("preroll") and is_mark(device, c.get("wake_ms")))


# whole answers, however short: "No." is otherwise taken for silence and "Yes, please." for half a sentence
ANSWER = re.compile(r"\W*(?:(?:yes|yeah|yep|yup|no|nope|nah|sure|ok|okay|please|do it|do that|go ahead|not now|not yet|later|both|neither|the (?:first|second|third|last|other|left|right)(?: one)?|bob)\b\W*){1,4}", re.I)


def reply(device: str, cs: list[dict], w: dict) -> dict | None:
    """The recording of the window has a wake time of its own, so it comes in like a "Hey Bob" (`w`, from recent.find_wake). It is a reply to what Bob asked.
    -> None: not such a recording. {}: nothing to do. Else the turn, with "reply": {"ok": is it for Bob, "asked": Bob had asked something, "end": he ends it}."""
    if not is_mark(device, w.get("wake_ms")) and past_mark(device, w.get("wake_ms")):
        called = any(recent.has_wake(c.get("text") or "") for c in cs if not c.get("preroll") and c.get("wake_ms") == w["wake_ms"])
        return None if called else {}  # it came in late, and Bob has answered meanwhile
    if not is_mark(device, w.get("wake_ms")) or said_wake(device, cs):
        return None
    with _lock:
        win, o = dict(_win.get(device) or {}), dict(_opened.get(device) or {})
    if not win or o.get("his") is False:
        return {}
    mine = [c for c in cs if is_mark(device, c.get("wake_ms")) and not c.get("preroll") and (c.get("text") or "").strip() and not c.get("bob_playback") and not c.get("music")]
    raw = " ".join(c["text"].strip() for c in mine)
    q = str(w.get("question") or "").strip()
    if recent.near_empty(q):
        q = raw if ANSWER.fullmatch(raw) else ""
    if not q or is_echo(q, win["reply_text"]):
        return {}  # nobody said anything: nothing is said about it either
    first = mine[0] if mine else {}
    delta = max(0.0, (clock.ours(device, float(first["start"])) or 0) - win["playback_end"]) if first else 0.0
    sc, feats = score(q, delta, first.get("speaker"), win["reply_question"])
    return {**w, "question": q, "context": win["reply_text"],
            "reply": {"ok": bool(o.get("his")) or sc >= _f("OMI_FOLLOWUP_THRESHOLD", "0.5"), "asked": win["reply_question"], "end": bool(END_RE.match(q))},
            "followup": {"parent_turn_id": win["parent_turn_id"], "conversation_id": win["conversation_id"], "depth": win["depth"] + 1, "unsure": 0 if known(feats) else win["unsure"] + 1,
                         "start_delta_s": round(delta, 2), "playback_end": win["playback_end"], "score": round(sc, 3), "features": feats}}


def known(features: dict | None) -> bool:
    """The voice was recognised as his. Mostly it isn't: who speaks is only known later."""
    return float((features or {}).get("speaker") or 0) >= 0.25


def not_for_bob(device: str, w: dict) -> None:
    """A finished reply that isn't one, or that ends the conversation."""
    with _lock:
        if _opened.get(device):
            _opened[device]["his"] = False
    why = "end-phrase" if w["reply"]["end"] else "not-for-bob"
    close(device, why)
    ledger.log("drop", "followup-end-phrase" if w["reply"]["end"] else "followup-below-threshold", turn_id=w["followup"]["parent_turn_id"], device=device,
               text=str(w["question"])[:200], score=w["followup"]["score"], features=w["followup"]["features"], chunk=w["chunk"])


def accepted(device: str, fu: dict) -> None:
    with _lock:
        if _opened.get(device) and _opened[device]["mark"]:
            _opened[device]["his"] = True  # what he adds belongs to it
        w = _win.get(device)
        if w:
            w["state"] = "pending"   # stays alive until this follow-up's reply plays (restarts window)
            w["until"] = max(w["until"], time.time() + 120)
    ledger.log("act", "followup-accepted", turn_id=fu.get("parent_turn_id"), device=device,
               score=fu.get("score"), start_delta_s=fu.get("start_delta_s"), conversation_id=fu.get("conversation_id"))


def all_states() -> dict:
    tick()
    with _lock:
        return {d: public(w) for d, w in _win.items()}


def reset() -> None:
    with _lock:
        _win.clear(); _reply.clear(); _opened.clear(); _before.clear(); _told.clear()
