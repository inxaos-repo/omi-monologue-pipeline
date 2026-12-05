"""Local answers for trivial voice questions (time, date, day) -- no agent round-trip."""
from __future__ import annotations

import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo

_LEAD = r"^(?:hey\s+bob[,.!]?\s*)?(?:(?:ok|okay|so|um|uh|bob)[,.]?\s+)*(?:can you tell me\s+|do you know\s+|tell me\s+)?"
_TIME = re.compile(_LEAD + r"(?:what(?:'s| is)?\s+(?:the\s+)?(?:current\s+)?time(?:\s+is\s+it)?(?:\s+(?:now|right now))?"
                   r"|what\s+time\s+(?:is\s+it|it\s+is)(?:\s+(?:now|right now))?|the\s+time)\s*[?.!]*$", re.I)
_DATE = re.compile(_LEAD + r"(?:what(?:'s| is)?\s+(?:the\s+|today's\s+)?date(?:\s+today)?|what\s+date\s+is\s+it(?:\s+today)?"
                   r"|what's\s+today|what\s+is\s+today|today's\s+date)\s*[?.!]*$", re.I)
_DAY = re.compile(_LEAD + r"(?:what\s+day\s+(?:is\s+it|is\s+today|of\s+the\s+week\s+is\s+it)(?:\s+today)?)\s*[?.!]*$", re.I)


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(ZoneInfo(os.environ.get("OMI_TZ", "America/Los_Angeles")))


def _clock(n: datetime) -> str:
    h = n.hour % 12 or 12
    return f"{h}:{n.minute:02d} {'AM' if n.hour < 12 else 'PM'}"


def answer(q: str, now: datetime | None = None) -> str | None:
    if os.environ.get("OMI_TRIVIA_FASTPATH", "1") in ("0", "false", "no"):
        return None
    q = " ".join((q or "").split()).strip()
    if not q or len(q) > 80:
        return None
    n = _now(now)
    if _TIME.match(q):
        return f"It's {_clock(n)}."
    if _DATE.match(q):
        return f"It's {n.strftime('%A, %B')} {n.day}."
    if _DAY.match(q):
        return f"It's {n.strftime('%A')}."
    return None
