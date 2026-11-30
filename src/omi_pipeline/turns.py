"""Per-turn voice latency telemetry ("Hey Bob ..." -> action -> spoken reply).

Stage timestamps (unix epoch seconds) collected across the process, one record per voice turn:

  wake_phone     phone wake-word detection (wake_ms on the chunk POST, phone clock)
  chunk_sent     phone sent the last chunk of the command (sent_ms, phone clock)
  chunk_recv     server stored that chunk (ingest)
  asr_start/asr_end  whisper on that chunk (watcher handler)
  endpoint       responder decided the command was finished and started handling it
  action_done    media/HA action returned, or answer/delegation decided (responder)
  ack_queued     first "digging"/confirm filler queued (optional)
  speak_queued   first real reply queued for TTS (speak.enqueue)
  playback_start/playback_end  phone-reported playback window of that reply (/v1/speak/played)

A finished turn is appended to <intake>/voice-turns.jsonl (with per-stage deltas) and fed into
the Prometheus histograms omi_voice_stage_seconds{stage} (delta from the previous present stage)
and omi_voice_turn_seconds{until} (from chunk_recv of the command, the first server-clock anchor).
Turns that never get a played reply are flushed after OMI_TURN_TIMEOUT_S (120 s).
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

STAGES = ("wake_phone", "chunk_sent", "chunk_recv", "asr_start", "asr_end", "endpoint", "action_done",
          "ack_queued", "speak_queued", "playback_start", "playback_end")
BUCKETS = (0.25, 0.5, 1, 1.5, 2, 3, 4, 5, 7.5, 10, 15, 20, 30, 60)
ACK_SOURCES = ("voice-ack", "voice-confirm")

_lock = threading.Lock()
_chunks: dict[str, dict] = {}       # chunk stem -> {device, stage: t}
_open: dict[str, dict] = {}         # device -> open turn
_hist: dict[tuple[str, str], list] = {}  # (metric, label) -> [bucket counts..., sum, count]
_intake: Path | None = None


def configure(intake: Path | str) -> None:
    global _intake
    _intake = Path(intake)


def _timeout() -> float:
    return float(os.environ.get("OMI_TURN_TIMEOUT_S", "120"))


def chunk(stem: str, device: str | None = None, **stages) -> None:
    """Record stage times for one audio chunk (stem = file name without extension)."""
    with _lock:
        c = _chunks.setdefault(stem, {})
        if device:
            c["device"] = device
        c.update({k: v for k, v in stages.items() if v})
        if len(_chunks) > 2000:  # keep memory bounded: drop the oldest half
            for k in list(_chunks)[:1000]:
                _chunks.pop(k, None)


def start(device: str, wake: dict, t0: float) -> dict:
    """Responder endpointed a command: open a turn from the chunks seen for this device."""
    flush()
    with _lock:
        if device in _open:
            _finish_locked(_open.pop(device), "superseded")
        wc = _chunks.get(str(wake.get("chunk") or ""), {})
        t_from = wc.get("chunk_recv", t0 - 60)
        mine = [c for c in _chunks.values() if c.get("device") == device and t_from <= c.get("chunk_recv", 0) <= t0]
        last = max(mine, key=lambda c: c.get("chunk_recv", 0), default=wc)
        t = {"device": device, "question": wake.get("question"), "chunk": wake.get("chunk"), "endpoint": t0}
        for k in ("chunk_sent", "chunk_recv", "asr_start", "asr_end"):
            if k in last:
                t[k] = last[k]
        wakes = [c["wake_phone"] for c in mine + [wc] if c.get("wake_phone")]
        if wakes:
            t["wake_phone"] = min(wakes)
        _open[device] = t
        return t


def mark(device: str, stage: str, t: float | None = None, **extra) -> None:
    with _lock:
        tr = _open.get(device)
        if tr is not None:
            tr.setdefault(stage, time.time() if t is None else t)
            tr.update({k: v for k, v in extra.items() if v is not None})


def on_speak(device: str, item: dict) -> None:
    """speak.enqueue hook: bind the first filler and the first real reply to the open turn."""
    with _lock:
        tr = _open.get(device)
        if tr is None:
            return
        src = item.get("source") or ""
        if src in ACK_SOURCES:
            tr.setdefault("ack_queued", item.get("queued_at") or time.time())
        elif "speak_queued" not in tr:
            tr["speak_queued"] = item.get("queued_at") or time.time()
            tr["speak_id"] = item.get("id")
            tr["speak_source"] = src


def on_played(item_id: str, start: float | None, end: float | None) -> None:
    with _lock:
        for dev, tr in list(_open.items()):
            if tr.get("speak_id") and tr["speak_id"] == item_id:
                if start:
                    tr["playback_start"] = start
                if end:
                    tr["playback_end"] = end
                _finish_locked(_open.pop(dev), "played")
                return


def end(device: str, reason: str) -> None:
    """Close a turn that will not get a spoken reply (e.g. suppressed)."""
    with _lock:
        if device in _open:
            _finish_locked(_open.pop(device), reason)


def flush(now: float | None = None) -> None:
    now = time.time() if now is None else now
    with _lock:
        for dev, tr in list(_open.items()):
            if now - tr.get("endpoint", now) > _timeout():
                _finish_locked(_open.pop(dev), "timeout")


def _observe(metric: str, label: str, v: float) -> None:
    h = _hist.setdefault((metric, label), [0] * (len(BUCKETS) + 2))
    for i, b in enumerate(BUCKETS):
        if v <= b:
            h[i] += 1
    h[-2] += v
    h[-1] += 1


def _finish_locked(tr: dict, reason: str) -> dict:
    tr["closed"] = reason
    present = [s for s in STAGES if isinstance(tr.get(s), (int, float))]
    d, prev = {}, None
    for s in present:
        if prev is not None and s not in ("ack_queued",):
            dv = round(tr[s] - tr[prev], 3)
            d[s] = dv
            if prev not in ("wake_phone", "chunk_sent"):  # phone-clock deltas: skew, keep out of histograms
                _observe("omi_voice_stage_seconds", s, max(dv, 0))
        if s != "ack_queued":
            prev = s
    tr["deltas"] = d
    anchor = tr.get("chunk_recv") or tr.get("endpoint")
    tot = {}
    for s in ("endpoint", "action_done", "ack_queued", "speak_queued", "playback_start", "playback_end"):
        if anchor and isinstance(tr.get(s), (int, float)):
            tot[s] = round(tr[s] - anchor, 3)
            _observe("omi_voice_turn_seconds", s, max(tot[s], 0))
    tr["from_chunk_recv"] = tot
    if _intake is not None:
        try:
            with (_intake / "voice-turns.jsonl").open("a") as f:
                f.write(json.dumps(tr, default=str) + "\n")
        except OSError:
            pass
    return tr


def render() -> list[str]:
    out: list[str] = []
    with _lock:
        hist = {k: list(v) for k, v in _hist.items()}
    for metric, help_, lab in (
            ("omi_voice_stage_seconds", "Voice turn: seconds spent reaching each stage from the previous one", "stage"),
            ("omi_voice_turn_seconds", "Voice turn: seconds from the command's last chunk arriving to each stage", "until")):
        out += [f"# HELP {metric} {help_}", f"# TYPE {metric} histogram"]
        for (m, label), h in sorted(hist.items()):
            if m != metric:
                continue
            for i, b in enumerate(BUCKETS):
                out.append(f'{m}_bucket{{{lab}="{label}",le="{b}"}} {h[i]}')
            out.append(f'{m}_bucket{{{lab}="{label}",le="+Inf"}} {h[-1]}')
            out.append(f'{m}_sum{{{lab}="{label}"}} {round(h[-2], 3)}')
            out.append(f'{m}_count{{{lab}="{label}"}} {h[-1]}')
    return out


def recent(limit: int = 50) -> list[dict]:
    if _intake is None:
        return []
    p = _intake / "voice-turns.jsonl"
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text().splitlines()[-limit:] if x.strip()]


def reset() -> None:  # tests
    with _lock:
        _chunks.clear()
        _open.clear()
        _hist.clear()
