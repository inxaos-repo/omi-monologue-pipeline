"""Who of Bob's speakers talks when. What a microphone hears without "Hey Bob" while another one talks is most likely that one: it is never a request of Damon's.

A room speaker: from "responding" to its end, by Home Assistant. The phone: from fetching a line until its report. The big speakers: aloud.said.
"""
from __future__ import annotations

import threading
import time

KEEP_S, MOST_S = 600.0, 90.0  # an event can get lost: nothing Bob says takes longer
TAIL_S = 0.5  # the sound is still in the room, and in the buffer
_lock = threading.Lock()
_rows: list[dict] = []  # {device, key, from, to: None = still talking}


def starts(device: str, key: str = "", most: float | None = None) -> None:
    now = time.time()
    with _lock:
        _rows[:] = [r for r in _rows if now - r["from"] < KEEP_S]
        _rows.append({"device": device, "key": key, "from": now, "to": now + most if most else None})


def ends(device: str, key: str = "", began: float | None = None) -> None:
    now = time.time()
    with _lock:
        r = next((r for r in reversed(_rows) if r["device"] == device and r["key"] == key), None)
        if r and (r["to"] is None or key):
            r["to"] = now
            r["from"] = max(r["from"], began) if began else r["from"]


def _all(now: float) -> list[tuple[str, float, float]]:
    from . import aloud
    with _lock:
        out = [(r["device"], r["from"], r["to"] or min(now, r["from"] + MOST_S)) for r in _rows]
    return out + [("the big speakers", x["t0"], x["end"] or min(now, x["t0"] + MOST_S)) for x in list(aloud.said)]


def over(device: str, a: float, b: float) -> float:
    """How many seconds between a and b another device was talking."""
    return max([0.0, *(min(b, t + TAIL_S) - max(a, f) for d, f, t in _all(time.time()) if d != device)])


def reset() -> None:
    with _lock:
        _rows.clear()
