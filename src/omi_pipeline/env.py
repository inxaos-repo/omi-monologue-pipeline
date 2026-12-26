"""Numbers from the settings. A bad or empty value must not cost him the answer: the default counts, and that is said once in the log."""
from __future__ import annotations

import math
import os

_told: set[tuple] = set()


def number(value, default: float, name: str) -> float:
    try:
        if isinstance(value, bool):
            raise ValueError
        v = float(value)
        if math.isfinite(v):
            return v
    except (TypeError, ValueError):
        pass
    if (k := (name, repr(value)[:40])) not in _told:
        _told.add(k)
        print(f"[omi-settings] {name} is {k[1]}, not a number: {'left out' if math.isnan(default) else f'{default:g} is used'}", flush=True)
    return default


def num(name: str, default: float | str) -> float:
    v = os.environ.get(name)
    return float(default) if v is None else number(v, float(default), name)
