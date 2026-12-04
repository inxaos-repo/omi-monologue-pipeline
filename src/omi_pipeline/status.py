"""Quick spoken status answers that skip the voice agent (read-only, never actuates anything).

  "what's playing" / "how's my spotify" / "is spotify playing"  -> Spotify state + track
  "is the media room tv on" / "is the office light on"          -> that entity's state
Unknown or ambiguous targets return None so the question falls through to the agent.
"""
from __future__ import annotations

import difflib
import os
import re

_F = r"(?:hey |ok |okay )?(?:bob[, ]*)?(?:please )?"
_SPOTIFY = re.compile(_F + r"(?:what'?s|what is) (?:playing|this song|this track|on spotify)(?: right now| now)?"
                      r"|(?:how'?s|how is|what'?s|what is|is) (?:my |the )?spotify(?: doing| playing| on| going)?(?: right now| now)?"
                      r"|what (?:song|track) is (?:this|playing)")
_IS = re.compile(_F + r"(?:is|are) (?:the |my )?(?P<t>[a-z0-9' ]{2,40}?) (?P<w>on|off|playing|still on|still playing)")
_DOMAINS = ("media_player.", "light.", "switch.", "fan.")


def enabled() -> bool:
    return os.environ.get("OMI_STATUS_FASTPATH", "1").lower() in ("1", "true", "yes", "on")


def _norm(q: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]", " ", (q or "").lower())).strip()


def classify(q: str) -> dict | None:
    n = _norm(q)
    if not n or len(n.split()) > 10:
        return None
    if _SPOTIFY.fullmatch(n):
        return {"kind": "spotify"}
    m = _IS.fullmatch(n)
    if m:
        t = m.group("t").strip()
        if "spotify" in t or t in ("music", "the music", "it", "that", "this"):
            return {"kind": "spotify"}
        return {"kind": "entity", "target": t}
    return None


def _pick(target: str, st: list[dict]) -> dict | None:
    scored = []
    for s in st:
        eid = s.get("entity_id", "")
        if not eid.startswith(_DOMAINS):
            continue
        names = {eid.split(".", 1)[1].replace("_", " "),
                 _norm(str((s.get("attributes") or {}).get("friendly_name") or ""))}
        best = max(difflib.SequenceMatcher(None, target, x).ratio() for x in names if x)
        scored.append((best, eid, s))
    scored.sort(key=lambda x: -x[0])
    if not scored or scored[0][0] < 0.8 or (len(scored) > 1 and scored[0][0] - scored[1][0] < 0.08):
        return None  # weak or ambiguous: let the agent answer
    return scored[0][2]


def answer(cmd: dict, st: list[dict] | None = None) -> str | None:
    """-> one short sentence, or None to fall through to the agent. Never raises."""
    try:
        if cmd["kind"] == "spotify":
            from . import media
            state, track = media.now_playing(media.PREFERRED)
            if state is None:
                return None
            if state == "playing":
                return f"Spotify is playing {track}." if track else "Spotify is playing."
            if state == "paused":
                return f"Spotify is paused{' on ' + track if track else ''}."
            return "Spotify isn't playing anything."
        if st is None:
            from . import haact
            st = haact.states()
        s = _pick(cmd["target"], st)
        if not s:
            return None
        name = (s.get("attributes") or {}).get("friendly_name") or s["entity_id"].split(".", 1)[1].replace("_", " ")
        state = s.get("state")
        if state in ("unavailable", "unknown", None):
            return f"I can't reach the {name} right now."
        if s["entity_id"].startswith("media_player."):
            word = {"off": "off", "standby": "off", "idle": "on but idle", "playing": "on and playing",
                    "paused": "on and paused", "on": "on"}.get(state, state)
            return f"The {name} is {word}."
        return f"The {name} is {state}."
    except Exception:
        return None
