"""Duck the playing HA media_player while a wake turn runs (OMI_DUCK, default on; =0 disables).

on_wake() fires on the first wake-turn chunk the server sees: it never blocks (background thread),
uses only the cached HA states (or one single-entity GET of the preferred player; never a full
/api/states fetch), lowers volume to OMI_DUCK_RATIO (0.2) x current and remembers the original.
on_turn_end() (turn closed: played / timeout) or the OMI_DUCK_MAX_S (20 s) timer restores it.
Restore sets volume_level only (never play/resume), and skips when the level moved away from the
ducked value (someone/the command changed it). release_for_volume(): a volume command in this turn
restores synchronously first, then the command runs on the real level and no restore follows.
"""
from __future__ import annotations

import os
import threading
import time

_lock = threading.Lock()
_ducks: dict[str, dict] = {}        # device -> {entity, orig, level, wake_ms, t, timer}
_seen: dict[str, int] = {}          # device -> last wake_ms handled (one duck per wake)
_caller = None                      # tests: haact caller override
_getter = None                      # tests: entity state getter override


def enabled() -> bool:
    return os.environ.get("OMI_DUCK", "1") not in ("0", "false", "no", "off")


def _ratio() -> float:
    try:
        return min(1.0, max(0.0, float(os.environ.get("OMI_DUCK_RATIO", "0.2"))))
    except ValueError:
        return 0.2


def _max_s() -> float:
    try:
        return float(os.environ.get("OMI_DUCK_MAX_S", "20"))
    except ValueError:
        return 20.0


def _log(m: str) -> None:
    print(f"[duck] {m}", flush=True)


def _get(entity: str) -> dict | None:
    if _getter:
        return _getter(entity)
    from . import haact
    try:
        return haact.state_of(entity)  # live websocket mirror, else one REST GET
    except Exception:
        return None


def _playing() -> dict | None:
    """Playing media_player from the cached states (any age <= 10 min) or one entity GET."""
    from . import haact, media
    st = haact._states_cache.get("states") or []
    if st and time.time() - haact._states_cache.get("t", 0) < 600:
        p = media.resolve(st, "pause")  # 'pause' -> playing players only
        if p:
            fresh = _get(p["entity_id"])  # confirm + current volume (single entity, cheap)
            return fresh if fresh and fresh.get("state") == "playing" else None
    s = _get(media.PREFERRED)
    return s if s and s.get("state") == "playing" else None


def _set(entity: str, level: float, device: str | None, why: str) -> bool:
    from . import haact
    r = haact.call("media_player", "volume_set", {"volume_level": level}, entities=[entity], path="fast",
                   device=device, transcript=f"[duck {why}]", caller=_caller)
    return bool(r.get("ok"))


def on_wake(device: str | None, wake_ms) -> threading.Thread | None:
    """Fire-and-forget duck for a new wake turn. Returns the thread (tests) or None."""
    if not enabled() or not device or not wake_ms:
        return None
    from . import haact
    if not haact.configured() and _caller is None:
        return None
    with _lock:
        if _seen.get(device) == wake_ms:
            return None
        _seen[device] = wake_ms
    th = threading.Thread(target=_duck, args=(device, wake_ms), daemon=True, name="duck")
    th.start()
    return th


def _duck(device: str, wake_ms) -> None:
    try:
        with _lock:
            if device in _ducks:  # still ducked from a previous turn: keep its original
                d = _ducks[device]
                d["wake_ms"] = wake_ms
                _arm(device, d)
                return
        p = _playing()
        if not p:
            return
        vol = (p.get("attributes") or {}).get("volume_level")
        if vol is None or float(vol) <= 0.05:
            return
        orig = float(vol)
        lvl = round(orig * _ratio(), 2)
        if not _set(p["entity_id"], lvl, device, "down"):
            return
        with _lock:
            d = {"entity": p["entity_id"], "orig": orig, "level": lvl, "wake_ms": wake_ms, "t": time.time()}
            _ducks[device] = d
            _arm(device, d)
        _log(f"{device}: {p['entity_id']} {orig:.2f} -> {lvl:.2f}")
    except Exception as e:
        _log(f"duck failed: {type(e).__name__}: {e}")


def _arm(device: str, d: dict) -> None:  # under _lock
    if d.get("timer"):
        d["timer"].cancel()
    t = threading.Timer(_max_s(), restore, args=(device, "timeout"))
    t.daemon = True
    d["timer"] = t
    t.start()


def ducked(device: str) -> dict | None:
    with _lock:
        d = _ducks.get(device)
        return dict(d) if d else None


def on_turn_end(device: str | None) -> None:
    """Turn closed: restore in the background (never blocks the caller; may hold turns._lock)."""
    if not device:
        return
    with _lock:
        if device not in _ducks:
            return
    threading.Thread(target=restore, args=(device, "turn_end"), daemon=True, name="unduck").start()


def restore(device: str, why: str = "turn_end") -> bool:
    with _lock:
        d = _ducks.pop(device, None)
        if d and d.get("timer"):
            d["timer"].cancel()
    if not d:
        return False
    try:
        cur = _get(d["entity"])
        lvl = ((cur or {}).get("attributes") or {}).get("volume_level")
        if lvl is not None and abs(float(lvl) - d["level"]) > 0.015:
            _log(f"{device}: {d['entity']} volume moved to {lvl} ({why}); not restoring")
            return False
        ok = _set(d["entity"], d["orig"], device, "restore")  # volume only: never resumes a paused player
        _log(f"{device}: {d['entity']} restore {d['orig']:.2f} ({why}) ok={ok}")
        return ok
    except Exception as e:
        _log(f"restore failed: {type(e).__name__}: {e}")
        return False


def release_for_volume(device: str | None) -> None:
    """A volume command is about to run: put the real level back now (sync) so it nudges from that."""
    if device:
        restore(device, "volume_cmd")


def reset() -> None:  # tests
    global _caller, _getter
    with _lock:
        for d in _ducks.values():
            if d.get("timer"):
                d["timer"].cancel()
        _ducks.clear()
        _seen.clear()
    _caller = _getter = None
