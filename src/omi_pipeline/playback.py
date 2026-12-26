"""Bob-playback bookkeeping: ad-lib detection + self-echo tagging.

The phone reports each played utterance (POST /v1/speak/played, speak.py) with when the first audio
started (started_at_ms, epoch ms) and how long the audio is (audio_ms). We append one line per
utterance to <intake>/speak-playback.jsonl: {id, device, text, start, end}.

When a pendant chunk is transcribed (cli.transcribe_chunk) or loaded for a session (sessions), its
[start, end] is checked against the playback windows of the same device (+/- OMI_ECHO_MARGIN_S,
default 1.5 s):

* Ad-lib detector: the overlapping chunk text is compared to the sent text with a normalized word
  error rate (sent words not reproduced, after aligning to the best-matching span of the chunk).
  WER > OMI_SPEAK_MISMATCH_WER (0.15) -> omi_speak_mismatch_total++, a line in
  <intake>/speak-mismatch.jsonl and a log line. omi_speak_last_wer is always set.
* Self-echo: if the chunk text textually matches the sent text (span WER <= OMI_ECHO_MAX_WER, 0.5),
  the chunk gets speaker="bob-playback" and bob_playback={id, wer}. Such chunks are excluded from
  Hindsight retention, "Hey Bob" wake/question extraction and diarization (never labeled Damon).
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from . import guests

LOG_NAME = "speak-playback.jsonl"
MISMATCH_NAME = "speak-mismatch.jsonl"
SPEAKER = "bob-playback"
KEEP_S = 6 * 3600  # windows older than this are pruned on write


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def margin() -> float:
    return _f("OMI_ECHO_MARGIN_S", 1.5)


def log(m: str) -> None:
    print(f"[playback] {m}", file=sys.stderr, flush=True)


_CONTRACT = {"i'm": "i am", "you're": "you are", "we're": "we are", "they're": "they are", "it's": "it is",
             "that's": "that is", "there's": "there is", "i've": "i have", "i'll": "i will", "i'd": "i would",
             "don't": "do not", "doesn't": "does not", "didn't": "did not", "can't": "cannot", "won't": "will not",
             "isn't": "is not", "aren't": "are not", "wasn't": "was not", "let's": "let us", "can not": "cannot"}
_NUM = {w: str(i) for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve "
                                         "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
_NUM.update({"thirty": "30", "forty": "40", "fifty": "50"})


def words(s: str) -> list[str]:
    """Normalized words: lowercase, no punctuation, contractions expanded, number words -> digits
    (Whisper writes "3.15" for "three fifteen" and "I am" for "I'm"; neither is an ad-lib)."""
    s = (s or "").lower().replace("\u2019", "'")
    s = re.sub(r"(\d)[.:](\d)", r"\1 \2", s)
    out = []
    for w in re.sub(r"[^a-z0-9' ]+", " ", s).replace(" '", " ").split():
        out.extend(_CONTRACT.get(w, w).split())
    return [_NUM.get(w, w) for w in out]


def _edit(r: list[str], h: list[str]) -> int:
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        p, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            p, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, p + (r[i - 1] != h[j - 1]))
    return d[len(h)]


def wer(ref: str, hyp: str) -> float:
    r, h = words(ref), words(hyp)
    return _edit(r, h) / max(1, len(r))


def span_wer(sent: str, heard: str) -> float:
    """WER of `sent` against the best-matching contiguous span of `heard`.

    A 10 s pendant chunk may also hold Damon's own words before/after Bob's line, and a long line may
    straddle two chunks; we align against any span (semi-global edit distance) so extra surrounding
    speech is not counted, but words Bob inserted inside his own line are.
    """
    r, h = words(sent), words(heard)
    if not r:
        return 0.0
    if not h:
        return 1.0
    # semi-global: free leading/trailing hyp words
    prev = [0] * (len(h) + 1)
    for i in range(1, len(r) + 1):
        cur = [i] + [0] * len(h)
        for j in range(1, len(h) + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r[i - 1] != h[j - 1]))
        prev = cur
    return min(prev) / len(r)


def path(intake: Path | str) -> Path:
    return Path(os.environ.get("OMI_SPEAK_LOG") or Path(intake) / LOG_NAME)


def record(intake: Path | str, device: str, item: dict | None, report: dict, now: float | None = None) -> dict | None:
    """Store the playback window of one played utterance. Returns the stored window or None."""
    now = time.time() if now is None else now
    if not item or not item.get("text"):
        return None

    def num(k):
        try:
            v = float(report.get(k))
            return v if v >= 0 else None
        except (TypeError, ValueError):
            return None
    start_ms, audio_ms = num("started_at_ms"), num("audio_ms")
    played, ttfa = num("played_ms"), num("ttfa_ms")
    if start_ms is not None:
        start = start_ms / 1000
    else:  # older app: reconstruct from the report time
        start = now - (played or 0) / 1000 + (ttfa or 0) / 1000
    if audio_ms is None:
        audio_ms = num("bytes") / 2 / 24 if num("bytes") is not None else max(0.0, (played or 0) - (ttfa or 0))
    w = {"id": item.get("id"), "device": device, "text": item["text"],
         "start": round(start, 3), "end": round(start + audio_ms / 1000, 3)}
    p = path(intake)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        keep = [x for x in _read(p) if x.get("end", 0) > now - KEEP_S]
        keep.append(w)
        tmp = p.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(x) + "\n" for x in keep))
        tmp.replace(p)
    except OSError as e:
        log(f"record failed: {e}")
    return w


def _read(p: Path) -> list[dict]:
    try:
        lines = p.read_text().splitlines()
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def overlapping(intake: Path | str, device: str, start: float, end: float) -> list[dict]:
    m = margin()
    return [w for w in _read(path(intake))
            if w.get("device") == device and w["start"] - m <= end and w["end"] + m >= start]


def check(chunk: dict, intake: Path | str, mark_seen: bool = True) -> dict:
    """Ad-lib check + self-echo tag for one chunk dict (mutated + returned). Idempotent."""
    if chunk.get("bob_playback_checked"):
        return chunk
    text = (chunk.get("transcript") or "").strip()
    start = chunk.get("start")
    if not text or start is None:
        return chunk
    ws = overlapping(intake, chunk.get("device", ""), start, chunk.get("end", start))
    if not ws:
        return chunk
    from . import metrics
    best = min(((span_wer(w["text"], text), w) for w in ws), key=lambda t: t[0])
    e, w = best
    metrics.set_gauge("omi_speak_last_wer", round(e, 3), device=w["device"])
    metrics.inc("omi_speak_checked_total", device=w["device"])
    if e > _f("OMI_SPEAK_MISMATCH_WER", 0.15):
        metrics.inc("omi_speak_mismatch_total", device=w["device"])
        rec = {"at": time.time(), "id": w["id"], "device": w["device"], "chunk": chunk.get("name") or chunk.get("audio"),
               "wer": round(e, 3), "sent": w["text"], "heard": text}
        log(f"speak mismatch id={w['id']} wer={e:.2f} sent={guests.words(w['text'])} heard={guests.words(text)}")
        try:
            with open(path(intake).with_name(MISMATCH_NAME), "a") as f:
                f.write(json.dumps(rec) + "\n")
        except OSError:
            pass
    from .recent import has_wake
    if e <= _f("OMI_ECHO_MAX_WER", 0.5) and has_wake(text) and not has_wake(w["text"]):
        # Bob's reply plus Damon's next "Hey Bob" in one chunk ("Paused. Hey Bob."): span_wer matches
        # the reply part, but the wake phrase is Damon's. Tagging the whole chunk as echo hid the wake
        # and dropped the follow-up turn (2026-12-07 16:10 "resume my Spotify").
        chunk["bob_playback_partial"] = {"id": w["id"], "wer": round(e, 3)}
        metrics.inc("omi_speak_echo_with_wake_total", device=w["device"])
    elif e <= _f("OMI_ECHO_MAX_WER", 0.5):
        chunk["speaker"] = SPEAKER
        chunk["bob_playback"] = {"id": w["id"], "wer": round(e, 3)}
        metrics.inc("omi_speak_self_echo_total", device=w["device"])
    if mark_seen:
        chunk["bob_playback_checked"] = True
    return chunk


def is_echo(chunk: dict) -> bool:
    return bool(chunk.get("bob_playback")) or chunk.get("speaker") == SPEAKER
