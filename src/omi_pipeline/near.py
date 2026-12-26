"""The music around a room speaker goes down while he talks to Bob there, and comes back (Damon, 2026-12-26).

Off without "near" in OMI_ROOM_SPEAKERS: {"voice-pe": {"near": ["media_player.a", ...], "near_to": 0.4, "near_ms": 200}}: the single speakers around it, never a group.
A group's volume is one number for several; here each speaker goes to near_to of its own level and back to its own. Only what really plays and isn't muted.

- Always in small steps, down and up. Google speakers followed steps 0.2 s apart; faster is unknown.
- Up again when the speaker is idle for HOLD_S, whether he asked something or not; after MOST_S at the latest; after a restart from near.json. What fails is tried again.
- A level that none of our steps explains is his hand: that speaker is left where he put it.
- A volume, source or room command by Bob puts the real levels back first (duck.release_for_volume).

It has its own table and shares nothing with the receiver's dip in duck.py; one speaker is only ever in one of the two.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

HOLD_S, MOST_S, KEEP_S = 1.5, 60.0, 3600.0
RETRY_S = (2, 5, 15, 30, 60)
SAME = 0.015                 # whole percent, rounded or cut off
DOUBT_S = 0.6
LATE_S = 3.0                 # so long after a step the player may still report an earlier one
STEP = 0.08                  # the largest step
_lock = threading.RLock()
_low: dict[str, dict] = {}   # entity -> {orig, to, holders, t, sent: [(level, when)], hand, stop, ms, up}
_timers: dict[str, threading.Timer] = {}  # device -> end of the hold, or the limit
_ours = threading.local()


def _log(m: str) -> None:
    print(f"[near] {m}", flush=True)


def _num(c: dict, k: str, default: float, least: float, most: float) -> float:
    try:
        return min(most, max(least, float(c.get(k, default))))
    except (TypeError, ValueError):
        return default


def mine() -> bool:
    """This volume command is one of our own steps."""
    return getattr(_ours, "on", False)


def around(device: str | None) -> list[str]:
    from . import room
    n = room._conf(device).get("near")
    return [str(e) for e in n if str(e).startswith("media_player.")] if isinstance(n, list) and not room.is_test(device) else []


def low(entity: str) -> bool:
    """Its level isn't his at the moment. Also for a group with such a speaker in it."""
    with _lock:
        if not _low or entity in _low:
            return entity in _low
    from . import duck
    m = ((duck._get(entity) or {}).get("attributes") or {}).get("group_members") or []
    with _lock:
        return any(e in _low for e in m)


# --- what goes to the speaker -------------------------------------------------------------------
def _send(e: str, d: dict, v: float) -> bool:
    from . import duck, haact
    v = round(v, 2)
    with _lock:
        if d["hand"] or _low.get(e) is not d:
            return False
        d["sent"].append((v, time.time()))  # known before it is sent: the report can be faster than the answer
    _ours.on = True
    try:
        r = haact.call("media_player", "volume_set", {"volume_level": round(min(1.0, v + 0.002), 3)}, entities=[e], path="fast", device=d["device"],
                       transcript="[near]", caller=duck._caller)  # + 0.002: 0.57 would be cut off to 56
        return bool(r.get("ok"))
    except Exception:  # noqa: BLE001
        return False
    finally:
        _ours.on = False


def _fade(e: str, d: dict, to: float, stop: threading.Event, quick: bool = False) -> bool | None:
    """None: ended early, by his hand or because the other direction took over."""
    start = d["sent"][-1][0]
    n = max(1, -int(-(abs(to - start) / STEP + 0.001) // 1) if abs(to - start) > SAME else 1)
    gap, ok = (0.08 if quick else d["ms"] / 1000), True
    for i in range(1, n + 1):
        if i > 1 and stop.wait(gap) or stop.is_set() or d["hand"]:
            return None
        while d.get("doubt") is not None and not stop.wait(0.05):
            pass
        if stop.is_set():
            return None
        ok = _send(e, d, start + (to - start) * i / n)
        if not ok:
            return None if d["hand"] else False
    return ok


def _state(e: str) -> tuple[float | None, bool, bool]:
    """-> (level, does it play, is it muted)"""
    from . import duck
    s = duck._get(e) or {}
    a = s.get("attributes") or {}
    v = a.get("volume_level")
    return (float(v) if isinstance(v, (int, float)) else None), s.get("state") == "playing", bool(a.get("is_volume_muted"))


# --- down ---------------------------------------------------------------------------------------
def listening(device: str) -> None:
    """He said the wake word there, or Bob listens on. Never blocks."""
    es = around(device)
    if not es:
        return
    from . import room
    c = room._conf(device)
    to, ms = _num(c, "near_to", 0.4, 0.1, 1.0), _num(c, "near_ms", 200, 50, 1000)
    with _lock:
        _timer(device, MOST_S)
    for e in es:
        threading.Thread(target=_down, args=(e, device, to, ms), daemon=True, name="near").start()


def busy(device: str) -> None:
    """Bob thinks or talks: the hold that was running doesn't count."""
    with _lock:
        if any(device in d["holders"] for d in _low.values()):
            _timer(device, MOST_S)


def _down(e: str, device: str, share: float, ms: float) -> None:
    from . import duck
    try:
        v, plays, muted = _state(e)
        with duck._lock, _lock:
            if e in duck._dips or e in duck._owed or device not in _timers:
                return
            d = _low.get(e)
            if d and d["hand"]:
                return
            if d:
                d["holders"].add(device)
                if not d["up"]:
                    return
                d["stop"].set()  # it was on its way up: down again, his level stays the one we know
            else:
                if v is None or v <= 0.05 or not plays or muted or share >= 1:
                    return
                d = _low[e] = {"device": device, "orig": v, "holders": {device}, "t": time.time(), "sent": [(v, time.time())], "hand": False, "ms": ms}
            d["to"], d["up"], stop = max(0.03, d["orig"] * share), False, threading.Event()
            d["stop"] = stop
            _save()
        r = _fade(e, d, d["to"], stop)
        _log(f"{e} {d['orig']:.2f} -> {d['to']:.2f}" + ("" if r else " ended early" if r is None else " failed"))
        if r is False:
            _up(e, d)
    except Exception as x:  # noqa: BLE001
        _log(f"dip failed: {type(x).__name__}: {x}")
        with _lock:
            d = _low.get(e)
        if d:
            _up(e, d)


# --- up -----------------------------------------------------------------------------------------
def _timer(device: str, s: float) -> None:  # under _lock
    if t := _timers.pop(device, None):
        t.cancel()
    t = _timers[device] = threading.Timer(s, _over, args=(device,))
    t.daemon = True
    t.start()


def idle(device: str) -> None:
    """The speaker is done. A moment later, because Bob may listen on right after his answer."""
    with _lock:
        if device in _timers:
            _timer(device, HOLD_S)


def _over(device: str) -> None:
    with _lock:
        if t := _timers.pop(device, None):
            t.cancel()
        mine = []
        for e, d in _low.items():
            if device in d["holders"]:
                d["holders"].discard(device)
                if not d["holders"]:
                    mine.append((e, d))
    for e, d in mine:
        threading.Thread(target=_up, args=(e, d), daemon=True, name="near-up").start()


def _up(e: str, d: dict, quick: bool = False, n: int = 0) -> bool:
    with _lock:
        if _low.get(e) is not d or d["holders"] and not quick and n:
            return False
        d["stop"].set()
        stop = d["stop"] = threading.Event()
        d["up"] = True
    v, plays, muted = _state(e)
    if muted:
        r = False  # setting a level may unmute it: later
    elif v is None:
        r = False
    elif plays:
        r = _fade(e, d, d["orig"], stop, quick)
    else:
        r = _send(e, d, d["orig"])  # nothing to be heard: at once
    if r:
        for _ in range(6):  # does it show his level?
            v = _state(e)[0]
            if d["hand"] or v is not None and abs(v - d["orig"]) <= SAME:
                break
            time.sleep(0.25)
        else:
            r = False
    with _lock:
        if _low.get(e) is not d or d["stop"] is not stop:
            return False
        if r or d["hand"] or time.time() - d["t"] > KEEP_S:
            _low.pop(e)
            _save()
            _log(f"{e} " + ("changed by hand, left there" if d["hand"] else f"back to {d['orig']:.2f}" if r else f"NOT back to {d['orig']:.2f}, given up"))
            return bool(r)
        if r is None:
            return False
    t = threading.Timer(RETRY_S[min(n, len(RETRY_S) - 1)], _up, args=(e, d, False, n + 1))
    t.daemon = True
    t.start()
    return False


def release() -> None:
    """A volume, source or room command runs next: his levels back now, and not down again before the next "Hey Bob"."""
    if mine():
        return
    with _lock:
        for t in _timers.values():
            t.cancel()
        _timers.clear()
        ds = list(_low.items())
        for _, d in ds:
            d["holders"].clear()
    ths = [threading.Thread(target=_up, args=(e, d, True), daemon=True) for e, d in ds]
    for t in ths:
        t.start()
    for t in ths:
        t.join(4)  # one that failed is tried again, until the command (or his hand) sets another level: that is seen in on_state


# --- his hand -----------------------------------------------------------------------------------
def on_state(data: dict) -> None:
    """Every state change of a player."""
    new = data.get("new_state") or {}
    e, v = str(data.get("entity_id") or new.get("entity_id") or ""), (new.get("attributes") or {}).get("volume_level")
    with _lock:
        d = _low.get(e)
        if not d or d["hand"] or not isinstance(v, (int, float)):
            return
        now, last = time.time(), len(d["sent"]) - 1
        fits = [i for i, (x, _) in enumerate(d["sent"]) if abs(v - x) <= SAME and (i == last or now - d["sent"][i + 1][1] <= LATE_S)]
        if fits and fits[-1] >= d.get("seen", 0):
            d["seen"], d["doubt"] = fits[-1], None
            return
        if fits:  # back at a level we have passed: an old report, or his hand just there. No step until that is clear
            if d.get("doubt") is None:
                d["doubt"] = v
                t = threading.Timer(DOUBT_S, _clear, args=(e, d, float(v)))
                t.daemon = True
                t.start()
            return
        d["hand"], over = True, d["sent"][-1]
        d["stop"].set()
        _save()
    _log(f"{e}: he set it to {v:.2f}")
    if now - over[1] < LATE_S:  # a step of ours may still land on top of his
        t = threading.Timer(0.7, _his, args=(e, d, float(v), over[0]))
        t.daemon = True
        t.start()


def _clear(e: str, d: dict, v: float) -> None:
    at = _state(e)[0]
    with _lock:
        if _low.get(e) is not d or d.get("doubt") is None:
            return
        d["doubt"] = None
        if at is None or abs(at - v) > SAME:
            return
        d["hand"] = True
        d["stop"].set()
        _save()
    _log(f"{e}: he set it to {v:.2f}")


def _his(e: str, d: dict, v: float, ours: float) -> None:
    from . import duck, haact
    at = _state(e)[0]
    if at is None or abs(at - v) <= SAME or abs(at - ours) > SAME:
        return
    with _lock:
        if _low.get(e, d) is not d:
            return
    _ours.on = True
    try:
        haact.call("media_player", "volume_set", {"volume_level": round(v + 0.002, 3)}, entities=[e], path="fast", device=d["device"], transcript="[near his level]", caller=duck._caller)
    finally:
        _ours.on = False


# --- a restart ----------------------------------------------------------------------------------
def _file() -> Path | None:
    p = os.environ.get("OMI_INTAKE_DIR")
    return Path(p) / "near.json" if p else None


def _save() -> None:  # under _lock
    p = _file()
    if not p:
        return
    try:
        o = {e: {k: d[k] for k in ("orig", "to", "t", "device")} for e, d in _low.items() if not d["hand"]}
        if not o:
            p.unlink(missing_ok=True)
            return
        tmp = p.with_suffix(f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(o))
        os.replace(tmp, p)
    except OSError as x:
        _log(f"not saved: {x}")


def recover() -> int:
    """What the last process left low. Between its two levels it is ours; anywhere else he has changed it since."""
    p = _file()
    try:
        old = json.loads(p.read_text()) if p else {}
    except (OSError, ValueError):
        return 0
    n = 0
    for e, o in old.items():
        try:
            d = {"device": o["device"], "orig": float(o["orig"]), "to": float(o["to"]), "t": float(o["t"]), "holders": set(), "hand": False, "ms": 200, "up": True, "stop": threading.Event()}
        except (KeyError, TypeError, ValueError):
            continue
        v = _state(e)[0]
        if time.time() - d["t"] > KEEP_S or v is not None and not d["to"] - SAME <= v <= d["orig"] + SAME:
            continue
        with _lock:
            if e in _low:
                continue
            d["sent"] = [(v if v is not None else d["to"], time.time())]
            _low[e] = d
        n += 1
        threading.Thread(target=_up, args=(e, d), daemon=True, name="near-up").start()
    with _lock:
        _save()
    return n


def reset() -> None:  # tests
    with _lock:
        for t in _timers.values():
            t.cancel()
        for d in _low.values():
            d["stop"].set()
        _timers.clear()
        _low.clear()
