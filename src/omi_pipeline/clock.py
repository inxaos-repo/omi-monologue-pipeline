"""How far the phone's clock is ahead of ours. A recording can't arrive before it was sent, so the smallest (arrived - sent) of the last hour shows it.

2026-12-25: 0.7 s ahead, and different every day, from about 1 s ahead to not measurable. Only "ahead" can be proven this way: arriving late may just be a slow
network, and is left alone.
"""
from __future__ import annotations

import threading
import time

WINDOW_S, FEWEST, MOST_S = 3600.0, 3, 5.0
FLIGHT_S = 0.05  # the fastest upload takes about this long, so the clock is that much further ahead
_lock = threading.Lock()
_seen: dict[str, list[tuple[float, float]]] = {}


def sent(device: str | None, sent_s: float | None, arrived_s: float) -> None:
    if not device or not sent_s or abs(arrived_s - sent_s) > 3600:
        return
    with _lock:
        rows = _seen.setdefault(device, [])
        rows.append((arrived_s, arrived_s - sent_s))
        _seen[device] = [r for r in rows if arrived_s - r[0] <= WINDOW_S][-500:]


def ahead(device: str | None, now: float | None = None) -> float:
    """Seconds to take off that device's times. 0 = not ahead, or not known."""
    now = now or time.time()
    with _lock:
        d = [x for t, x in _seen.get(device or "", []) if now - t <= WINDOW_S]
    if len(d) < FEWEST or min(d) >= 0:
        return 0.0
    return min(MOST_S, FLIGHT_S - min(d))


def ours(device: str | None, t: float | None, now: float | None = None) -> float | None:
    return t - ahead(device, now) if t else None


def reset() -> None:  # tests
    with _lock:
        _seen.clear()
