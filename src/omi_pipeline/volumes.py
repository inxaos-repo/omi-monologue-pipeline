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
_mem: dict[str, dict] | None = None  # entity -> {level, t}
_seen: dict[str, dict] = {}  # entity -> the newest level reported {level, since, timer}


def _file() -> Path | None:
    d = os.environ.get("OMI_INTAKE_DIR")
    return Path(d) / "volumes.json" if d else None


def _load() -> dict:  # under _lock
    global _mem
    if _mem is None:
        try:
            d = json.loads(p.read_text()) if (p := _file()) else {}
            _mem = {k: {"level": float(v["level"]), "t": float(v["t"])} for k, v in d.items() if 0 <= float(v["level"]) <= 1}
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
    with _lock:
        mem = _load()
        if abs((mem.get(entity) or {}).get("level", -1) - level) < 0.004:
            return
        mem[entity] = {"level": round(level, 4), "t": time.time()}
        try:
            if p := _file():
                tmp = p.with_suffix(f".tmp{os.getpid()}")
                tmp.write_text(json.dumps(mem))
                os.replace(tmp, p)
        except OSError:
            pass


def _settled(entity: str, level: float) -> None:
    with _lock:
        s = _seen.get(entity)
        if not s or s["level"] != level:
            return  # changed since; that one has its own timer
    if _ours(entity):
        _later(entity, level)  # look again when that is over
    else:
        _keep(entity, level)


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
