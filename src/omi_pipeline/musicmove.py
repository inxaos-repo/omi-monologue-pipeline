"""Voice 'play in the media room' / 'move the music to <room|group>' (port of ginaz bob-move-music).

Pause Spotify, select the target source, confirm the source took, play, then (loft) set the Onkyo
volume AFTER play because Spotify resets it. Every HA call goes through haact.call (logged, gated).
"""
from __future__ import annotations

import os
import re
import time

SPOTIFY = os.environ.get("OMI_SPOTIFY_ENTITY", "media_player.spotify_damon")
LOFT_RX = "media_player.tx_nr686"
LOFT_VOL = 0.7125

# spoken target -> (Spotify source, post-play volume (entity, level) | None, spoken name)
TARGETS = [
    (r"(?:the )?media ?room(?: speakers)?", "Media Room", None, "the media room"),
    (r"(?:the )?loft|(?:the )?onkyo|upstairs", "Onkyo TX-NR686 ED2853", (LOFT_RX, LOFT_VOL), "the loft"),
    (r"(?:the )?downstairs", "The Downstairs | Music Assistant", None, "downstairs"),
    (r"(?:the )?whole house(?: speakers)?|everywhere|all (?:the )?(?:rooms|speakers)", "Whole House | Music Assistant", None,
     "the whole house"),
    (r"(?:the )?bedroom(?: speakers)?", "Bedroom Speakers | Music Assistant", None, "the bedroom"),
    (r"(?:the )?(?:house and (?:the )?patio|patio)(?: speakers)?", "House and Patio | Music Assistant", None,
     "the house and patio"),
]

_VERB = r"(?:move|switch|send|put|take|shift|transfer)"
# 'my music', 'the song', 'this spotify', 'it', 'this'. Truncated targets ('the down') never prefix-match:
# an ASR-truncated room is ambiguous, so it falls through to the agent rather than acting on a guess.
_MUSIC = r"(?:(?:my|the|this|our) )?(?:music|spotify|song|songs|audio|playback|tunes)|it|this"
_PATTERNS = [
    rf"^{_VERB} (?:{_MUSIC}) (?:over )?(?:to|into|in|on|onto) (?P<t>.+)$",
    rf"^play (?:{_MUSIC}) (?:in|on|to|through) (?P<t>.+)$",
    rf"^play (?:in|on|through) (?P<t>.+)$",
    rf"^(?:start|resume) (?:{_MUSIC}) (?:in|on) (?P<t>.+)$",
]


def _clean(text: str) -> str:
    t = (text or "").lower()
    t = re.sub(r"^\s*(hey|hi|ok|okay)?[\s,]*bob[\s,.!:]*", "", t)
    t = re.sub(r"[^\w\s|]", " ", t)
    t = re.sub(r"\b(please|can you|could you|would you|for me|now|thanks|thank you)\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def target(name: str) -> dict | None:
    n = re.sub(r"\s+(please|speakers?)$", "", name.strip()) if not name.strip().startswith("bedroom") else name.strip()
    for pat, src, vol, spoken in TARGETS:
        if re.fullmatch(pat, n):
            return {"source": src, "volume": vol, "name": spoken}
    return None


_LOOSE = re.compile(r"\b(?:move|put|send|switch|take|play|shift|transfer)\b.*\b(?:music|spotify|song|songs|tunes|it|this)\b"
                    r".*\b(?:to|on|in|into|onto|through)\b", re.I)


def looks_like_move(text: str) -> bool:
    """Loose check for the agent path: a music-move request the fast path couldn't parse."""
    return bool(_LOOSE.search(text or "")) and bool(re.search(r"\b(?:music|spotify|song|songs|tunes)\b|\bit\b|\bthis\b", text or "", re.I))


def target_names() -> list[str]:
    return [t[3] for t in TARGETS]


def classify(text: str) -> dict | None:
    t = _clean(text)
    if not t or len(t.split()) > 12:
        return None
    for p in _PATTERNS:
        m = re.match(p, t)
        if m:
            tg = target(m.group("t"))
            if tg:
                return {"action": "music_move", **tg}
    return None


def enabled() -> bool:
    return os.environ.get("OMI_MUSIC_MOVE", "1").lower() in ("1", "true", "yes", "on")


def plan(cmd: dict, dry: bool = False) -> list[dict]:
    steps = [{"service": "media_player.media_pause", "entity": SPOTIFY, "when": "if playing"},
             {"service": "media_player.select_source", "entity": SPOTIFY, "data": {"source": cmd["source"]}},
             {"check": f"source == {cmd['source']!r}"},
             {"service": "media_player.media_play", "entity": SPOTIFY}]
    if cmd.get("volume"):
        e, v = cmd["volume"]
        steps.append({"service": "media_player.volume_set", "entity": e, "data": {"volume_level": v},
                      "when": "after play (Spotify resets it)"})
    return steps


def _state(get_state, eid: str) -> dict:
    try:
        return get_state(eid) or {}
    except Exception:
        return {}


def _default_get_state(eid: str) -> dict:
    from .media import _ha
    return _ha("GET", f"/api/states/{eid}") or {}


def execute(cmd: dict, *, device=None, turn_id=None, transcript=None, caller=None, get_state=None,
            sleep=time.sleep, waits=(2.0, 3.0, 4.0)) -> dict:
    """-> {handled, ok, spoken, error?}. Never raises."""
    from . import haact
    get_state = get_state or _default_get_state

    def c(svc, eid, data=None):
        return haact.call("media_player", svc, data or {}, entities=[eid], path="fast", device=device,
                          turn_id=turn_id, transcript=transcript, caller=caller)
    try:
        from . import duck
        duck.release_for_volume(device)  # the old room back to its level first; the new one has its own
        s = _state(get_state, SPOTIFY)
        srcs = (s.get("attributes") or {}).get("source_list") or []
        if srcs and cmd["source"] not in srcs:
            return {"handled": True, "ok": False, "spoken": f"Spotify can't see {cmd['name']} right now.",
                    "error": "source not in source_list"}
        if (s.get("attributes") or {}).get("source") == cmd["source"] and s.get("state") == "playing":
            return {"handled": True, "ok": True, "already": True, "spoken": f"Already playing in {cmd['name']}."}
        if s.get("state") == "playing":
            c("media_pause", SPOTIFY)
            sleep(waits[0])
        r = c("select_source", SPOTIFY, {"source": cmd["source"]})
        if not r.get("ok"):
            return {"handled": True, "ok": False, "spoken": "Couldn't reach Spotify.", "error": r.get("error")}
        sleep(waits[1])
        got = (_state(get_state, SPOTIFY).get("attributes") or {}).get("source")
        if got != cmd["source"]:
            return {"handled": True, "ok": False, "spoken": f"Spotify didn't switch to {cmd['name']}.",
                    "error": f"source is {got!r}"}
        c("media_play", SPOTIFY)
        if cmd.get("volume"):
            e, v = cmd["volume"]
            sleep(waits[2])
            c("volume_set", e, {"volume_level": v})
        return {"handled": True, "ok": True, "spoken": f"Music moved to {cmd['name']}.",
                "service": "media_player.select_source", "entities": [SPOTIFY], "source": cmd["source"]}
    except Exception as e:
        return {"handled": True, "ok": False, "spoken": "Couldn't move the music.",
                "error": f"{type(e).__name__}: {e}"[:200]}
