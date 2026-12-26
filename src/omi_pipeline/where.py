"""Which room is he in? Clues with a time go in; a room, or unknown, comes out, with the clues it rests on.

A clue is {device, room, kind, t, strength}. A device's room is its Home Assistant area, so a new or moved device needs no code. Kinds now:
wake (a room speaker began to listen), request (it understood words), named (he asked for something in another room: no sign that he is there, but he may be
leaving). Others can be noted the same way; they are logged, and count once guess() knows their kind.

The device he wears says WHAT he asked, never where. A room device that is silent proves nothing: it may not have heard him, and Home Assistant refuses a second
wake with the same words within 2 s. Several rooms and nothing that separates them = unknown.

Every guess is logged with its clues in $OMI_TELEMETRY_DIR/where-<day>.jsonl, and again when a later clue agrees or not. Kept OMI_WHERE_DAYS (7) days, by the
date in the name; 0 = no history: nothing is written and what is there goes. Nothing is noted or written while guest mode is on.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid

RECENT_S = 180.0  # 2026-12-25: he was still there 2:23 after a request at the room speaker, and on his way out after 4:10
STAY_S = 1200.0   # longer only with every sign in _still_there(). 12-25 and 12-26: right 8 of 8 times, up to 18 min after the last request
MOVED_S = 45.0    # in the Loft the motion sensor saw him again at least every minute while he was there
CHECK_S = 120.0
_lock = threading.Lock()
_clues: list[dict] = []
_open: list[dict] = []  # guesses that a later clue can still judge


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def room_of(device: str) -> str | None:
    """Home Assistant's area of the speaker; the name in our own settings only while it has none there."""
    from . import haact, room
    c = room.speakers().get(room.split(device)[0]) or {}
    if not c:
        return None  # worn or carried
    try:
        area = (haact._meta_cache["meta"].get(c.get("satellite") or "") or {}).get("area")  # what is known already: this never waits
    except Exception:  # noqa: BLE001
        area = None
    return area or c.get("name")


def key(room: str | None) -> str:
    """"The Loft" in Home Assistant and "Loft" in our settings are one room."""
    return re.sub(r"^the ", "", " ".join((room or "").lower().split()))


def _log(kind: str, d: dict) -> None:
    from . import guests, turns
    if _f("OMI_WHERE_DAYS", 7) <= 0 or guests.on():
        return
    try:
        p = turns._dir()
        p.mkdir(parents=True, exist_ok=True)
        f = p / f"where-{time.strftime('%Y-%m-%d')}.jsonl"
        with f.open("a") as o:
            o.write(json.dumps({"ts": round(time.time(), 3), "log": kind, **d}) + "\n")
    except OSError:
        pass


_cleaned = [0.0]


def clean(now: float | None = None) -> int:
    """Old history goes, also on days without a clue. May be asked every second; it looks once an hour."""
    from . import turns
    now = now or time.time()
    if 0 <= now - _cleaned[0] < 3600:
        return 0
    _cleaned[0], n = now, 0
    days = max(0, int(_f("OMI_WHERE_DAYS", 7)))
    first = time.strftime("%Y-%m-%d", time.localtime(now - (days - 1) * 86400)) if days else "9999"  # today is one of the days
    try:
        for old in turns._dir().glob("where-*.jsonl"):
            if old.stem[6:] < first:
                old.unlink(missing_ok=True)
                n += 1
    except OSError:
        pass
    return n


def note(device: str, kind: str, room: str | None = None, t: float | None = None, strength: float | None = None) -> None:
    from . import guests
    from . import room as rooms
    if rooms.is_test(device) or guests.on():
        return
    where = room or room_of(device)
    if not where:
        return
    c = {"device": device, "room": where, "kind": kind, "t": t or time.time(), "strength": strength}
    with _lock:
        _clues.append(c)
        del _clues[:-200]
        judged = [g for g in _open if kind in ("wake", "request") and 0 < c["t"] - g["at"] <= CHECK_S]
        _open[:] = [g for g in _open if g not in judged and c["t"] - g["at"] <= CHECK_S]
    _log("clue", c)
    for g in judged:
        _log("check", {"guess": g["id"], "guessed": g["room"], "room": where, "right": key(g["room"]) == key(where) if g["room"] else None, "after_s": round(c["t"] - g["at"], 1), "by": device})


_went: dict[str, float] = {}  # room, or WORN for a phone or pendant -> when he last asked something new there
WORN = "*worn"


def went_on(device: str) -> None:
    """A new request, with words that ask for something: not "yep", not something he dictated, not the second half of one sentence, not a test device."""
    from . import room as rooms
    if rooms.is_test(device):
        return
    k = key(room_of(device)) if rooms.is_room(device) else WORN if rooms.is_personal(device) else None
    if k:
        with _lock:
            _went[k] = time.time()


def newer(room: str | None, since: float) -> bool:
    """Has he asked Bob something else since then: at this room's speaker, or at the one he wears?"""
    with _lock:
        return max(_went.get(WORN, 0), _went.get(key(room), 0)) > since


def newer_elsewhere(device: str, since: float) -> bool:
    """Has he asked something since then at another speaker, or at the one he wears?"""
    own = key(room_of(device))
    with _lock:
        return any(t > since for k, t in _went.items() if k != own)


def newer_anywhere(since: float) -> bool:
    with _lock:
        return max(_went.values(), default=0) > since


def last_asked(room: str | None) -> float:
    """When he last asked something there, or at the one he wears. 0 = never."""
    with _lock:
        return max(_went.get(WORN, 0), _went.get(key(room), 0))


def listening(room: str | None, asked: float | None = None) -> bool:
    """A speaker in this room hears something right now. What, or whether it was only noise or Bob himself, shows when it is done.
    asked = when his request was complete (room.hearing)."""
    from . import room as rooms
    return any(key(room_of(d)) == key(room) for d in rooms.hearing(asked))


def asked(device: str, text: str) -> None:
    """A request with words. Another room named in it is a clue as well: "turn off the media room lights" is often said on the way out."""
    from . import haact
    from . import room as rooms
    mine = room_of(device)
    if rooms.is_room(device):
        note(device, "request")
    if time.time() - haact._meta_cache["t"] > 600:
        threading.Thread(target=haact.meta, daemon=True, name="areas").start()  # for the next time: this never waits
    areas = {m.get("area") for m in list(haact._meta_cache["meta"].values()) if m.get("area")}
    low = f" {text.lower()} "
    for a in areas:
        if key(a) != key(mine) and re.search(rf"\b{re.escape(key(a))}\b", low):
            note(device, "named", room=a)


def guess(device: str, since: float, until: float | None = None, now: float | None = None) -> dict:
    """For a request said between since and until. -> {id, room, confidence: same-request | recent | still-there | none, clues, at}"""
    now = now or time.time()
    until = until or now
    mine = room_of(device)
    with _lock:
        clues = [c for c in _clues if c["t"] <= now]
    heard = [c for c in clues if c["kind"] == "wake" and since <= c["t"] <= until and c["device"] != device]
    rooms = {key(r): r for r in [c["room"] for c in heard] + ([mine] if mine else [])}
    used, where, sure = heard, None, "none"
    if len(rooms) == 1:
        where, sure = next(iter(rooms.values())), "same-request"
    elif not rooms and not _away():
        last = next((c for c in reversed(sorted(clues, key=lambda c: c["t"])) if c["kind"] in ("request", "wake", "named")), None)
        if last and last["kind"] == "request" and now - last["t"] <= _f("OMI_WHERE_RECENT_S", RECENT_S):
            where, sure, used = last["room"], "recent", [last]
        elif last and last["kind"] in ("request", "wake") and now - last["t"] <= _f("OMI_WHERE_STAY_S", STAY_S) and _still_there(last["room"], last["t"], now):
            where, sure, used = last["room"], "still-there", [last]
        elif last:
            used = [last]
    g = {"id": uuid.uuid4().hex[:8], "device": device, "room": where, "confidence": sure, "at": now,
         "clues": [{"device": c["device"], "room": c["room"], "kind": c["kind"], "age_s": round(now - c["t"], 1)} for c in used]}
    from . import guests
    if not guests.on():
        with _lock:
            _open.append(g)
            del _open[:-20]
        _log("guess", g)
    return g


def _stay(room: str) -> dict:
    """OMI_WHERE_STAY: {"Loft": {"motion": "binary_sensor.x", "left": ["binary_sensor.on_the_way_out", ...]}}. Without it: RECENT_S and no longer."""
    try:
        o = json.loads(os.environ.get("OMI_WHERE_STAY") or "{}")
        return next((v for k, v in o.items() if key(k) == key(room) and isinstance(v, dict)), {})
    except (ValueError, AttributeError):
        return {}


def _changed(s: dict) -> float | None:
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(s.get("last_changed"))).timestamp()
    except ValueError:
        return None


def _still_there(room: str, since: float, now: float) -> bool:
    """All of it: his music plays there, the motion sensor there has just seen somebody, and nobody has moved on the way out since his last words there. Any doubt, or a
    sensor that says nothing: no. An answer on the phone is always heard, one in an empty room isn't."""
    from . import aloud, haact
    c = _stay(room)
    if not c.get("motion") or not aloud.usable(room):
        return False
    try:
        m = haact.state_of(c["motion"]) or {}
        t = _changed(m)
        if m.get("state") not in ("on", "off") or t is None or t < since or now - t > (300 if m["state"] == "on" else MOVED_S):
            return False
        for e in c.get("left") or []:
            x = haact.state_of(e) or {}
            if x.get("state") not in ("on", "off") or x["state"] == "on" or (_changed(x) or now) > since:
                return False
        return True
    except Exception:  # noqa: BLE001
        return False


def _away() -> bool:
    """OMI_WHERE_PERSON (a person entity) is not at home."""
    from . import haact
    who = os.environ.get("OMI_WHERE_PERSON")
    return bool(who) and any(s.get("entity_id") == who and s.get("state") == "not_home" for s in haact._states_cache.get("states") or [])


def reset() -> None:  # tests
    with _lock:
        _clues.clear()
        _open.clear()
    _went.clear()
    _cleaned[0] = 0.0
