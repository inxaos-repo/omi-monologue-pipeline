"""Shared input ledger: one place every input path asks "should this act?" before acting.

Sources: ``omi-wake`` (Hey Bob turns), ``omi-segment`` (plain monologue chunks), ``telegram`` /
``other`` (posted by other paths via ``POST /v1/ledger/event``). Each call to :func:`admit` returns a
decision ``{act, reason, ref, event_id}`` and appends it to
``$OMI_TELEMETRY_DIR/ledger-YYYY-MM-DD.jsonl`` (30-day retention, same dir as turn telemetry), so
every suppression is inspectable. Reasons:

  new                    nothing similar seen -> act
  duplicate-key          the exact same event (wake key) was already claimed, by this pod or another
                         one sharing the PVC (rolling-update overlap / restart) -> don't act
  duplicate              same command text already acted on from another device/source within
                         ``OMI_LEDGER_DUP_S`` (20 s): two pendants/phones heard one wake -> don't act
  dictation              a Telegram message repeats an Omi segment heard in the last
                         ``OMI_LEDGER_DICTATION_S`` (300 s) -> act (Telegram is canonical), segment is
                         marked ``shadowed`` so memory/publish can keep one copy
  continuation           a Telegram message within ``OMI_LEDGER_CONT_S`` (120 s) of a voice turn ->
                         act, ``ref`` = that turn's event id (thread it as a follow-up)
  already-done           the intended state is already true (see :func:`already_done`) -> don't act

Errors fail open (act=True): the ledger must never eat a command because the disk is unhappy.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

_lock = threading.Lock()
_recent: list[dict] = []   # recent admitted events (this pod)
_shadowed: set[str] = set()


def _f(name: str, default: str) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


def _dir() -> Path:
    return Path(os.environ.get("OMI_TELEMETRY_DIR", "/data/telemetry"))


def norm(text: str) -> str:
    t = re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())
    t = re.sub(r"\b(hey|hi|ok|okay)?\s*bob\b", " ", t)
    return " ".join(t.split())


def similar(a: str, b: str, thresh: float = 0.85) -> bool:
    a, b = norm(a), norm(b)
    return bool(a and b) and (a == b or difflib.SequenceMatcher(None, a, b).ratio() >= thresh)


def claim(key: str, now: float | None = None) -> bool:
    """Cross-pod/restart idempotency: atomically create <intake>/.voice-claims/<sha1(key)>."""
    now = now or time.time()
    d = Path(os.environ.get("OMI_INTAKE_DIR", "/data/intake")) / ".voice-claims"
    try:
        d.mkdir(parents=True, exist_ok=True)
        fd = os.open(d / hashlib.sha1(key.encode()).hexdigest(), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, f"{key}\t{now}\n".encode())
        os.close(fd)
    except FileExistsError:
        return False
    except OSError:
        return True
    try:
        for f in d.iterdir():
            if now - f.stat().st_mtime > 3600:
                f.unlink(missing_ok=True)
    except OSError:
        pass
    return True


def _shared(now: float, horizon: float) -> list[dict]:
    """Recent acted events from today's ledger file (other pods) + this pod's memory."""
    rows = []
    try:
        p = _dir() / f"ledger-{datetime.fromtimestamp(now, timezone.utc):%Y-%m-%d}.jsonl"
        if p.exists():
            with p.open("rb") as fh:
                off = max(0, p.stat().st_size - 65536)
                fh.seek(off)
                for line in fh.read().decode(errors="replace").splitlines()[1 if off else 0:]:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if now - r.get("ts", 0) <= horizon:
                        rows.append(r)
    except OSError:
        pass
    seen = {r.get("event_id") for r in rows}
    return rows + [r for r in _recent if r["event_id"] not in seen and now - r["ts"] <= horizon]


def admit(source: str, device: str | None, text: str, *, key: str | None = None, ts: float | None = None,
          intent: str | None = None, turn_id: str | None = None) -> dict:
    now = ts or time.time()
    ev = {"event_id": uuid.uuid4().hex[:16], "ts": now, "source": source, "device": device,
          "text": (text or "")[:300], "intent": intent, "key": key, "turn_id": turn_id}
    try:
        act, reason, ref = True, "new", None
        if key and not claim(key, now):
            act, reason = False, "duplicate-key"
        else:
            horizon = max(_f("OMI_LEDGER_DUP_S", "20"), _f("OMI_LEDGER_CONT_S", "120"),
                          _f("OMI_LEDGER_DICTATION_S", "300"))
            with _lock:
                prior = [r for r in _shared(now, horizon) if r.get("event_id") != ev["event_id"]]
            prior.sort(key=lambda r: r.get("ts", 0), reverse=True)
            if source.startswith("omi-wake"):
                for r in prior:
                    if (r.get("act") and r.get("source", "").startswith("omi-wake")
                            and now - r["ts"] <= _f("OMI_LEDGER_DUP_S", "20")
                            and (r.get("device") != device) and similar(r.get("text", ""), text)):
                        act, reason, ref = False, "duplicate", r["event_id"]
                        break
            elif source == "omi-segment":
                for r in prior:
                    if (r.get("source") == "omi-segment" and r.get("device") != device
                            and now - r["ts"] <= _f("OMI_LEDGER_DUP_S", "20") and similar(r.get("text", ""), text)):
                        act, reason, ref = False, "duplicate", r["event_id"]
                        break
            else:  # telegram / other typed input
                for r in prior:
                    if (r.get("source") == "omi-segment" and now - r["ts"] <= _f("OMI_LEDGER_DICTATION_S", "300")
                            and similar(r.get("text", ""), text, 0.8)):
                        reason, ref = "dictation", r["event_id"]
                        _shadowed.add(r.get("key") or r["event_id"])
                        break
                if reason == "new":
                    for r in prior:
                        if r.get("source", "").startswith("omi-wake") and now - r["ts"] <= _f("OMI_LEDGER_CONT_S", "120"):
                            reason, ref = "continuation", r["event_id"]
                            break
    except Exception as e:  # fail open
        act, reason, ref = True, f"error:{type(e).__name__}", None
    ev.update(act=act, reason=reason, ref=ref)
    _write(ev)
    return ev


def already_done(source_event: dict | None, reason: str) -> dict:
    """Record that an admitted command found its target state already true (no action taken)."""
    ev = {"event_id": uuid.uuid4().hex[:16], "ts": time.time(), "source": "check",
          "ref": (source_event or {}).get("event_id"), "act": False, "reason": "already-done", "detail": reason}
    _write(ev)
    return ev


def shadowed(key: str) -> bool:
    """True if this Omi segment was later typed into Telegram (keep one memory copy)."""
    return key in _shadowed


def _write(ev: dict) -> None:
    with _lock:
        _recent.append(ev)
        del _recent[:-500]
    try:
        _dir().mkdir(parents=True, exist_ok=True)
        day = datetime.fromtimestamp(ev["ts"], timezone.utc)
        with (_dir() / f"ledger-{day:%Y-%m-%d}.jsonl").open("a") as f:
            f.write(json.dumps(ev) + "\n")
    except OSError:
        pass


def recent(limit: int = 50) -> list[dict]:
    files = sorted(_dir().glob("ledger-*.jsonl")) if _dir().is_dir() else []
    rows: list[dict] = []
    for f in reversed(files):
        rows = [json.loads(x) for x in f.read_text().splitlines() if x.strip()] + rows
        if len(rows) >= limit:
            break
    return rows[-limit:]


def prune(now: float | None = None) -> list[str]:
    now = now or time.time()
    keep = _f("OMI_TELEMETRY_RETENTION_DAYS", "30") * 86400
    out = []
    for f in (_dir().glob("ledger-*.jsonl") if _dir().is_dir() else []):
        try:
            day = datetime.strptime(f.stem[7:], "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
        if keep > 0 and now - (day + 86400) > keep:
            f.unlink(missing_ok=True)
            out.append(f.name)
    return out


def reset() -> None:  # tests
    with _lock:
        _recent.clear()
        _shadowed.clear()
