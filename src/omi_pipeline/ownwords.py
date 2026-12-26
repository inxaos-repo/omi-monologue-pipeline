"""What a microphone hears while Bob speaks from another speaker is compared with what he is saying. His words are taken out, wherever in his text they are; what is
left is Damon's. 2026-12-25 21:09:57: "Lead by Example, $35.99" out of a list of prices came back as "Read by example, 35." from the PineVoice and "Lead by Example, 35."
from the phone, and was answered as a question.

Only words from the time in which he could be heard, only passages (a word or two in common prove nothing), and a command the server knows is always Damon's:
Bob asks "Shall I skip this song?", and "Skip this song." is the answer. So is a sentence of his that leads into Bob's words: "Order Lead by Example."

A recording that began after the clip was over holds no echo, so nothing is taken out of it, also when he repeats Bob word for word. "Over" is what the player says, and
that is late, not early: the call came back 1.0 s after Music Assistant had put its own level back (5 of 5 answers on 2026-12-25). Word times don't exist, so an exact repeat in
a recording that began during the clip can't be told from an echo. Whatever is taken out is written down with the reason: own-words-*.jsonl next to the turns."""
from __future__ import annotations

import difflib
import json
import re
import time

LEAD_S = 2.5  # the receiver begins about 3 s after the clip was sent
SMALL_S = 5.0  # a room speaker's own voice: only its beginning is known, so its end is a guess, on the safe side for the echo
_WAKE = {"bob"}
_HIS = re.compile(r"^\W*(?:yes|yeah|yep|no|nope|okay|ok|actually|sure|please)\b\W*$", re.I)
_YOU = {"i", "me", "my", "you", "your"}
_STOP = re.compile(r"^\W*(?:no\W+)?(?:stop|wait|never\s?mind|cancel|quiet|be quiet|enough)\b", re.I)


def known(text: str) -> bool:
    """A command the server carries out itself."""
    from . import haact, media, musicmove
    return any(m.enabled() and m.classify(text) for m in (musicmove, media, haact))


def _tokens(text: str) -> list[tuple[str, int]]:
    """(word, which word of the text it comes from). "$35.99" is two of them, like "thirty five ninety nine" for the ear."""
    from .playback import words
    return [(t, i) for i, w in enumerate(text.split()) for t in words(re.sub(r"(?<=\d),(?=\d{3})", "", w))]


def _like(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if a.isdigit() and b.isdigit():
        return 0.8 if len(a) > 2 and a.startswith(b) or len(b) > 2 and b.startswith(a) else -0.6  # 3599 for 35 99
    if len(a) > 3 and len(b) > 3 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.7:
        return 0.7  # read, lead
    return -0.6


def _passage(h: list[str], s: list[str]) -> tuple[int, int, int, bool] | None:
    """The best common passage: (from, to) in h, how many words fit, and whether it is all of h. Smith-Waterman."""
    best, at = 0.0, None
    row = [(0.0, 0, 0)] * (len(s) + 1)  # score, where it began in h, words that fit
    for i, a in enumerate(h, 1):
        new = [(0.0, i, 0)]
        for j, b in enumerate(s, 1):
            x = _like(a, b)
            c = [(0.0, i, 0), (row[j - 1][0] + x, row[j - 1][1] if row[j - 1][0] > 0 else i - 1, row[j - 1][2] + (x > 0)), (row[j][0] - 0.6, row[j][1], row[j][2]), (new[j - 1][0] - 0.6, new[j - 1][1], new[j - 1][2])]
            m = max(c, key=lambda y: y[0])
            new.append(m)
            if m[0] > best:
                best, at = m[0], (m[1], i, m[2])
        row = new
    if not at:
        return None
    a, b, n = at
    ss = set(s)
    if any((t.isdigit() or t in _YOU) and not any(_like(t, x) > 0 for x in ss) for t in h[a:b]):
        return None  # another number, or "remind me" for "I can remind you": that is his answer, not an echo
    whole = b - a >= len(h) - 1 and len(h) >= 2
    return (a, b, n, whole) if n / max(1, b - a) >= 0.7 and (n >= 4 or whole and n >= 3) else None


def rest(text: str, lines: list[str]) -> str:
    """The text without the passages that are in one of these lines."""
    text = " ".join((text or "").split())
    if not text or not lines or known(text):
        return text
    words, tok = text.split(), _tokens(text)
    gone: set[int] = set()
    said = [[t for t, _ in _tokens(x)] for x in lines]

    def look(a: int, b: int) -> None:
        if b - a < 2:
            return
        h = [t for t, _ in tok[a:b]]
        # his sentence can lead into Bob's words ("Order Lead by Example."): then all of it is his
        found = [p for s in said if (p := _passage(h, s)) and (p[0] == 0 or words[tok[a + p[0] - 1][1]][-1] in ".,;:!?-\u2026")]
        if not found:
            return
        x, y, _, _ = max(found, key=lambda p: p[2])
        gone.update(range(a + x, a + y))
        look(a, a + x)
        look(a + y, b)
    begin = 0
    for i, (t, _) in enumerate(tok):  # "hey Bob" is never his: what is before and after it is looked at on its own
        if t in _WAKE:
            look(begin, max(begin, i - 1))
            begin = i + 1
    look(begin, len(tok))
    if not gone:
        return text
    left = [w for i, w in enumerate(words) if not (ks := [k for k, (_, j) in enumerate(tok) if j == i]) or not all(k in gone for k in ks)]
    out = " ".join(left).strip(" ,;:-")
    if text.endswith("?") and len(out.split()) < 2 or _HIS.match(out) and text.startswith(out.split()[0]) or re.match(r"please\W*$", out, re.I):
        return text  # "Rain later tonight?"; "No, the meeting is at three": all of it is his
    return out if re.search(r"\w", out) else ""


def _lines(device: str | None, since: float, until: float) -> list[str]:
    from . import aloud, room
    with aloud._lock:
        big = [(x["text"], x["t0"] + LEAD_S, x["end"] or time.time()) for x in aloud.said]
    small = [(x["text"], x["at"], x["at"] + SMALL_S + len(x["text"]) / 11) for x in list(getattr(room, "_aloud", ())) if x["device"] != device]
    return [t for t, a, b in big + small if a <= until and b >= since]


def heard(device: str | None, text: str, since: float, until: float) -> str:
    """What `device` heard between these times, without Bob."""
    ls = _lines(device, since, until)
    his = rest(text, ls) if ls else text
    if his != " ".join((text or "").split()):
        note(device, text, his, since, until)
    return his


def own_line(device: str, text: str, since: float, until: float) -> str:
    """The text without what this very speaker was saying when he called it: its microphone hears its own line. Only what it said on its own, and only while that
    could be heard; an answer to a question of Bob's isn't looked at here, that microphone opens after the line."""
    from . import room
    quiet = room._answered.get(device, 0)  # when it was seen to stop talking: after that it can't hear itself, and "Open the garage." right after "Shall I open the garage?" is his

    def ends(x: dict) -> float:
        return quiet + 0.5 if quiet > x["at"] else x["at"] + SMALL_S + len(x["text"]) / 11
    ls = [x["text"] for x in list(room._aloud) if x["device"] == device and x["at"] <= until and ends(x) >= since]
    his = rest(text, ls) if ls else text
    return his if his == text or enough(his) else ""


def fast_by(pieces: list[dict]) -> float:
    """How far a phone's clock is ahead, at least: a piece can't arrive before it ends. 0.7 s on 2026-12-25."""
    return max([0.0, *(min(p["end"] - p["received_at"], 5.0) for p in pieces if p.get("received_at"))])


_noted: dict[tuple, float] = {}


def note(device: str | None, text: str, his: str, since: float, until: float, why: str = "Bob was saying it") -> None:
    """Nothing disappears without a trace. The same recording is looked at again and again: written once."""
    from . import guests, turns
    k = (device, text, his, round(since))
    now = time.time()
    if k in _noted:
        return
    for old in [x for x, t in _noted.items() if now - t > 3600]:
        _noted.pop(old, None)
    _noted[k] = now
    try:
        d = turns._dir()
        d.mkdir(parents=True, exist_ok=True)
        rec = {"ts": round(now, 2), "speaker": device, "from": round(since, 2), "to": round(until, 2), "reason": why, "all": not his}
        with (d / f"own-words-{time.strftime('%Y-%m-%d')}.jsonl").open("a") as f:
            f.write(json.dumps(rec if guests.on() else {**rec, "heard": text, "his": his}) + "\n")  # with guests: that it happened, not what was said
        for p in d.glob("own-words-*.jsonl"):
            if now - p.stat().st_mtime > 14 * 86400:
                p.unlink(missing_ok=True)
    except OSError as e:
        print(f"[own-words] not written: {e}", flush=True)


def audible(now: float | None = None, after: float = 0.0) -> bool:
    """The big speakers are saying something, or did until `after` seconds ago."""
    from . import aloud
    now = now or time.time()
    with aloud._lock:
        return any(x["t0"] <= now and (x["end"] is None or now <= x["end"] + after) and now - x["t0"] < 180 for x in aloud.said)


def enough(his: str) -> bool:
    """What is left on a room speaker is a request of his. "I actually": he has only begun, and this speaker's recording is over."""
    return bool(his) and (len(his.split()) >= 4 or len(his.split()) >= 2 and bool(re.search(r"(?<!\.)[.!]$", his)) or known(his) or his.rstrip().endswith("?") or bool(_STOP.match(his)))
