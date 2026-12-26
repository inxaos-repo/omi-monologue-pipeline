"""Lines like "I sent that, but the player hasn't answered yet." are true only for a moment (Damon, 2026-12-26 13:13: said over the music that had started 0.34 s after it was decided).
Whoever says or writes such a line asks here first, right before it goes out: if it has happened by then, the normal answer goes out instead."""
from __future__ import annotations

import threading
import time

KEEP_S = 180.0
_lock = threading.Lock()
_lines: dict[str, dict] = {}  # line -> {t, happened, say}; the last one counts


def line(text: str, happened, say: str) -> str:
    """Note it, and ask at once. happened() -> bool; say = the normal answer."""
    with _lock:
        _lines[text] = {"t": time.time(), "happened": happened, "say": say}
    return now(text)


def now(text: str) -> str:
    """What is true now. Also for a line inside a longer text, as in Telegram."""
    with _lock:
        ls = [(k, x) for k, x in _lines.items() if k in (text or "") and time.time() - x["t"] <= KEEP_S]
    for k, x in ls:
        try:
            if x["happened"]():
                text = text.replace(k, x["say"])
        except Exception:  # noqa: BLE001 - it can't be seen: the line stays
            pass
    return text


def reset() -> None:  # tests
    _lines.clear()
