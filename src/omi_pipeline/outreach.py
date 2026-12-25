"""Outbound voice turn: Bob brings something up by voice and waits for Damon's answer.

POST /v1/outreach {"text", "urgency": "normal"|"urgent", "source": "main"|"automation:<id>"|...,
                   "reply_to": "hook:voice:<x>" (optional), "device": "omi-phone", "ref": "<item id>"}
GET  /v1/outreach/<id>?wait=40      -> record (status queued|spoken|answered|no-answer|telegram|dropped)
GET  /v1/outreach                   -> recent records

Delivery (mode-aware, via mode.py + surfaces.py from voice_modes; stubbed to "normal"/Telegram when
those modules are absent):
  normal mode -> phone buzz + speech (speak queue, source "outreach"), then the follow-up window
                 (followup.py) opens with this outreach as its parent turn, so Damon answers without the
                 wake word. The accepted answer is attached to the record (by turn_id) instead of going
                 to the voice agent.
  silent mode, or the "voice" surface toggled off -> surfaces.deliver() (Telegram). Nothing is spoken.
Timing: urgent may interrupt (asks the phone to duck/pause media); normal waits for a quiet moment
(no Omi speech from Damon for OMI_OUTREACH_QUIET_S, 4 s) and for Bob's own queue to be idle, up to
OMI_OUTREACH_MAX_WAIT_S (600 s) then falls back to Telegram. Quiet hours 23:00-08:00 (local
OMI_TZ) -> Telegram unless urgent. Throttle: OMI_OUTREACH_PER_HOUR (4) voice outreaches per hour;
over that -> Telegram. No answer within the window -> Telegram "asked by voice, no answer". Never
repeated by voice.
Gated actions: the answer is returned as text to the caller; it never executes anything here. An
approval spoken in reply counts only where the existing gate rules already accept voice; otherwise the
caller replies "Queued for your OK" (see voiceguard/haact).
Every outreach is a ledger event (source "omi-wake-outreach", key "outreach:<id>") so a later Telegram
reply is classified as a continuation of the same conversation; telemetry rows go to the ledger log.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import threading
import time
import urllib.request
import uuid
from pathlib import Path

from . import ledger

_lock = threading.Lock()
_cond = threading.Condition(_lock)
_recs: dict[str, dict] = {}      # id -> record
_by_item: dict[str, str] = {}    # speak item id -> outreach id
_by_turn: dict[str, str] = {}    # turn_id -> outreach id
_sent: list[float] = []          # voice outreach timestamps (throttle)
_archive: Path | None = None
_ticker: threading.Thread | None = None


def _f(name: str, default: str) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


def configure(archive: Path | str) -> None:
    global _archive
    _archive = Path(archive)


# ---- dependencies (voice_modes) with documented-interface stubs -------------------------------
def _mode() -> str:
    try:
        from . import mode  # voice_modes PR: mode.current() -> "normal" | "silent"
        return mode.current()
    except Exception:  # noqa: BLE001 - not landed yet: behave as today (normal)
        return "normal"


def _voice_surface_on() -> bool:
    try:
        from . import surfaces  # voice_modes PR: surfaces.enabled(target) -> bool
        return surfaces.enabled("voice")
    except Exception:  # noqa: BLE001
        return True


def _text_deliver(text: str) -> list[str]:
    """Silent-mode / fallback route. Uses the output-surfaces layer when present."""
    try:
        from . import surfaces
        res = surfaces.deliver(text, _mode() if _mode() != "normal" else "silent")
        ok = [r.get("target") for r in res if r.get("ok")]
        if ok:
            return ok
    except Exception:  # noqa: BLE001
        pass
    from . import voiceguard
    return ["telegram"] if voiceguard.telegram_send(text) else []


# ---- policy --------------------------------------------------------------------------------
def _local(now: float) -> dt.datetime:
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.fromtimestamp(now, ZoneInfo(os.environ.get("OMI_TZ", "America/Los_Angeles")))
    except Exception:  # noqa: BLE001
        return dt.datetime.fromtimestamp(now)


def quiet_hours(now: float | None = None) -> bool:
    h = _local(now or time.time()).hour
    a, b = int(_f("OMI_OUTREACH_QUIET_FROM", "23")), int(_f("OMI_OUTREACH_QUIET_TO", "8"))
    return (h >= a or h < b) if a > b else (a <= h < b)


def throttled(now: float | None = None) -> bool:
    now = now or time.time()
    with _lock:
        _sent[:] = [t for t in _sent if now - t < 3600]
        return len(_sent) >= int(_f("OMI_OUTREACH_PER_HOUR", "4"))


def busy(device: str, now: float | None = None) -> str | None:
    """Why now is not a quiet moment: Damon talking (Omi speech in the last few s) or Bob speaking."""
    now = now or time.time()
    from . import speak
    if speak.spoken_since(device, now - _f("OMI_OUTREACH_GAP_S", "3")):
        return "bob-speaking"
    try:
        from . import followup
        if followup.state(device).get("open"):
            return "conversation-open"
    except Exception:  # noqa: BLE001
        pass
    if _archive is None:
        return None
    from . import recent
    try:
        cs = recent.load(_archive, now - _f("OMI_OUTREACH_QUIET_S", "4"), now + 1, device)
    except Exception:  # noqa: BLE001
        return None
    if any((c.get("text") or "").strip() and not c.get("bob_playback") and not c.get("music")
           and c.get("end", 0) >= now - _f("OMI_OUTREACH_QUIET_S", "4") for c in cs):
        return "damon-speaking"
    return None


# ---- records -------------------------------------------------------------------------------
def _tele(rec: dict, event: str, **kw) -> None:
    ledger.log("outreach", event, source="outreach", outreach_id=rec["id"], turn_id=rec["turn_id"],
               trigger=rec["source"], urgency=rec["urgency"], surface=rec.get("surface"),
               status=rec["status"], **kw)


def public(rec: dict) -> dict:
    return {k: v for k, v in rec.items() if not k.startswith("_")}


def ask(text: str, urgency: str = "normal", source: str = "main", device: str = "omi-phone",
        reply_to: str | None = None, ref: str | None = None, now: float | None = None) -> dict:
    text = " ".join(str(text or "").split())
    if not text:
        raise ValueError("empty text")
    if urgency not in ("normal", "urgent"):
        raise ValueError("urgency must be normal|urgent")
    from . import room, spoken
    if room.one_brain(device) and spoken.secret(text):
        raise ValueError(spoken.REFUSED)
    now = now or time.time()
    oid = uuid.uuid4().hex[:12]
    rec = {"id": oid, "turn_id": "out-" + oid, "ts": round(now, 3), "text": text[:600], "urgency": urgency,
           "source": source[:80], "device": device, "reply_to": reply_to, "ref": ref, "status": "queued",
           "surface": None, "answer": None, "answered": False, "latency_s": None, "fallback": None}
    ev = ledger.admit("omi-wake-outreach", device, text, key=f"outreach:{ref or oid}", ts=now, turn_id=rec["turn_id"])
    rec["ledger"] = {"event_id": ev.get("event_id"), "reason": ev.get("reason")}
    with _lock:
        dup = ref and any(r.get("ref") == ref and now - r["ts"] < 86400 for r in _recs.values())
    if dup or not ev.get("act", True):  # same item already brought up (ref dedupe)
        rec["status"] = "dropped"
        rec["fallback"] = "duplicate:" + str(ev.get("reason"))
        _tele(rec, "outreach-duplicate")
        return public(rec)
    with _lock:
        _recs[oid] = rec
        _by_turn[rec["turn_id"]] = oid
        for k in [k for k, r in _recs.items() if now - r["ts"] > 86400]:
            _recs.pop(k, None)
    _tele(rec, "outreach-new", text=text[:200])
    _route(rec, now)
    _start_ticker()
    return public(rec)


def _to_text(rec: dict, why: str, note: str | None = None) -> None:
    body = f"🔔 {rec['text']}" + (f"\n({note})" if note else "")
    got = _text_deliver(body)
    with _cond:
        rec["status"], rec["surface"], rec["fallback"] = "telegram", ",".join(got) or "none", why
        rec["_done"] = True
        _cond.notify_all()
    _tele(rec, "outreach-text", why=why)


def _route(rec: dict, now: float) -> None:
    if _mode() != "normal" or not _voice_surface_on():
        return _to_text(rec, "silent-mode" if _mode() != "normal" else "voice-surface-off")
    if rec["urgency"] != "urgent":
        if quiet_hours(now):
            return _to_text(rec, "quiet-hours")
        if throttled(now):
            return _to_text(rec, "throttled")
    _try_speak(rec, now)


def _try_speak(rec: dict, now: float) -> bool:
    if rec["status"] != "queued":
        return False
    if rec["urgency"] != "urgent":
        why = busy(rec["device"], now)
        if why:
            if now - rec["ts"] > _f("OMI_OUTREACH_MAX_WAIT_S", "600"):
                _to_text(rec, "no-quiet-moment:" + why)
            else:
                rec["waiting_on"] = why
            return False
    from . import followup, speak
    item = speak.enqueue(rec["device"], rec["text"], source="outreach")
    if isinstance(item, dict) and item.get("suppressed"):  # mode flipped in between
        _to_text(rec, "silent-mode")
        return False
    with _lock:
        rec.update(status="spoken", surface="voice", spoken_at=round(time.time(), 3), speak_id=item.get("id"),
                   duck=rec["urgency"] == "urgent" or _f("OMI_OUTREACH_DUCK", "1") > 0)
        rec.pop("waiting_on", None)
        _by_item[str(item.get("id"))] = rec["id"]
        _sent.append(time.time())
    followup.note_reply(rec["device"], rec["turn_id"], rec["text"], "outreach")
    _tele(rec, "outreach-spoken", speak_id=item.get("id"), wait_s=round(time.time() - rec["ts"], 2))
    return True


def speak_meta(item_id: str) -> dict:
    """Extra fields for /v1/speak/next: haptic buzz before speech, duck media (urgent, or always when OMI_OUTREACH_DUCK=1, the default)."""
    with _lock:
        oid = _by_item.get(str(item_id))
        rec = _recs.get(oid) if oid else None
    if not rec:
        return {}
    return {"outreach": True, "buzz": "outreach", "duck": bool(rec.get("duck")), "expect_reply": True}


def on_played(item_id: str, end: float | None) -> dict | None:
    """Phone reported playback end for an outreach item: open the follow-up window on its turn."""
    with _lock:
        oid = _by_item.get(str(item_id))
        rec = _recs.get(oid) if oid else None
    if not rec:
        return None
    from . import followup
    end_s = end if end else time.time()
    if end_s > 1e12:
        end_s /= 1000
    rec["played_at"] = round(end_s, 3)
    followup.note_reply(rec["device"], rec["turn_id"], rec["text"], "outreach")
    fu = followup.on_played({"device": rec["device"], "turn_id": rec["turn_id"], "conversation_id": rec["turn_id"],
                             "kind": "outreach", "t": {"playback_end": end_s * 1000}})
    rec["window_until"] = (fu or {}).get("until") or end_s + _f("OMI_FOLLOWUP_WINDOW_S", "8")
    _tele(rec, "outreach-played", window=bool(fu))
    return fu


def owns(parent_turn_id: str | None) -> bool:
    with _lock:
        return bool(parent_turn_id) and parent_turn_id in _by_turn


def answer(parent_turn_id: str, text: str, device: str, score: float | None = None) -> dict | None:
    """Damon's spoken answer arrived in the outreach follow-up window. Attach it and notify the caller."""
    with _lock:
        oid = _by_turn.get(parent_turn_id)
        rec = _recs.get(oid) if oid else None
    if not rec or rec.get("answered"):
        return None
    from . import followup, voiceguard
    t0 = rec.get("played_at") or rec.get("spoken_at") or rec["ts"]
    with _cond:
        rec.update(status="answered", answered=True, answer_device=device, answer=text[:1000], answered_at=round(time.time(), 3),
                   latency_s=round(time.time() - t0, 2), answer_score=score)
        rec["_done"] = True
        _cond.notify_all()
    followup.close(device, "outreach-answered")
    _tele(rec, "outreach-answered", answer=text[:300], latency_s=rec["latency_s"])
    voiceguard.telegram_send(f"🎙️ Bob asked: {rec['text']}\nYou said: {text}")
    _hook(rec)
    return rec


def _hook(rec: dict) -> None:
    """Push the answer to the originating session when the gateway hook allows it (hook:voice:*)."""
    to = rec.get("reply_to") or ""
    url, tok = os.environ.get("OMI_OPENCLAW_HOOK_URL", ""), os.environ.get("OMI_OPENCLAW_HOOK_TOKEN", "")
    allowed = tuple(p for p in os.environ.get("OMI_OUTREACH_HOOK_PREFIXES", "hook:voice:").split(",") if p)
    if not (to and url and tok and to.startswith(allowed)):
        return
    msg = (f"[VOICE OUTREACH REPLY] You asked Damon by voice (outreach {rec['id']}, turn {rec['turn_id']}): "
           f"\"{rec['text']}\"\nHe answered out loud: \"{rec['answer']}\"\n"
           f"A spoken approval does not bypass gated actions: if this needs a gated action, reply "
           f"\"Queued for your OK\" and ask for the OK in Telegram.")
    from . import room
    dev = rec.get("answer_device") or rec.get("device")
    body = {"message": msg, "name": "Bob outreach reply",
            "agentId": room.agent(dev) if room.one_brain(dev) else os.environ.get("OMI_OPENCLAW_AGENT", "voice"),
            "sessionKey": to, "sessionMode": "persistent", "deliver": True,
            "channel": os.environ.get("OMI_OPENCLAW_CHANNEL", "telegram"), "to": os.environ.get("OMI_OPENCLAW_TO", "321403065")}
    req = urllib.request.Request(url.rstrip("/") + "/hooks/agent", json.dumps(body).encode(),
                                 {"Authorization": f"Bearer {tok}", "Content-Type": "application/json",
                                  "Idempotency-Key": "outreach-" + rec["id"]}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            rec["hook"] = r.status
    except Exception as e:  # noqa: BLE001
        rec["hook"] = f"error:{type(e).__name__}"


def get(oid: str, wait: float = 0) -> dict | None:
    end = time.time() + max(0.0, min(wait, 55))
    with _cond:
        while True:
            rec = _recs.get(oid)
            if rec is None or rec.get("_done") or time.time() >= end:
                return public(rec) if rec else None
            _cond.wait(min(1.0, end - time.time()))


def recent_list(limit: int = 20) -> list[dict]:
    with _lock:
        return [public(r) for r in sorted(_recs.values(), key=lambda r: r["ts"], reverse=True)[:limit]]


def tick(now: float | None = None) -> None:
    now = now or time.time()
    with _lock:
        recs = list(_recs.values())
    for rec in recs:
        if rec["status"] == "queued":
            _try_speak(rec, now)
        elif rec["status"] == "spoken" and not rec.get("answered"):
            until = rec.get("window_until")
            if until is None:  # not reported played (phone offline): don't leave it hanging. A fixed moment, else it never comes
                until = rec.get("spoken_at", now) + _f("OMI_OUTREACH_PLAY_TIMEOUT_S", "90")
            if until is not None and now > until + _f("OMI_OUTREACH_ANSWER_GRACE_S", "20"):
                with _cond:
                    rec["status"] = "no-answer"
                _to_text(rec, "no-answer", "asked by voice, no answer")
                rec["status"] = "no-answer"


def _start_ticker() -> None:
    global _ticker
    if _ticker and _ticker.is_alive():
        return

    def run():
        while True:
            time.sleep(2)
            try:
                tick()
            except Exception:  # noqa: BLE001
                pass
    _ticker = threading.Thread(target=run, daemon=True, name="outreach-tick")
    _ticker.start()


def reset() -> None:  # tests
    with _lock:
        _recs.clear(); _by_item.clear(); _by_turn.clear(); _sent.clear()
