"""Long text for Higgs: it stops at about 30.8 s of audio per request and says nothing about it, so an answer of more than some 500 characters could
lose its ending (533 characters: 31.2 s). Text is rendered in parts well below that, one after the other, and joined.

parts() and Edges are the same in the Wyoming bridge of the room speakers (ix-stack, wyoming-higgs-bridge/tts_parts.py)."""
from __future__ import annotations

import array
import re
import sys

LIMIT = 380  # characters as spoken; no words were lost up to 453
RATE = 24000
HOLD = RATE // 50 * 2       # 20 ms held back, to be faded when another part follows
FADE = RATE // 125          # 8 ms
_ABBR = r"(?<!\bMr)(?<!\bMrs)(?<!\bMs)(?<!\bDr)(?<!\bSt)(?<!\bJr)(?<!\bSr)(?<!\bvs)(?<!\bNo)(?<!\be\.g)(?<!\bi\.e)(?<!\b[A-Z])"
_END = re.compile(rf"(?:[!?\u2026]|{_ABBR}\.)+[\"'\u201d\u2019)\]*_]*\s+")
_COMMA = re.compile(r"[,;:\u2014\u2013][\"'\u201d\u2019)\]*_]*\s+")


def weight(s: str) -> int:
    """How long it is when said: "1,234" and "$5" take more time than their characters."""
    return len(s) + 6 * sum(c.isdigit() or c in "$%&@#=+/\u20ac\u00a3\u00b0" for c in s) + 2 * sum(len(w) for w in re.findall(r"\b[A-Z]{2,5}\b", s))


def _fit(s: str, limit: int) -> int:
    """How many characters of s stay within the limit."""
    n = min(len(s), limit)
    while n > 1 and weight(s[:n]) > limit:
        n = max(1, n * limit // max(weight(s[:n]), limit + 1))
    return n


def _pieces(s: str, limit: int) -> list[str]:
    """One sentence, cut where a breath fits: after a comma, else between words, else (no space at all) anywhere."""
    out = []
    while weight(s) > limit:
        n = _fit(s, limit)
        room = s[:n + 1]
        cut = max((m.end() for m in _COMMA.finditer(room) if m.end() >= n * 2 // 5), default=0) or room.rfind(" ") + 1 or n
        out.append(s[:cut].strip())
        s = s[cut:].strip()
    return [x for x in [*out, s] if x]


def parts(text: str, limit: int = LIMIT) -> list[str]:
    """The text in order and complete, in parts of whole sentences where possible."""
    text = " ".join((text or "").split())
    if weight(text) <= limit:
        return [text] if text else []
    at, sents = 0, []
    for m in _END.finditer(text):
        sents.append(text[at:m.end()].strip())
        at = m.end()
    sents.append(text[at:].strip())
    out: list[list[str]] = []
    for p in (p for s in sents if s for p in _pieces(s, limit)):
        if out and weight(" ".join([*out[-1], p])) <= limit:
            out[-1].append(p)
        else:
            out.append([p])
    if len(out) > 1 and weight(" ".join(out[-1])) < 60 and len(out[-2]) > 1:  # Higgs tends to make things up around a very short text
        out[-1].insert(0, out[-2].pop())
    return [" ".join(x) for x in out]


def pause_ms(part: str) -> int:
    """Between this part and the next. Higgs ends right after the last word."""
    return 120 if re.search(r"[.!?\u2026][\"'\u201d\u2019)\]*_]*$", part) else 40


def _fade(pcm: bytes, down: bool) -> bytes:
    a = array.array("h", pcm)
    if sys.byteorder == "big":
        a.byteswap()
    n = min(FADE, len(a))
    for i in range(n):
        j = len(a) - 1 - i if down else i
        a[j] = a[j] * i // n
    if sys.byteorder == "big":
        a.byteswap()
    return a.tobytes()


class Edges:
    """PCM of one part after the other. A part ends in the middle of a wave (-700 of 32768), which clicks when something follows: so the last
    20 ms wait until it is known whether something does. The first and the last edge stay as they were rendered."""

    def __init__(self):
        self._tail, self._new, self.total = b"", False, 0

    def feed(self, b: bytes) -> bytes:
        self.total += len(b)
        b = self._tail + b
        if self._new:
            if len(b) < FADE * 2 + HOLD:
                self._tail = b
                return b""
            b, self._new = _fade(b[:FADE * 2], False) + b[FADE * 2:], False
        n = max(0, len(b) - HOLD) & ~1
        self._tail = b[n:]
        return b[:n]

    def join(self, pause: int) -> bytes:
        """This part is over and another one follows."""
        b, self._tail = self._tail[:len(self._tail) & ~1], b""
        if self._new:
            b = _fade(b, False)
        self._new, self.total = True, 0
        return _fade(b, True) + bytes(RATE * pause // 1000 * 2)

    def end(self) -> bytes:
        b, self._tail = self._tail, b""
        return _fade(b[:len(b) & ~1], False) if self._new else b
