"""Fast short-term transcript window for "Hey Bob, <question about what I just said>".

Source of truth is the durable per-chunk transcripts on the archive PVC (<archive>/*.chunk.json,
written by the watcher right after STT, ~10s chunks). No Hindsight round-trip, so the newest
words are available as soon as the chunk is transcribed.

GET /v1/transcripts/recent?minutes=15[&device=D][&since=EPOCH][&until=EPOCH]
  (Authorization: Bearer $OMI_INGEST_TOKEN) returns:
  {now, window:{start,end}, lag_s (now - end of newest transcribed chunk), chunks:[...],
   text, wake:{detected_at, chunk, question, context}|null}
`wake` is the newest "Hey Bob" in the window: `question` is the text after the wake phrase up to the
first pause (an empty chunk or a gap > OMI_WAKE_PAUSE_S, default 3s), `context` is the text before it.
Chunks flagged as song lyrics (chunk "music", lyrics.py) stay in `chunks` but are left out of
`text`, `context` and `question`.
So a responder gets "recent context + question" in one call.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
from pathlib import Path

_NAME = re.compile(r"^omi-(?P<dev>.+)-(?P<ts>\d{8}-\d{6})(?:-\d+)?\.chunk\.json$")
# Whisper renders the wake phrase many ways: "Hey Bob", "Hey, Bob.", "hey bob!", "Hay Bob"
WAKE_RE = re.compile(r"\b(?:hey|hay|hi)[\s,.!-]+bob\b[\s,.!?:-]*", re.I)
MAX_MINUTES = 24 * 60


def has_wake(text: str) -> bool:
    return bool(WAKE_RE.search(text or ""))


def load(archive: Path, since: float, until: float, device: str | None = None) -> list[dict]:
    lo = dt.datetime.fromtimestamp(since - 120).strftime("%Y%m%d-%H%M%S")
    out = []
    for f in Path(archive).iterdir():
        m = _NAME.match(f.name)
        if not m or m["ts"] < lo or (device and m["dev"] != device):
            continue
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if d.get("end", d.get("start", 0)) < since or d.get("start", 0) > until:
            continue
        out.append({"name": f.name[: -len(".chunk.json")], "device": d.get("device", m["dev"]),
                    "start": d["start"], "end": d.get("end", d["start"]),
                    "speaker": d.get("speaker", "unlabeled"),
                    "bob_playback": bool(d.get("bob_playback")),
                    "text": (d.get("transcript") or "").strip(), "transcribed_at": f.stat().st_mtime,
                    "music": d.get("music")})
    out.sort(key=lambda c: c["start"])
    for c in out:
        c["wake"] = not c["music"] and not c.get("bob_playback") and has_wake(c["text"])
    return out


def find_wake(chunks: list[dict], pause: float | None = None) -> dict | None:
    pause = float(os.environ.get("OMI_WAKE_PAUSE_S", "3")) if pause is None else pause
    idx = [i for i, c in enumerate(chunks) if c["wake"]]
    if not idx:
        return None
    i = idx[-1]
    c = chunks[i]
    m = list(WAKE_RE.finditer(c["text"]))[-1]
    before = [x["text"] for x in chunks[:i] if x["text"] and not x.get("music")] + [c["text"][: m.start()].strip()]
    q = [c["text"][m.end():].strip()]
    prev_end = c["end"]
    for x in chunks[i + 1:]:
        # before any question words, tolerate the gap after "Hey Bob." (people wait for a reply)
        gap = pause if any(q) else max(pause, float(os.environ.get("OMI_WAKE_FIRST_GAP_S", "12")))
        if not x["text"] or x.get("music") or x["start"] - prev_end > gap:
            break
        q.append(x["text"])
        prev_end = x["end"]
    # detection time: interpolate the phrase position inside the chunk
    frac = m.start() / max(1, len(c["text"]))
    return {"detected_at": round(c["start"] + frac * (c["end"] - c["start"]), 2), "chunk": c["name"],
            "question": " ".join(t for t in q if t).strip(),
            "question_complete": i + len(q) < len(chunks) or not q[-1],
            "context": " ".join(t for t in before if t).strip()}


def query(archive: Path, q: dict, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    minutes = min(float(q.get("minutes", 15)), MAX_MINUTES)
    until = float(q.get("until", now))
    since = float(q.get("since", until - minutes * 60))
    chunks = load(archive, since, until, q.get("device") or None)
    newest = max((c["end"] for c in chunks), default=None)
    return {"now": now, "window": {"start": since, "end": until},
            "lag_s": None if newest is None else round(now - newest, 1),
            "chunks": chunks, "text": " ".join(c["text"] for c in chunks if c["text"] and not c.get("music")),
            "wake": find_wake(chunks)}
