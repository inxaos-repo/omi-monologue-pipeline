"""Speaker labeling ("diarization") of closed sessions with Claude Sonnet, TEXT-ONLY.

Honest caveat: this is NOT acoustic diarization. The model only sees the timestamped transcript
lines (one per ~10 s chunk) and infers who is talking from content, turn-taking and addressing.
A chunk that contains two voices still gets one (dominant) label. Confidence is the model's own
estimate. Labels: "Damon" (the pendant wearer), "Speaker A/B/..." or a name the conversation
clearly establishes.

Flow (never blocks or drops memory):
  SessionCloser -> memory.Outbox.enqueue() writes the outbox item with diarize="pending" and the
  raw lines. The Diarizer daemon thread picks pending items, calls the Anthropic Messages API,
  persists <archive>/<sid>.speakers.json, writes the label into each <chunk>.chunk.json
  ("speaker", so /v1/transcripts/recent shows it for free), and rewrites the outbox item
  (content prefixed with speakers, speaker:* tags) with diarize="done". On any error (missing key,
  HTTP error, bad JSON, daily cap) it sets diarize="failed" and the item is retained unlabeled.
  The Sender waits at most OMI_DIARIZE_WAIT_S (default 600) for a pending item, then sends it
  unlabeled anyway.

Cost guard: lines are sent in chunks of <= OMI_DIARIZE_CHUNK_TOKENS (default 12000) estimated input
tokens; at most OMI_DIARIZE_MAX_INPUT_TOKENS (default 60000) per session (the rest stays
unlabeled); at most OMI_DIARIZE_DAILY_CALLS (default 200) API calls per local day (persisted
on the PVC). Token usage + estimated cost is logged per call.

Env: ANTHROPIC_API_KEY, OMI_DIARIZE_MODEL (default claude-sonnet-5-5), OMI_DIARIZE_FALLBACK_MODEL
(default claude-sonnet-5, used when the model name is rejected), OMI_DIARIZE_ENABLED (default 1),
OMI_DIARIZE_WEARER (default Damon), OMI_DIARIZE_PRICE_IN / _OUT (USD per Mtok, default 3 / 15).
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.anthropic.com/v1/messages"


def log(m: str) -> None:
    print(f"[omi-diarize] {m}", file=sys.stderr, flush=True)


def _env(name: str, default: str) -> str:
    return os.environ.get(name) or default


def _num(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


def enabled() -> bool:
    return _env("OMI_DIARIZE_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")


def wearer() -> str:
    return _env("OMI_DIARIZE_WEARER", "Damon")


def est_tokens(s: str) -> int:
    return len(s) // 4 + 1


SYSTEM = (
    "You label speakers in a transcript recorded by a wearable pendant microphone worn by {w}. "
    "You only have text (no audio), so infer from content, turn-taking, who addresses whom, and "
    "the fact that {w} is closest to the mic and usually the most captured voice. Each numbered "
    "line is ~10 seconds of speech; give each line ONE label for its dominant speaker. Use \"{w}\" "
    "for the wearer, a real first name only if the conversation clearly establishes it (e.g. "
    "someone is addressed by name and answers), otherwise \"Speaker A\", \"Speaker B\", ... Keep "
    "labels consistent with the roster you are given. Lines prefixed [lyrics-match: ...] matched "
    "the lyrics of a song playing then: label them \"music\" if it is likely the recording, or "
    "{w} if he seems to be singing along. Confidence is 0..1 and should be low when "
    "you are guessing. Reply with ONLY a JSON object: "
    "{{\"lines\":[{{\"i\":<line number>,\"speaker\":\"...\",\"confidence\":0.0}}],"
    "\"notes\":\"<one short sentence>\"}}"
)


def _call(model: str, system: str, user: str, key: str, timeout: float) -> dict:
    body = {"model": model, "max_tokens": 4096, "system": system,
            "messages": [{"role": "user", "content": user}]}
    req = urllib.request.Request(API, data=json.dumps(body).encode(), method="POST", headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def anthropic(system: str, user: str, timeout: float = 120) -> dict:
    """Messages API call with model fallback when the configured name is rejected."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise RuntimeError("ANTHROPIC_API_KEY not set")
    model = _env("OMI_DIARIZE_MODEL", "claude-sonnet-5-5")
    try:
        return _call(model, system, user, key, timeout)
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode(errors="replace")
        fb = _env("OMI_DIARIZE_FALLBACK_MODEL", "claude-sonnet-5")
        if e.code in (400, 404) and "model" in detail and fb != model:
            log(f"model {model} rejected ({e.code}); falling back to {fb}")
            return _call(fb, system, user, key, timeout)
        raise RuntimeError(f"HTTP {e.code}: {detail}") from None


def _parse(text: str) -> dict:
    """First JSON object containing "lines" in the reply (tolerates fences and trailing prose)."""
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            obj, _ = dec.raw_decode(text, m.start())
        except ValueError:
            continue
        if isinstance(obj, dict) and "lines" in obj:
            return obj
    raise ValueError("no JSON object with 'lines' in model reply")


class Budget:
    """Daily API call cap persisted on the PVC (<archive>/diarize-usage.json)."""

    def __init__(self, archive: Path):
        self.p = Path(archive) / "diarize-usage.json"
        self.cap = int(_num("OMI_DIARIZE_DAILY_CALLS", 200))

    def _today(self) -> str:
        from .sessions import local
        return local(time.time()).strftime("%Y-%m-%d")

    def _load(self) -> dict:
        try:
            d = json.loads(self.p.read_text())
        except (OSError, ValueError):
            d = {}
        return d if d.get("day") == self._today() else {"day": self._today(), "calls": 0,
                                                        "in": 0, "out": 0, "usd": 0.0}

    def take(self) -> bool:
        d = self._load()
        if d["calls"] >= self.cap:
            return False
        d["calls"] += 1
        self._save(d)
        return True

    def add(self, tin: int, tout: int, usd: float) -> None:
        d = self._load()
        d["in"] += tin
        d["out"] += tout
        d["usd"] = round(d["usd"] + usd, 6)
        self._save(d)

    def _save(self, d: dict) -> None:
        tmp = self.p.with_suffix(".tmp")
        tmp.write_text(json.dumps(d))
        tmp.replace(self.p)


def label(lines: list[dict], budget: Budget | None = None, call=anthropic, sid: str = "") -> dict:
    """lines: [{t: 'HH:MM', text}] -> {labels: [{speaker, confidence}|None per line], usage, ...}.
    Raises on API/parse failure."""
    from . import metrics
    w = wearer()
    sysmsg = SYSTEM.format(w=w)
    chunk_cap = int(_num("OMI_DIARIZE_CHUNK_TOKENS", 12000))
    total_cap = int(_num("OMI_DIARIZE_MAX_INPUT_TOKENS", 60000))
    p_in, p_out = _num("OMI_DIARIZE_PRICE_IN", 3.0), _num("OMI_DIARIZE_PRICE_OUT", 15.0)
    rendered = [f"{i}. [{ln['t']}] " + (f"[lyrics-match: {ln['music'].get('title', '?')}] " if ln.get("music") else "")
                + ln["text"] for i, ln in enumerate(lines)]
    batches, cur, cur_t, used = [], [], 0, 0
    for i, r in enumerate(rendered):
        t = est_tokens(r)
        if used + t > total_cap:
            log(f"{sid}: input cap {total_cap} tokens reached; lines {i}..{len(lines) - 1} stay unlabeled")
            break
        if cur and cur_t + t > chunk_cap:
            batches.append(cur)
            cur, cur_t = [], 0
        cur.append(i)
        cur_t += t
        used += t
    if cur:
        batches.append(cur)
    out: list[dict | None] = [None] * len(lines)
    roster: set[str] = {w}
    usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "usd": 0.0, "model": None}
    notes = []
    for b in batches:
        if budget is not None and not budget.take():
            raise RuntimeError(f"daily call cap reached ({budget.cap}/day)")
        user = (f"Known speakers so far: {', '.join(sorted(roster))}.\n\nTranscript lines:\n"
                + "\n".join(rendered[i] for i in b))
        t0 = time.time()
        resp = call(sysmsg, user)
        u = resp.get("usage") or {}
        tin, tout = int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0))
        usd = tin * p_in / 1e6 + tout * p_out / 1e6
        usage["calls"] += 1
        usage["input_tokens"] += tin
        usage["output_tokens"] += tout
        usage["usd"] = round(usage["usd"] + usd, 6)
        usage["model"] = resp.get("model")
        metrics.inc("omi_diarize_calls_total")
        metrics.inc("omi_diarize_input_tokens_total", tin)
        metrics.inc("omi_diarize_output_tokens_total", tout)
        if budget is not None:
            budget.add(tin, tout, usd)
        log(f"{sid}: call {usage['calls']}/{len(batches)} model={resp.get('model')} lines={len(b)} "
            f"in={tin} out={tout} usd={usd:.5f} {time.time() - t0:.1f}s")
        text = "".join(c.get("text", "") for c in resp.get("content", []) if c.get("type") == "text")
        d = _parse(text)
        if d.get("notes"):
            notes.append(str(d["notes"])[:300])
        valid = set(b)
        for e in d.get("lines", []):
            try:
                i = int(e["i"])
            except (KeyError, TypeError, ValueError):
                continue
            spk = str(e.get("speaker") or "").strip()[:40]
            if i in valid and spk:
                try:
                    conf = max(0.0, min(1.0, float(e.get("confidence", 0))))
                except (TypeError, ValueError):
                    conf = 0.0
                out[i] = {"speaker": spk, "confidence": round(conf, 2)}
                roster.add(spk)
    return {"labels": out, "usage": usage, "notes": " ".join(notes),
            "method": "text-only LLM inference (no audio)"}


def tag_for(speaker: str) -> str:
    if speaker.lower() == wearer().lower():
        return "speaker:" + wearer().lower()
    if re.fullmatch(r"speaker [a-z]", speaker, re.I):
        return "speaker:other"
    return "speaker:" + re.sub(r"[^a-z0-9]+", "-", speaker.lower()).strip("-")


def apply(rec: dict, res: dict) -> dict:
    """Rewrite an outbox record's content/tags/metadata with the labels."""
    item, lines = rec["item"], rec.get("lines") or []
    labs = res["labels"]
    from .memory import LYRICS_PREAMBLE, render_line
    content, speakers = [], set()
    for ln, lab in zip(lines, labs):
        spk = lab["speaker"] if lab else "unlabeled"
        if not ln.get("music"):
            speakers.add(spk)
        content.append(render_line(ln, spk))
    # keep lyrics.py '[music: ...]' notes (never sent to Sonnet), in time order
    notes = [x for x in item["content"].splitlines() if "] [music: " in x]
    content = sorted(content + notes, key=lambda x: x[1:17])
    if any(ln.get("music") for ln in lines):
        content.insert(0, LYRICS_PREAMBLE)
    item["content"] = "\n".join(content)
    tags = [t for t in item["tags"] if not t.startswith("speaker:")]
    stags = {tag_for(s) for s in speakers if s != "unlabeled"}
    if any(s != wearer() and s != "unlabeled" for s in speakers):
        stags.add("speaker:other")
    if "unlabeled" in speakers:
        stags.add("speaker:unlabeled")
    item["tags"] = tags + sorted(stags)
    item["metadata"].update(speakers=",".join(sorted(speakers)), diarization="sonnet-text-only")
    item["context"] = (item["context"] + "; speaker labels inferred from text only by an LLM "
                       "(no audio diarization), may be wrong")
    return rec


class Diarizer:
    """Daemon thread: label pending outbox items. Never raises; failure -> retained unlabeled."""

    def __init__(self, archive: Path, call=anthropic, interval: float = 5):
        from .memory import OUTBOX
        self.archive = Path(archive)
        self.dir = self.archive / OUTBOX
        self.call, self.interval = call, interval
        self.budget = Budget(self.archive)

    def once(self) -> int:
        n = 0
        for p in sorted(self.dir.glob("*.json")):
            try:
                rec = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            if rec.get("diarize") != "pending":
                continue
            self.process(p, rec)
            n += 1
        return n

    def process(self, p: Path, rec: dict) -> None:
        from . import metrics
        from .memory import _write
        sid = rec["id"]
        try:
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise RuntimeError("ANTHROPIC_API_KEY not set")
            res = label(rec.get("lines") or [], self.budget, self.call, sid)
            labels = res["labels"]
            out = {"session": sid, **res, "lines": [
                {**ln, **(lab or {"speaker": "unlabeled", "confidence": None})}
                for ln, lab in zip(rec.get("lines") or [], labels)]}
            del out["labels"]
            (self.archive / f"{sid}.speakers.json").write_text(json.dumps(out, indent=2))
            for ln, lab in zip(rec.get("lines") or [], labels):
                if lab and ln.get("chunk"):
                    cf = self.archive / f"{Path(ln['chunk']).stem}.chunk.json"
                    try:
                        c = json.loads(cf.read_text())
                        if c.get("bob_playback"):  # Bob's own playback: never relabel as a person
                            continue
                        c.update(speaker=lab["speaker"], speaker_confidence=lab["confidence"])
                        tmp = cf.with_suffix(".tmp")
                        tmp.write_text(json.dumps(c, indent=2))
                        tmp.replace(cf)
                    except (OSError, ValueError):
                        pass
            apply(rec, res)
            rec["diarize"] = "done"
            rec["diarize_usage"] = res["usage"]
            metrics.inc("omi_diarize_sessions_total")
            log(f"{sid}: labeled {sum(1 for x in labels if x)}/{len(labels)} lines, "
                f"usage {res['usage']}")
        except Exception as e:
            rec["diarize"] = "failed"
            rec["diarize_error"] = f"{type(e).__name__}: {str(e)[:300]}"
            metrics.inc("omi_diarize_failures_total")
            log(f"!!! DIARIZATION FAILED for {sid}: {rec['diarize_error']}; retaining UNLABELED")
        if p.exists():  # sender may have given up waiting and sent it already
            _write(p, rec)

    def start(self) -> "Diarizer":
        def loop():
            while True:
                try:
                    self.once()
                except Exception as e:
                    log(f"!!! diarizer pass crashed: {e}")
                time.sleep(self.interval)
        threading.Thread(target=loop, name="diarizer", daemon=True).start()
        return self
