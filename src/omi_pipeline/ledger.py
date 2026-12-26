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
                         ``OMI_LEDGER_DUP_S`` (20 s): two pendants/phones heard one wake -> don't act.
                         Not when he said it after the first one was already complete (``heard``): then he
                         asks again, somewhere else (2026-12-25 10:39). A room speaker doesn't say when it
                         heard him: ``OMI_LEDGER_DUP_ROOM_S`` (6 s)
  duplicate-moment       two devices woke at the same moment (``OMI_LEDGER_MOMENT_S``, 2 s) and heard partly the same words: one
                         of them misheard. 2026-12-25 13:16, "What's the weather in the world?" / "what's the weather tomorrow?"
                         -> the later one doesn't act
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
# Tier C #6: keep NFS off the voice hot path. Claims are checked in memory first (the file create is the
# only synchronous NFS op, kept for cross-pod overlap); stale-claim cleanup runs in the background;
# ledger appends are queued to a writer thread; the shared ledger file is only read for
# OMI_LEDGER_SHARED_S (180 s) after start, when another pod may still be finishing a turn.
_claimed: dict[str, float] = {}
_started = time.time()
_wq: list[dict] = []
_wcond = threading.Condition()
_io_lock = threading.Lock()
_writer: threading.Thread | None = None
_last_sweep = 0.0


def _f(name: str, default: str) -> float:
    from . import env
    return env.num(name, default)


def _dir() -> Path:
    return Path(os.environ.get("OMI_TELEMETRY_DIR", "/data/telemetry"))


_ONES = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_NUMBER = re.compile(rf"\b(?:({'|'.join(_TENS)})(?: ({'|'.join(list(_ONES)[1:10])}))?|({'|'.join(sorted(_ONES, key=len, reverse=True))}))\b")


def norm(text: str) -> str:
    t = re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())
    t = re.sub(r"\b(hey|hi|ok|okay)?\s*bob\b", " ", t)
    t = _NUMBER.sub(lambda m: str(_ONES[m[3]] if m[3] else _TENS[m[1]] + _ONES.get(m[2], 0)), " ".join(t.split()))  # two devices, two spellings
    return " ".join(t.split())


_last_request = ""


def last_request() -> str:
    """The latest question or command by voice, on any device: its event id."""
    return _last_request


def similar(a: str, b: str, thresh: float = 0.85) -> bool:
    a, b = norm(a), norm(b)
    return bool(a and b) and (a == b or difflib.SequenceMatcher(None, a, b).ratio() >= thresh)


def _sweep_claims(d: Path, now: float) -> None:
    try:
        for f in d.iterdir():
            if now - f.stat().st_mtime > 3600:
                f.unlink(missing_ok=True)
    except OSError:
        pass


def claim(key: str, now: float | None = None) -> bool:
    """Cross-pod/restart idempotency: atomically create <intake>/.voice-claims/<sha1(key)>."""
    global _last_sweep
    now = now or time.time()
    with _lock:
        if key in _claimed:
            return False
        _claimed[key] = now
        if len(_claimed) > 2000:
            for k in list(_claimed)[:500]:
                _claimed.pop(k, None)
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
    if time.time() - _last_sweep > 600:
        _last_sweep = time.time()
        threading.Thread(target=_sweep_claims, args=(d, now), daemon=True, name="claim-sweep").start()
    return True


def _shared(now: float, horizon: float) -> list[dict]:
    """Recent acted events from today's ledger file (other pods) + this pod's memory."""
    rows = []
    if time.time() - _started > _f("OMI_LEDGER_SHARED_S", "180"):
        return [r for r in _recent if now - r["ts"] <= horizon]
    flush()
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


_admitting = threading.Lock()  # two speakers can hear one sentence in the same moment: look and write in one go


def _same(a: str, b: str) -> bool:
    return re.sub(r"\W+", " ", a.lower()).strip() == re.sub(r"\W+", " ", b.lower()).strip()


# words that say nothing about what is asked for
_FILLER = set("a an the some any this that my me i you your it its is are was be to in on at of for from and or then please can could would will do does did what whats how when "
              "where who which s re ll turn set put make play move show tell give get go up down off now".split())


_QUESTION = re.compile(r"\?\s*$|^\W*(?:hey bob\W*)?(?:what|who|when|where|why|how|which|is|are|was|do|does|did|can|could|will|would|should)\b", re.I)


def _content(text: str) -> set[str]:
    return set(norm(text).split()) - _FILLER


_OPPOSITE = [({"on"}, {"off"}), ({"up", "louder", "increase", "raise"}, {"down", "quieter", "softer", "decrease", "lower"}), ({"open"}, {"close", "shut"}), ({"lock"}, {"unlock"}),
             ({"start", "play", "resume", "continue", "unpause"}, {"stop", "pause"}), ({"next", "skip"}, {"previous", "back"}), ({"warmer", "hotter"}, {"cooler", "colder"}),
             ({"arm"}, {"disarm"}), ({"mute"}, {"unmute"}), ({"add"}, {"remove", "delete"}), ({"enable"}, {"disable"}), ({"brighter"}, {"dimmer", "darker"})]
_NOISE = {"", "you", "thank you", "thanks for watching", "thank you for watching", "bye", "bye bye", "so", "uh", "um", "hmm", "mm", "oh", "ah", "the", "i", "a", "and"}


# The end of a video, made up from near silence: 50 times in four weeks of background recordings, nearly always word for word. Only as the whole sentence.
_INVENTED = re.compile(r"(?:and |so )?(?:we ?ll|i ?ll|we will|i will) see you (?:in the )?next (?:time|video|one)")


def noise(text: str) -> bool:
    """What the transcriber makes of music or silence. "Stop", "yes" and the like are words he says."""
    n = norm(text)
    return n in _NOISE or bool(_INVENTED.fullmatch(n))


def difference(a: str, b: str) -> str | None:
    """How two versions of one sentence contradict each other: opposite | number | words. None = the same, or one only heard less of it."""
    x, y = norm(a).split(), norm(b).split()
    sx, sy = set(x), set(y)
    for left, right in _OPPOSITE:
        if sx & left and sy & right and not sx & right and not sy & left or sx & right and sy & left and not sx & left and not sy & right:
            return "opposite"
    nx, ny = {w for w in sx if w.isdigit()}, {w for w in sy if w.isdigit()}
    if nx - ny and ny - nx:
        return "number"

    def alone(p: set, q: set) -> set:
        return {w for w in p - q if not w.isdigit() and not any(difflib.SequenceMatcher(None, w, v).ratio() >= 0.85 for v in q)}
    return "words" if alone(_content(a), _content(b)) and alone(_content(b), _content(a)) else None


def fuller(new: str, old: str) -> bool:
    """The same sentence, and this one has more of it."""
    return _content(new) > _content(old)


def worn_wins() -> bool:
    """Two devices understood something different: the one he wears is right (Damon, 2026-12-25). OMI_WORN_WINS=0: whoever was first."""
    return os.environ.get("OMI_WORN_WINS", "1") not in ("0", "false", "no")


def one_mouth(woke: float, other: float) -> bool:
    """Two devices that woke at the same moment heard one "Hey Bob", whatever they made of the rest. With guests there may be two people."""
    from . import guests
    return abs(woke - other) <= _f("OMI_LEDGER_ONE_WAKE_S", "1.2") and _f("OMI_LEDGER_MOMENT_S", "2") >= 0 and not guests.on()


def misheard(new: str, old: str) -> bool:
    """One sentence, understood differently by two devices? Only asked when both woke at the same moment."""
    if re.search(r"\b(?:and|then)\b", new.lower()) and not re.search(r"\b(?:and|then)\b", old.lower()):
        return False  # this one heard a second request that the other device cut off
    a, b = _content(new), _content(old)
    if not a or not b or 2 * len(a & b) < min(len(a), len(b)):
        return False
    short, long = sorted((norm(new), norm(old)), key=lambda t: len(t.split()))
    return similarity(short, long) >= 0.6


def _second(new: str, old: str) -> bool:
    """This one heard a second request that the other device cut off."""
    return bool(re.search(r"\b(?:and|then)\b", new.lower()) and not re.search(r"\b(?:and|then)\b", old.lower()) and _content(old) and len(_content(new) - _content(old)) >= 1)


def acts(ev: dict) -> None:
    """This one is carried out after all; a third device compares itself with it."""
    global _last_request
    with _lock:
        for r in [ev, *(x for x in _recent if x.get("event_id") == ev["event_id"])]:
            r.update(act=True, reason="instead")
        _last_request = ev["event_id"]


def _instead(device: str | None, ev: dict) -> bool:
    """The one he wears was first, but with a scrap that nothing was done for, or with a text that asks for nothing; this room speaker has the request."""
    from . import room, versions
    first = ev["first"]
    return room.is_personal(first["device"]) and room.is_private(device) and (versions.did_nothing(first["text"]) and versions.request(ev["text"])
                                                                              or not versions.request(first["text"]) and versions.quick(ev["text"]) is not None)


def admit(*a, **kw) -> dict:
    with _admitting:
        return _admit(*a, **kw)


def _admit(source: str, device: str | None, text: str, *, key: str | None = None, ts: float | None = None,
          intent: str | None = None, turn_id: str | None = None, heard: float | None = None,
          woke: float | None = None, began: float | None = None) -> dict:
    """When he said the wake word: heard = by the device's own clock, woke = a room speaker, by Home Assistant.
    began = start of the recording that holds the wake, for a phone that found it in the text only."""
    now = ts or time.time()
    if heard:  # the phone's clock can be a second off: 0.73 s on 2026-12-26, and one call was nearly taken for two
        from . import clock
        heard = clock.ours(device, heard) or heard
    ev = {"event_id": uuid.uuid4().hex[:16], "ts": now, "source": source, "device": device,
          "text": (text or "")[:300], "intent": intent, "key": key, "turn_id": turn_id}
    woke = woke or heard
    if woke:
        ev["woke"] = woke
    said_at = woke or began  # said after the other request was complete: he really asks again
    room = source == "omi-wake-pe"
    window = _f("OMI_LEDGER_DUP_ROOM_S", "6") if room and not woke else _f("OMI_LEDGER_DUP_S", "20")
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
                    if (source == "omi-wake-pe" and r.get("act") and r.get("source") == source and r.get("device") == device
                            and 0 <= now - r["ts"] <= _f("OMI_LEDGER_REPEAT_S", "2") and _same(r.get("text", ""), text)):
                        act, reason, ref = False, "duplicate", r["event_id"]  # two microphones under one name: "skip" runs once
                        break
                    if (r.get("act") and r.get("source", "").startswith("omi-wake")
                            and now - r["ts"] <= window
                            and not (said_at and said_at > r["ts"] + 1)  # 1 s: the phone has its own clock
                            and (r.get("device") != device) and similar(r.get("text", ""), text)):
                        act, reason, ref = False, "duplicate", r["event_id"]
                        break
                    twin = not r.get("act") and str(r.get("reason")).startswith("duplicate") and r.get("ref")  # dropped itself: its words count too
                    if (woke and r.get("woke") and (r.get("act") or twin) and r.get("source", "").startswith("omi-wake") and r.get("device") != device
                            and abs(woke - r["woke"]) <= _f("OMI_LEDGER_MOMENT_S", "2") and not str(key).endswith(":and")
                            and (misheard(text, r.get("text", "")) or twin and similar(r.get("text", ""), text) or one_mouth(woke, r["woke"]) and not _second(text, r.get("text", "")))):
                        act, reason, ref = False, "duplicate-moment", twin or r["event_id"]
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
    if act and woke and source.startswith("omi-wake") and not str(key).endswith(":and"):  # "Skip this" there, "Skip this and turn on the fan" here
        from . import versions
        for r in prior:
            if (r.get("act") and r.get("woke") and r.get("device") != device and str(r.get("source")).startswith("omi-wake")
                    and abs(woke - r["woke"]) <= _f("OMI_LEDGER_MOMENT_S", "2") and (rest := versions.after_first(ev["text"], r.get("text") or ""))):
                ev["rest"] = rest
                break
    if ref and reason in ("duplicate", "duplicate-moment") and source.startswith("omi-wake"):
        o = next((r for r in prior if r.get("event_id") == ref), {})
        ev["first"] = {"event_id": ref, "device": o.get("device"), "text": o.get("text") or ""}
        ev["differs"] = difference(ev["text"], o.get("text") or "")
        if o and _same(ev["text"], o.get("text") or "") is False or _QUESTION.search(ev["text"]):  # both versions side by side: which device hears better?
            ev["pair"] = {"answered": o.get("device"), "answered_text": o.get("text"), "dropped": device, "dropped_text": ev["text"]}
        if room and _instead(device, ev):
            act = ev["act"] = True
            ev["reason"] = "instead"  # a third device compares itself with this one
    if act and source.startswith("omi-wake"):
        global _last_request
        _last_request = ev["event_id"]
    _write(ev)
    return ev


def taken(device: str, since: float) -> str | None:
    """Another device that took a question by voice since then: the one that heard more of the same sentence."""
    now = time.time()
    with _lock:
        rows = _shared(now, max(0.0, now - since) + 2)
    return next((r.get("device") for r in rows if r.get("act") and str(r.get("source") or "").startswith("omi-wake") and r.get("device") != device
                 and r.get("ts", 0) >= since - 1), None)


def already_done(source_event: dict | None, reason: str) -> dict:
    """Record that an admitted command found its target state already true (no action taken)."""
    ev = {"event_id": uuid.uuid4().hex[:16], "ts": time.time(), "source": "check",
          "ref": (source_event or {}).get("event_id"), "act": False, "reason": "already-done", "detail": reason}
    _write(ev)
    return ev


def shadowed(key: str) -> bool:
    """True if this Omi segment was later typed into Telegram (keep one memory copy)."""
    return key in _shadowed


def _append(evs: list[dict]) -> None:
    with _io_lock:
        try:
            _dir().mkdir(parents=True, exist_ok=True)
            by_day: dict = {}
            for ev in evs:
                day = datetime.fromtimestamp(ev["ts"], timezone.utc)
                by_day.setdefault(f"ledger-{day:%Y-%m-%d}.jsonl", []).append(json.dumps(ev) + "\n")
            for name, lines in by_day.items():
                with (_dir() / name).open("a") as f:
                    f.write("".join(lines))
        except OSError:
            pass


def flush() -> None:
    """Write any queued ledger rows now (readers of the file call this first)."""
    with _wcond:
        evs, _wq[:] = list(_wq), []
    if evs:
        _append(evs)


def _writer_loop() -> None:
    while True:
        with _wcond:
            while not _wq:
                _wcond.wait()
        time.sleep(0.2)  # batch bursts
        flush()


def _write(ev: dict) -> None:
    global _writer
    with _lock:
        _recent.append(ev)
        del _recent[:-500]
    if os.environ.get("OMI_LEDGER_ASYNC", "1").strip().lower() in ("0", "false", "no", "off"):
        _append([ev])
        return
    with _wcond:
        _wq.append(ev)
        if _writer is None or not _writer.is_alive():
            _writer = threading.Thread(target=_writer_loop, daemon=True, name="ledger-writer")
            _writer.start()
        _wcond.notify()


def recent(limit: int = 50) -> list[dict]:
    flush()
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
    global _started
    flush()
    _started = time.time()
    with _lock:
        _claimed.clear()
        _recent.clear()
        _shadowed.clear()
    _reset_dictation()


# --- Dictation layer: Gboard dictation into Telegram that the Omi pendant overheard -----------------
# A Telegram message matching Omi speech from the previous OMI_DICTATION_WINDOW_S (60 s) is dictation:
# those Omi chunks are tagged dictation=telegram and never act (no wake, no follow-up, no fast path).
# Either order works: Telegram first -> voice_gate() drops the wake; Omi first -> the running turn is
# cancelled retroactively (cancelled()/device_cancelled() before it acts or speaks).

_dlock = threading.Lock()
_dcond = threading.Condition(_dlock)  # notified when a Telegram message lands (cancel or not)
_tg: list[dict] = []        # recent Telegram texts {text, ts}
_vturns: dict = {}          # voice turn key -> {device, text, ts, turn_id, chunks, cancelled}
_dictated: dict = {}        # chunk name -> {telegram_ts, score, text}
_SPOKEN_PUNCT = re.compile(r"\b(period|full stop|comma|question mark|exclamation (?:mark|point)|new line|colon)\b")


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", _SPOKEN_PUNCT.sub(" ", (text or "").lower()))


def similarity(a: str, b: str) -> float:
    """Share of `a`'s words found in order inside `b` (b may be a whole window of Omi speech)."""
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return 0.0
    m = difflib.SequenceMatcher(None, wa, wb, autojunk=False)
    return sum(bl.size for bl in m.get_matching_blocks()) / len(wa)


def _min_score(n_words: int) -> float:
    # short messages ("Sure.") need an exact hit; long dictations survive Whisper/Gboard drift
    return 1.0 if n_words <= 3 else _f("OMI_DICTATION_MIN_SCORE", "0.6")


def log(decision: str, reason: str, **kw) -> dict:
    """Decision record (follow-up window + dictation) in the same ledger telemetry file."""
    ev = {"event_id": uuid.uuid4().hex[:12], "ts": round(time.time(), 3), "source": kw.pop("source", "voice"),
          "decision": decision, "act": decision in ("act", "open"), "reason": reason, **kw}
    _write(ev)
    return ev


def telegram(text: str, ts: float | None = None, chunks: list[dict] | None = None) -> dict:
    """Match a Telegram message against recent Omi speech. Tags matching chunks and cancels voice turns
    built from them. Returns {dictation, score, chunks, cancelled}."""
    ts = ts or time.time()
    from . import thinkaloud
    thinkaloud.offer_telegram(text, ts)
    win = _f("OMI_DICTATION_WINDOW_S", "60")
    cs = [c for c in (chunks or []) if c.get("text") and not c.get("bob_playback") and not c.get("music")
          and c["end"] >= ts - win and c["start"] <= ts + 5]
    n = len(words(text))
    out = {"dictation": False, "score": 0.0, "chunks": [], "cancelled": []}
    if n and cs:
        out["score"] = round(similarity(text, " ".join(c["text"] for c in cs)), 2)
        if out["score"] >= _min_score(n):
            tw = set(words(text))
            out["dictation"] = True
            out["chunks"] = [c["name"] for c in cs
                             if (cw := set(words(c["text"]))) and len(cw & tw) / len(cw) >= 0.5]
    now = time.time()
    with _dlock:
        _tg.append({"text": text, "ts": ts})
        del _tg[:-50]
        keep = max(600.0, win * 4)
        for k in [k for k, v in _vturns.items() if now - v["ts"] > keep]:
            _vturns.pop(k, None)
        for k in [k for k, v in _dictated.items() if now - v["telegram_ts"] > keep]:
            _dictated.pop(k, None)
        for name in out["chunks"]:
            _dictated[name] = {"telegram_ts": ts, "score": out["score"], "text": text[:200]}
        for k, t in _vturns.items():
            if t.get("cancelled"):
                continue
            if (out["dictation"] and set(t["chunks"]) & set(out["chunks"])) or \
               (n > 3 and t["ts"] >= ts - win and similarity(t["text"], text) >= _min_score(len(words(t["text"])))):
                t["cancelled"] = "dictation"
                out["cancelled"].append(t.get("turn_id") or k)
                out["dictation"] = True
        _dcond.notify_all()
    if out["dictation"]:
        log("drop", "telegram-dictation", source="telegram", text=text[:200], score=out["score"],
            chunks=out["chunks"], cancelled_turns=out["cancelled"], telegram_ts=ts)
        with _lock:
            _shadowed.update(out["chunks"])   # memory dedupe: these segments are the Telegram message
    return out


def tag(chunks: list[dict]) -> list[dict]:
    with _dlock:
        for c in chunks:
            if c.get("name") in _dictated:
                c["dictation"] = "telegram"
    return chunks


def recent_telegram_match(text: str, now: float | None = None) -> dict | None:
    now = now or time.time()
    n = len(words(text))
    if not n:
        return None
    with _dlock:
        tg = [e for e in _tg if now - e["ts"] <= _f("OMI_DICTATION_WINDOW_S", "60") + 30]
    for e in reversed(tg):
        s = max(similarity(text, e["text"]), similarity(e["text"], text))
        if s >= _min_score(min(n, len(words(e["text"])))):
            return {"text": e["text"][:200], "telegram_ts": e["ts"], "score": round(s, 2)}
    return None


def voice_gate(key: str, device: str, text: str, ts: float, chunks: list[str], kind: str = "wake",
               turn_id: str | None = None, **kw) -> tuple[bool, str]:
    """Dictation gate before a voice turn acts. Returns (act, reason); drops are logged."""
    with _dlock:
        tagged = [n for n in chunks if n in _dictated]
    if tagged:
        log("drop", "dictation-tagged", key=key, device=device, kind=kind, text=text[:200], chunks=tagged, **kw)
        return False, "dictation"
    m = recent_telegram_match(text)
    if m:
        log("drop", "dictation-telegram-first", key=key, device=device, kind=kind, text=text[:200], match=m, **kw)
        return False, "dictation"
    with _dlock:
        _vturns[key] = {"device": device, "text": text, "ts": ts, "turn_id": turn_id, "chunks": list(chunks)}
    return True, kind


def bind(key: str, turn_id: str | None) -> None:
    with _dlock:
        if key in _vturns:
            _vturns[key]["turn_id"] = turn_id


def cancelled(key: str | None) -> str | None:
    with _dlock:
        t = _vturns.get(key or "")
        return t.get("cancelled") if t else None


def wait_cancelled(key: str | None, timeout: float) -> str | None:
    """Wait up to timeout for a racing Telegram copy to cancel this voice turn. Returns early (with the
    reason) as soon as it is cancelled; event-driven, no fixed sleep."""
    end = time.time() + max(0.0, timeout)
    with _dcond:
        while True:
            t = _vturns.get(key or "")
            if t and t.get("cancelled"):
                return t["cancelled"]
            left = end - time.time()
            if left <= 0:
                return None
            _dcond.wait(left)


def telegram_recent(within: float) -> bool:
    """A Telegram message from Damon landed in the last `within` seconds (typing/dictation in flight)."""
    now = time.time()
    with _dlock:
        return any(now - m["ts"] <= within for m in _tg)


def device_cancelled(device: str, within: float | None = None) -> str | None:
    """Latest voice turn on this device was cancelled as dictation (the agent may still omi__speak)."""
    within = _f("OMI_LEDGER_CONT_S", "120") if within is None else within
    now = time.time()
    with _dlock:
        last = max((t for t in _vturns.values() if t["device"] == device and now - t["ts"] <= within),
                   key=lambda t: t["ts"], default=None)
        return last.get("cancelled") if last else None


def _reset_dictation() -> None:
    with _dlock:
        _tg.clear(); _vturns.clear(); _dictated.clear()
