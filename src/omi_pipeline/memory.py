"""Transcript -> Hindsight memory (bank `bob`), via a durable, bounded outbox on the PVC.

Flow: when the SessionCloser closes a session (before the wiki/LLM publish, so a held or failing
publish never blocks memory), `enqueue()` writes <archive>/memory-outbox/<sid>.json. Idempotent:
an existing outbox/sent/dead file for the same session id is never re-queued. `Sender` (a watcher
tick) POSTs pending items to Hindsight `POST /v1/default/banks/<bank>/memories` with
document_id = session id (Hindsight replaces by document_id, so a resend cannot duplicate) and
moves them to memory-sent/. Failures back off exponentially (max OMI_MEMORY_MAX_BACKOFF s) and
retry forever; they are logged loudly and counted in metrics. The outbox is bounded
(OMI_MEMORY_OUTBOX_MAX, default 5000): when full, the OLDEST pending item moves to memory-dead/
(still on disk, plus the chunk.json transcripts stay in the archive), so nothing is deleted.

Disabled unless HINDSIGHT_API_KEY is set (OMI_MEMORY_ENABLED=0 forces off).
Speaker labels: see diarize.py (Sonnet, text-only; failure -> unlabeled).
Tags: source:omi, channel:omi-pendant, device:<id>, speaker:<label>, wake:hey-bob (if detected).
"""
from __future__ import annotations

import datetime as dt
import json
import threading
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

OUTBOX, SENT, DEAD = "memory-outbox", "memory-sent", "memory-dead"


def log(m: str) -> None:
    print(f"[omi-memory] {m}", file=sys.stderr, flush=True)


def enabled() -> bool:
    if os.environ.get("OMI_MEMORY_ENABLED", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    return bool(os.environ.get("HINDSIGHT_API_KEY"))


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _diarize_on() -> bool:
    from . import diarize
    return diarize.enabled()


def build_item(sess: list[dict], sid: str) -> dict:
    """One Hindsight memory item per session; per-chunk lines keep timestamps + speaker labels."""
    from .sessions import local
    from .recent import has_wake
    from .playback import is_echo
    from . import lyrics
    lines, raw, speakers, wake, tracks = [], [], set(), False, []
    tag_mode = lyrics.mode() == "tag"
    for c in sess:
        text = (c.get("transcript") or "").strip()
        if not text:
            continue
        if is_echo(c):  # Bob's own voice from the phone speaker: not a memory of Damon's
            continue
        m = c.get("music")
        if m and not tag_mode:  # overheard song lyrics (lyrics.py): note only, not his words
            from .lyrics import note
            if not (lines and lines[-1].endswith(note(c["music"]))):  # one note per song run
                lines.append(f"[{local(c['start']).strftime('%Y-%m-%d %H:%M')}] {note(c['music'])}")
            continue
        spk = c.get("speaker") or "unlabeled"
        speakers.add(spk)
        ts = local(c['start']).strftime('%Y-%m-%d %H:%M')
        r = {"ts": ts, "t": local(c['start']).strftime('%H:%M:%S'), "chunk": c.get("name"), "text": text}
        if m:  # tag mode: keep the words, marked (may be the recording or him singing along)
            r["music"] = m
            if lyrics.track_tag(m) not in tracks:
                tracks.append(lyrics.track_tag(m))
        else:
            wake = wake or bool(c.get("wake")) or has_wake(text)
        lines.append(render_line(r, spk))
        raw.append(r)
    device = sess[0].get("device", "unknown")
    start, end = sess[0]["start"], sess[-1].get("end", sess[-1]["start"])
    tags = ["source:omi", "channel:omi-pendant", f"device:{device}"]
    tags += [f"speaker:{s}" for s in sorted(speakers)]
    if wake:
        tags.append("wake:hey-bob")
    if tracks:
        tags += ["lyrics-match"] + tracks
        lines.insert(0, LYRICS_PREAMBLE)
    return {
        "id": sid,
        "item": {
            "content": "\n".join(lines),
            "timestamp": _iso(start),
            "context": "Omi pendant transcript (ambient speech recorded by the boss's wearable)",
            "document_id": f"omi:{sid}",
            "tags": tags,
            "metadata": {"source": "omi", "channel": "omi-pendant", "session_id": sid,
                         "device": device, "start": _iso(start), "end": _iso(end),
                         "speakers": ",".join(sorted(speakers)),
                         "chunks": str(len(sess)), "wake_word": "1" if wake else "0"},
        },
        "lines": raw,
        "diarize": "pending" if _diarize_on() else "off",
        "attempts": 0,
        "next_try": 0.0,
        "queued_at": time.time(),
    }


LYRICS_PREAMBLE = ("Note: lines marked [lyrics-match: ...] matched the lyrics of a song playing "
                   "at that time; they may be the recording or Damon singing along, not his own words.")


def render_line(r: dict, spk: str) -> str:
    if r.get("music"):
        from .lyrics import marker
        return f"[{r['ts']}] ({spk}) {marker(r['music'])} {r['text']}"
    return f"[{r['ts']}] ({spk}) {r['text']}"


class Outbox:
    def __init__(self, archive: Path, max_items: int | None = None):
        self.root = Path(archive)
        self.max = max_items or int(os.environ.get("OMI_MEMORY_OUTBOX_MAX", "5000"))
        for d in (OUTBOX, SENT, DEAD):
            (self.root / d).mkdir(parents=True, exist_ok=True)

    def _p(self, d: str, sid: str) -> Path:
        return self.root / d / f"{sid}.json"

    def pending(self) -> list[Path]:
        return sorted((self.root / OUTBOX).glob("*.json"), key=lambda p: p.stat().st_mtime)

    def enqueue(self, sess: list[dict], sid: str) -> bool:
        from . import metrics
        if any(self._p(d, sid).exists() for d in (OUTBOX, SENT, DEAD)):
            return False
        rec = build_item(sess, sid)
        if not rec["item"]["content"]:
            return False
        pend = self.pending()
        while len(pend) >= self.max:
            old = pend.pop(0)
            old.replace(self.root / DEAD / old.name)
            metrics.inc("omi_memory_dropped_total")
            log(f"!!! OUTBOX FULL ({self.max}); moved oldest {old.stem} to {DEAD}/ (not sent to Hindsight)")
        _write(self._p(OUTBOX, sid), rec)
        metrics.inc("omi_memory_enqueued_total")
        return True


def _write(p: Path, rec: dict) -> None:
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")  # bg tick + watcher may both write
    tmp.write_text(json.dumps(rec, indent=2))
    tmp.replace(p)


def retain(items: list[dict], timeout: float = 30) -> dict:
    base = os.environ.get("HINDSIGHT_URL", "http://hindsight-api.hindsight.svc:8888").rstrip("/")
    bank = os.environ.get("OMI_MEMORY_BANK", "bob")
    req = urllib.request.Request(
        f"{base}/v1/default/banks/{bank}/memories",
        data=json.dumps({"items": items, "async": True}).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {os.environ['HINDSIGHT_API_KEY']}"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


class Sender:
    """Watcher tick: send due outbox items. Never raises."""

    def __init__(self, archive: Path, send=retain, now=time.time, batch: int = 10):
        self.box = Outbox(archive)
        self.send, self.now, self.batch = send, now, batch
        self.max_backoff = float(os.environ.get("OMI_MEMORY_MAX_BACKOFF", "1800"))
        self.diarize_wait = float(os.environ.get("OMI_DIARIZE_WAIT_S", "600"))

    def __call__(self) -> bool:
        from . import metrics
        try:
            pend = self.box.pending()
            metrics.set_gauge("omi_memory_outbox_pending", len(pend))
            sent = 0
            for p in pend[: self.batch]:
                rec = json.loads(p.read_text())
                if rec.get("next_try", 0) > self.now():
                    continue
                if rec.get("diarize") == "pending":
                    if self.now() - rec.get("queued_at", 0) < self.diarize_wait:
                        continue  # give the Diarizer thread time to label it
                    metrics.inc("omi_diarize_failures_total")
                    log(f"!!! {rec['id']}: diarization not done after {self.diarize_wait:.0f}s; "
                        "retaining UNLABELED")
                try:
                    self.send([rec["item"]])
                except Exception as e:
                    rec["attempts"] = rec.get("attempts", 0) + 1
                    wait = min(self.max_backoff, 30 * 2 ** min(rec["attempts"], 10))
                    rec["next_try"] = self.now() + wait
                    rec["last_error"] = f"{type(e).__name__}: {str(e)[:300]}"
                    _write(p, rec)
                    metrics.inc("omi_memory_failures_total")
                    log(f"!!! HINDSIGHT RETAIN FAILED for {rec['id']} (attempt {rec['attempts']}): "
                        f"{rec['last_error']}; retry in {wait:.0f}s, {len(pend)} pending")
                    break  # Hindsight likely down; don't hammer it this tick
                rec["sent_at"] = self.now()
                _write(p, rec)
                p.replace(self.box.root / SENT / p.name)
                metrics.inc("omi_memory_sent_total")
                log(f"{rec['id']}: retained in Hindsight ({len(rec['item']['content'])} chars)")
                sent += 1
            return sent > 0
        except Exception as e:
            log(f"!!! sender pass crashed: {e}")
            return False
