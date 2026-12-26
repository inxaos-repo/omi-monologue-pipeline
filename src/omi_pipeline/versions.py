"""Two devices heard one sentence, and one of them only a piece of it. The fuller one counts, or what it adds: the room, the amount.

2026-12-25 15:03: "resume." on the phone started the Loft, while the living room had "Zoom light music on the downstairs." A real contradiction is another case:
there the version of the one he wears is right (ledger.difference, responder._two_versions).
"""
from __future__ import annotations

import re

# "pause my music" and "pause" do the same: nothing that can follow is worth waiting for
COMPLETE = {"pause", "stop", "next", "previous", "mute", "unmute"}
_RELATIVE = {"volume_up", "volume_down", "volume_by"}  # done twice is wrong: never completed afterwards
_MUSIC = re.compile(r"\b(?:music|songs?|tracks?|album|playlist|spotify|tunes?)\b", re.I)


def quick(text: str) -> tuple[str, dict] | None:
    """The command the server carries out itself for this text, without an agent."""
    from . import haact, media, musicmove
    for kind, m in (("music_move", musicmove), ("media", media), ("ha", haact)):
        if m.enabled() and (c := m.classify(text)):
            return kind, c
    return None


def complete(text: str) -> bool:
    q = quick(text)
    return bool(q and q[0] == "media" and q[1]["cmd"] in COMPLETE)


_INCOMPLETE = re.compile(r"^\W*(?:please\W+)?(?:(?:set|start|make|create|add)(?: me)?(?: an?| the| another)? (?:timer|alarm|reminder|event|note)|remind me|play|call|text|show me|move my music|set the volume)\W*$", re.I)


_STRAY = re.compile(r"^\W*(?:oh |uh |um )?(?:yes|no|yeah|yep|nope|sure)\W*$", re.I)  # asked for by nothing: "Yes!" was "skip" (2026-12-25 19:55)


def did_nothing(text: str) -> bool:
    """A scrap of talk, or a piece that nobody can carry out: "That was it.", "Set a timer", "Could you pull up the..."."""
    from . import ledger, responder, room
    return not quick(text) and (bool(_STRAY.match(text)) or ledger.noise(text) or room.doubtful(text) or responder.dangling(text) or bool(_INCOMPLETE.match(text)))


def request(text: str) -> bool:
    """Something that asks for an action or an answer."""
    from . import ledger, room
    return bool(quick(text) or room._DO.match(text) or ledger._QUESTION.search(text) or room._asks(text)) and not did_nothing(text)


def after_first(text: str, first: str) -> str | None:
    """"Skip this and turn on the fan" when another device has already carried out "Skip this": what is left to do."""
    from . import ledger
    m = re.search(r"[\s,.;]+(?:and|then)(?:\s+then)?\s+", text, re.I)
    return text[m.end():].strip() or None if m and ledger.similar(text[: m.start()], first) else None


def room_in(text: str) -> str | None:
    from . import musicmove
    low = f" {re.sub(r'[^a-z ]+', ' ', text.lower())} "
    names = sorted((n for n in musicmove.target_names()), key=len, reverse=True)
    return next((n for n in names if f" {n.removeprefix('the ')} " in low), None)


def detail(text: str) -> bool:
    """Words that say where or what, after "resume" or "turn off the light"."""
    return bool(_MUSIC.search(text) or room_in(text))


def whole(short: str, long: str) -> str | None:
    """`short` is a command and `long` has more of the same sentence: the command to carry out. A room in a garbled text only completes a command that the
    other device did understand; alone it does nothing."""
    from . import ledger
    a, b = quick(short), quick(long)
    if not a or len(long.split()) <= len(short.split()) or a == b:
        return None
    if a[0] == "media" and a[1]["cmd"] in COMPLETE | _RELATIVE or a[0] == "music_move":
        return None
    said, more = ledger._content(short), ledger._content(long)
    bare = a == ("media", {"cmd": "play"}) and len(ledger.norm(short).split()) <= 2
    if b and not (b[0] == "media" and b[1]["cmd"] in _RELATIVE) and ledger.difference(short, long) not in ("opposite", "number") and (said <= more or bare):
        return long
    if bare and (name := room_in(long)):
        t = f"Resume my music in {name}."
        return t if (quick(t) or ("",))[0] == "music_move" else None
    return None
