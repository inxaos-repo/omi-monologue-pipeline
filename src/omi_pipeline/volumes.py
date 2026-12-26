"""The level he last used on each player, by any route: voice, app or knob. For music that comes to a player that is off and shows none.

Learned from Home Assistant's states: a level counts once it has stayed for 20 s with nothing of ours going on: no dip, restore, announcement or move. So what
Bob sets for himself is never taken for his. Each player has its own number, 0 to 1 of its own scale. In $OMI_INTAKE_DIR/volumes.json.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

_lock = threading.Lock()
_mem: dict[str, dict] | None = None  # entity -> {level: his, or None, given: a careful start of ours that isn't his, or None, t}
_seen: dict[str, dict] = {}  # entity -> the newest level reported {level, since, timer}


def _file() -> Path | None:
    d = os.environ.get("OMI_INTAKE_DIR")
    return Path(d) / "volumes.json" if d else None


def _load() -> dict:  # under _lock
    global _mem
    if _mem is None:
        try:
            d = json.loads(p.read_text()) if (p := _file()) else {}
            num = lambda x: None if x is None else min(1.0, max(0.0, float(x)))  # noqa: E731
            _mem = {k: {"level": num(v["level"]), "given": num(v.get("given")), "t": float(v["t"])} for k, v in d.items() if v["level"] is None or 0 <= float(v["level"]) <= 1}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            _mem = {}
    return _mem


def last(entity: str) -> float | None:
    with _lock:
        return (_load().get(entity) or {}).get("level")


def _ours(entity: str) -> bool:
    """Something of Bob's holds, or just held, this level."""
    from . import duck, musicmove
    with duck._lock:
        if entity in duck._dips or entity in duck._owed:
            return True
    w = musicmove._watching
    return any(entity in lv.before for lv in list(musicmove._moving)) or bool(w and not w[0].is_set() and entity in w[1].before)


def _keep(entity: str, level: float) -> None:
    from . import duck
    with _lock:
        was = _load().get(entity) or {}
        if was.get("given") is not None and abs(was["given"] - level) <= duck.NEAR:
            return  # the careful start, still untouched
        if was.get("given") is None and abs((was.get("level") if was.get("level") is not None else -1) - level) < 0.004:
            return
        _load()[entity] = {"level": round(level, 4), "given": None, "t": time.time()}
        _save()


def given(entity: str, level: float) -> None:
    """Bob starts this player at a careful level, lower than he had it. That isn't his level: the one he had stays remembered."""
    with _lock:
        _load()[entity] = {"level": (_load().get(entity) or {}).get("level"), "given": round(level, 4), "t": time.time()}
        _save()


def _save() -> None:  # under _lock
    try:
        if p := _file():
            tmp = p.with_suffix(f".tmp{os.getpid()}")
            tmp.write_text(json.dumps(_mem))
            os.replace(tmp, p)
    except OSError:
        pass


def _settled(entity: str, level: float) -> None:
    with _lock:
        s = _seen.get(entity)
        if not s or s["level"] != level:
            return  # changed since; that one has its own timer
    from . import duck
    if _ours(entity) or duck.leftover(entity, level):
        return _later(entity, level)  # look again when that is over
    now = duck._get(entity)
    v = duck.level(now) if duck.awake(now) else None
    if v is not None and abs(v - level) <= duck.NEAR:
        return _keep(entity, level)
    with _lock:  # switched off meanwhile, or already different: it was a dip or a passing level, not one he used
        if _seen.get(entity) is s:
            _seen.pop(entity)


def _later(entity: str, level: float) -> None:
    t = threading.Timer(float(os.environ.get("OMI_VOLUME_SETTLE_S", "20")), _settled, args=(entity, level))
    t.daemon = True
    with _lock:
        if (old := (_seen.get(entity) or {}).get("timer")):
            old.cancel()
        _seen[entity] = {"level": level, "timer": t}
    t.start()


def on_state(data: dict) -> None:
    """A state_changed event."""
    e, new = str(data.get("entity_id") or ""), data.get("new_state") or {}
    v = (new.get("attributes") or {}).get("volume_level")
    if not e.startswith("media_player.") or new.get("state") in ("off", "unavailable", "unknown", None) or not isinstance(v, (int, float)) or isinstance(v, bool):
        return
    with _lock:
        if (_seen.get(e) or {}).get("level") == float(v):
            return
    _later(e, float(v))


def reset() -> None:  # tests
    global _mem
    with _lock:
        for s in _seen.values():
            s["timer"].cancel()
        _seen.clear()
        _mem = None
