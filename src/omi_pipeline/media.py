"""Voice media transport control: "Hey Bob, skip" acts on the playing HA media_player directly.

The one narrow write path from voice (boss-approved 2026-11-30); everything else stays read-only.
Before a Hey Bob question goes to the answer backend, responder.handle() calls classify(). A match
is executed against Home Assistant REST (OMI_HASS_URL / OMI_HASS_TOKEN) and a short confirmation is
spoken. No match (or anything ambiguous / question-like) falls through to the normal backend.

Chosen path: direct HA REST from the pipeline. The gateway "voice" agent is read-only with no HA
tool, and an LLM round-trip would be slow for "skip"; direct REST is fast and narrowly scoped to
media_player transport services.

Off with OMI_MEDIA_CONTROL=0 (default on; also inert when OMI_HASS_URL/TOKEN are unset).
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from datetime import datetime
from pathlib import Path

from . import env

PREFERRED = "media_player.spotify_damon"

_FILLER = (r"(?:please|ok(?:ay)?|hey|yo|bob|can you|could you|would you|will you|just|now|and|go ahead and"
           r"|thanks|thank you)")
_OBJ = (r"(?:the|this|that|it|a|one|music|song|track|tune|spotify|playback|audio|sound|volume|"
        r"some|me|please|for me|now|again|back|thanks|thank you|current|player|my|your|our|on|in|to|speaker|speakers|sonos|tv|phone|youtube|radio|podcast|"
        r"playlist|album|stuff|whatever|tunes|songs|for a sec|for a second|a sec|a second|real quick)")
# Each command is the transport verb plus only filler/object words, nothing else -> tight match.
_COMMANDS: list[tuple[str, re.Pattern]] = [
    ("next", re.compile(r"^(?:skip|skipping|skip next|skip next (?:song|track|one)|next|next (?:song|track|one)|skip ahead|skip forward)$")),
    ("previous", re.compile(r"^(?:previous|prev|previous (?:song|track|one)|last (?:song|track)|go back"
                            r"|back(?: up)?|rewind|play (?:the )?previous|play (?:the )?last song)$")),
    ("pause", re.compile(r"^(?:pause|hold)$")),
    ("play", re.compile(r"^(?:play|resume|unpause|continue|keep playing|start (?:the )?music|play music)$")),
    ("stop", re.compile(r"^stop(?: playing| playback)?$")),
    ("unmute", re.compile(r"^unmute$")),
    ("mute", re.compile(r"^(?:mute|silence|shush)$")),
    ("volume_up", re.compile(r"^(?:turn up|louder|volume up|crank up|raise|increase volume)$")),
    ("volume_down", re.compile(r"^(?:turn down|quieter|softer|volume down|lower|decrease volume)$")),
]
_QUESTION = re.compile(r"^(?:what|whats|when|where|who|why|how|is|are|was|were|do|does|did|which|tell|"
                       r"should|explain)\b")
_NUM_WORDS = {"zero": 0, "ten": 10, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
              "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "a hundred": 100,
              "one hundred": 100, "max": 100, "full": 100, "half": 50}
_VOL_RE = re.compile(r"^(?:set (?:the )?)?volume (?:to |at )?(\d{1,3}|[a-z ]+?)(?: percent| %|%)?$"
                     r"|^(?:turn it|set it|put it) (?:to )?(\d{1,3}|[a-z ]+?)(?: percent|%)?$")

SERVICES = {
    "next": ("media_next_track", {}), "previous": ("media_previous_track", {}),
    "pause": ("media_pause", {}), "play": ("media_play", {}), "stop": ("media_stop", {}),
    "mute": ("volume_mute", {"is_volume_muted": True}), "unmute": ("volume_mute", {"is_volume_muted": False}),
}
VOLUME = ("volume_up", "volume_down", "volume_set", "volume_by", "mute", "unmute")
SPOKEN = {"next": "Skipped.", "previous": "Going back.", "pause": "Paused.", "play": "Playing.",
          "stop": "Stopped.", "mute": "Muted.", "unmute": "Unmuted."}


def enabled() -> bool:
    return os.environ.get("OMI_MEDIA_CONTROL", "1").lower() in ("1", "true", "yes", "on")


def _norm(text: str) -> str:
    t = (text or "").lower().replace("’", "'")
    t = re.sub(r"[^a-z0-9%' ]+", " ", t)
    t = " ".join(t.split())
    t = re.sub(r"^(?:hey |hi |okay |ok )?bob\b ?", "", t)
    return t


def _strip(t: str) -> str:
    """Drop filler around the verb ('can you skip this song please' -> 'skip')."""
    prev = None
    while prev != t:
        prev = t
        t = re.sub(rf"^{_FILLER}\b ?", "", t).strip()
        t = re.sub(rf" ?\b{_FILLER}$", "", t).strip()
    words = t.split()
    # remove object/filler words except where they are part of a command phrase
    keep = {"song", "track", "one", "back", "music", "volume", "playing", "playback", "last"}
    core = [w for w in words if not re.fullmatch(_OBJ, w) or w in keep]
    t = " ".join(core)
    t = re.sub(r"\b(?:song|track|one|music)\b(?= (?:song|track|one|music)\b)", "", t)  # 'this song track'
    t = re.sub(r"^(skip|pause|stop|mute|unmute|resume|play) (?:song|track|music|playback)$", r"\1", t)
    t = re.sub(r"^go back (?:song|track|one)$", "go back", t)
    t = re.sub(r"^turn (up|down) (?:music|volume)$", r"turn \1", t)
    t = re.sub(r"^turn (?:music|volume) (up|down)$", r"turn \1", t)
    t = re.sub(r"^(?:music|volume) (up|down)$", r"volume \1", t)
    t = re.sub(r"^back (?:song|track|one)$", "back", t)
    t = re.sub(r"^(?:louder|quieter|softer)(?: (?:music|volume))?$", lambda m: m.group(0).split()[0], t)
    t = re.sub(r"^(?:raise|lower) (?:volume|music)$", lambda m: m.group(0).split()[0], t)
    return " ".join(t.split())


def _num(s: str) -> int | None:
    s = s.strip()
    if s.isdigit():
        n = int(s)
    else:
        parts = s.replace("-", " ").split()
        if s in _NUM_WORDS:
            n = _NUM_WORDS[s]
        elif len(parts) == 2 and parts[0] in _NUM_WORDS and parts[1] in (
                "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"):
            n = _NUM_WORDS[parts[0]] + ["one", "two", "three", "four", "five", "six", "seven", "eight",
                                        "nine"].index(parts[1]) + 1
        else:
            return None
    return n if 0 <= n <= 100 else None


# --- louder or quieter by a number: "increase the loft receiver volume by 10", "turn it up 10 steps", "another 10"
_ONES = {w: i for i, w in enumerate(("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
                                     "seventeen eighteen nineteen").split(), 1)}
_N = r"(?P<n>\d{1,3}|(?:twenty|thirty|forty|fifty)(?: (?:one|two|three|four|five|six|seven|eight|nine))?|" + "|".join(sorted(_ONES, key=len, reverse=True)) + r")"
_UNIT = r"(?: ?(?P<u>%|percent|per cent|steps?|notch(?:es)?|points?|clicks?|ticks?))?"
_UP = r"(?:increase|raise|boost|bump(?: up)?|crank(?: up)?|turn up|push up|bring up)"
_DOWN = r"(?:decrease|reduce|lower|drop|turn down|bring down)"
_BY = [(1, re.compile(rf"^{_UP} (?P<o>.+?)(?: by)? {_N}{_UNIT}$")), (-1, re.compile(rf"^{_DOWN} (?P<o>.+?)(?: by)? {_N}{_UNIT}$")),
       (1, re.compile(rf"^(?:(?:turn|bump|crank|bring|push) )?(?P<o>.+?) up(?: by)? {_N}{_UNIT}$")),
       (-1, re.compile(rf"^(?:(?:turn|bring|take) )?(?P<o>.+?) down(?: by)? {_N}{_UNIT}$")),
       (1, re.compile(rf"^(?:make )?(?P<o>it|the music|the volume) {_N}{_UNIT} (?:louder|higher)$")),
       (-1, re.compile(rf"^(?:make )?(?P<o>it|the music|the volume) {_N}{_UNIT} (?:quieter|softer|lower)$"))]
_TO = re.compile(rf"^(?:set|put|turn|bring|raise|lower|increase|decrease|reduce) (?P<o>.+?)(?: up| down)? (?:to|at) {_N}{_UNIT}$")
_AGAIN = re.compile(rf"^(?:another {_N}{_UNIT}|{_N.replace('?P<n>', '?P<n2>')}{_UNIT.replace('?P<u>', '?P<u2>')} more)(?: (?P<d>up|down|louder|quieter))?$")
AMOUNT = re.compile(rf"^(?:by\b|(?:another )?{_N}\b)")  # "turn it up" ... "by 10": the number belongs to it
AGAIN_S = 120
_last_by: dict = {}  # the last louder/quieter by voice: {dir, unit, target, device, t}


def _place(o: str) -> str | None:
    """What is to be louder: "" = what plays, a receiver's entity id, None = something else ("the heat", "the kitchen lights")."""
    from . import musicmove
    if not re.search(r"\b(?:volume|music|sound|audio|song|spotify|receiver)\b|^(?:it|that|this)$", o):
        return None
    o = " ".join(re.sub(r"\b(?:volume|music|sound|audio|song|spotify|it|that|this|my|the|of|on|in|for|level)\b", " ", o).split())
    if not o:
        return ""
    known = _loud()[1]
    rx = ((musicmove.target(o) or {}).get("volume") or [None])[0]
    return rx if rx in known else next(iter(known)) if o == "receiver" and len(known) == 1 else None


def _by(t: str) -> dict | None:
    if len(t.split()) > 14 or re.search(r"\bto\b", t):  # "to 50" is a level, not a step
        return None
    if m := _AGAIN.match(t):
        if not _last_by or time.time() - _last_by["t"] > AGAIN_S:
            return None  # another ten of what? not for here
        d = {"up": 1, "louder": 1, "down": -1, "quieter": -1}.get(m["d"], _last_by["dir"])
        n, u, place = m["n"] or m["n2"], m["u"] or m["u2"], _last_by["target"]
        extra = {"again": True, "unit": _last_by["unit"]} if not u else {"again": True}
    else:
        d, m = next(((d, m) for d, rx in _BY if (m := rx.match(t))), (0, None))
        if not m or (place := _place(m["o"])) is None:
            return None
        n, u, extra = m["n"], m["u"], {}
    n = _ONES.get(n) or _num(n)
    if not n:
        return None
    unit = "percent" if u in ("%", "percent", "per cent") else "step"
    return {"cmd": "volume_by", "by": d * n, "unit": unit, "target": place, **extra}


def classify(text: str) -> dict | None:
    """-> {"cmd": ..., ["level": 0-100]} or None (fall through to the answer backend)."""
    t = by = _norm(text)
    if t and not _QUESTION.match(t):
        prev = None
        while prev != by:
            prev, by = by, re.sub(rf" ?\b{_FILLER}$", "", re.sub(rf"^{_FILLER}\b ?", "", by)).strip()
        if by and not _QUESTION.match(by) and (c := _by(by)):
            return c
    if not t or len(t.split()) > 9 or _QUESTION.match(t):
        return None
    t = re.sub(rf"^{_FILLER}\b ?", "", t)
    t = re.sub(r"^(?:please |can you |could you |just )+", "", t).strip()
    if _QUESTION.match(t):
        return None
    m = _VOL_RE.match(re.sub(r" ?(?:please|thanks)$", "", t))
    if m:
        n = _num(m.group(1) or m.group(2) or "")
        if n is not None:  # a bare number is on the player's own scale; "half" and "max" are not
            return {"cmd": "volume_set", "level": n, **({"percent": True} if re.search(r"%|percent|per cent|half|max|full", t) else {})}
    if (m := _TO.match(by)) and (place := _place(m["o"])) is not None and (n := _ONES.get(m["n"]) or _num(m["n"])) is not None:
        return {"cmd": "volume_set", "level": n, **({"percent": True} if m["u"] in ("%", "percent", "per cent") else {}), **({"target": place} if place else {})}
    core = _strip(t)
    # 'turn it up' -> 'turn up' after object strip; 'turn the music down' likewise
    # 2nd pass: drop every object/app/device word too ('pause the music' -> 'pause')
    bare = " ".join(w for w in core.split() if (w == "back" or not re.fullmatch(_OBJ, w))
                    and w not in ("song", "track", "music", "playback", "playing"))
    for cand in dict.fromkeys((core, bare)):
        for cmd, rx in _COMMANDS:
            if cand and rx.match(cand):
                return {"cmd": cmd}
    return None


# ---------------------------------------------------------------- Home Assistant
def _ha(method: str, path: str, body: dict | None = None, timeout: float | None = None):
    url = os.environ["OMI_HASS_URL"].rstrip("/") + path
    req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None,
                                 {"Authorization": f"Bearer {os.environ['OMI_HASS_TOKEN']}",
                                  "Content-Type": "application/json"}, method=method)
    with urllib.request.urlopen(req, timeout=timeout or env.num("OMI_HASS_TIMEOUT_S", "5")) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


def _fetch(path: str, timeout: float) -> int:
    """Read something from Home Assistant to its end. -> bytes"""
    req = urllib.request.Request(os.environ["OMI_HASS_URL"].rstrip("/") + path, headers={"Authorization": f"Bearer {os.environ['OMI_HASS_TOKEN']}"})
    end, n = time.monotonic() + timeout, 0
    with urllib.request.urlopen(req, timeout=timeout) as r:
        while chunk := r.read(65536):
            n += len(chunk)
            if time.monotonic() > end:
                raise TimeoutError("still rendering")
    return n


def is_feed(state: dict | None) -> bool:
    """Spotify that Music Assistant only uses to fetch its own music (OMI_MUSIC_FEED: the source it shows then). It is no player: pausing
    it stops Music Assistant's queue, and its volume is not what the room hears."""
    src = str(((state or {}).get("attributes") or {}).get("source") or "")
    return bool(src) and src == os.environ.get("OMI_MUSIC_FEED", "Music Assistant Playback")


def _ma(p: dict) -> bool:
    """Does Music Assistant play here? Its entity alone doesn't say so: a TV it knows can play Spotify or YouTube by itself."""
    return (p.get("attributes") or {}).get("app_id") == "music_assistant"


def ma_queues(states: list[dict], *want: str) -> list[dict]:
    """The Music Assistant players that own a queue in one of these states, one per queue. A group and all its members report the same
    "playing" (2026-12-24 20:08: four players, one queue), and only the group can be moved or skipped as a whole."""
    by: dict[str, list[dict]] = {}
    for p in states:
        if str(p.get("entity_id")).startswith("media_player.") and _ma(p) and p.get("state") in want:
            by.setdefault(str((p.get("attributes") or {}).get("active_queue") or p["entity_id"]), []).append(p)
    size = lambda p: len((p.get("attributes") or {}).get("group_members") or [])  # noqa: E731
    return [max(ps, key=lambda p: ((p.get("attributes") or {}).get("mass_player_type") == "group", size(p), p.get("last_changed") or "")) for ps in by.values()]


def several(states: list[dict]) -> str | None:
    """Two or more play, queues of Music Assistant or Spotify itself: what to say instead of guessing."""
    on = ma_queues(states, "playing")
    on += [p for p in states if on and p.get("entity_id") == PREFERRED and p.get("state") == "playing" and not is_feed(p)
           and (p.get("attributes") or {}).get("source")]
    if len(on) < 2:
        return None
    from . import musicmove
    names = [musicmove.clean_name(p) or p["entity_id"].split(".")[1].replace("_", " ") for p in on]
    return f"Music is playing in {len(on)} places: {', '.join(names[:-1])} and {names[-1]}. Tell me which one."


def _single(players: list[dict]) -> list[dict]:
    """Without what is only another view of a Music Assistant queue: members of a group, and the Cast entity of the same speaker."""
    lead = {p["entity_id"] for s in ("playing", "paused") for p in ma_queues(players, s)}
    ids = {str((p.get("attributes") or {}).get("active_queue") or "") for p in players if _ma(p)} - {""}
    twin = lambda p: any(q in str((p.get("attributes") or {}).get("media_content_id") or "") for q in ids)  # noqa: E731
    return [p for p in players if (p["entity_id"] in lead or p.get("state") not in ("playing", "paused") if _ma(p) else not twin(p))]


def _fed(players: list[dict], cmd: str) -> tuple[bool, dict | None]:
    """While Spotify only feeds Music Assistant: -> (decided, the Music Assistant player that is meant). It goes by what really plays,
    not by who asked. Not decided when none is known: then it is as if there were no feed. A paused one is only
    meant while nothing else plays: with the TV on, "pause" and "louder" are for the TV."""
    if not any(is_feed(p) and p.get("state") in ("playing", "paused") for p in players):
        return False, None
    on, held = ma_queues(players, "playing"), ma_queues(players, "paused")
    if on:
        return True, on[0] if len(on) == 1 else None  # two queues: nobody knows which; see several()
    others = [p for p in players if p.get("state") == "playing" and not is_feed(p)]
    if held and others:
        return True, max(others, key=lambda p: p.get("last_changed") or "")
    if held and cmd == "pause":
        return True, None  # paused already; Spotify can say "playing" a little longer
    return len(held) == 1, held[0] if held else None


# --- what was paused by voice. Music Assistant stops a paused player after 30 s; HA then says "idle", but "resume" still works on it.
REMEMBER_S = 2 * 3600
_paused: dict | None = None  # {entity, t}; also in $OMI_INTAKE_DIR/paused.json, for a restart


def _paused_file() -> Path | None:
    d = os.environ.get("OMI_INTAKE_DIR")
    return Path(d) / "paused.json" if d else None


def remember(entity: str | None) -> None:
    global _paused
    _paused = {"entity": entity, "t": time.time()} if entity else None
    try:
        if p := _paused_file():
            if not entity:
                p.unlink(missing_ok=True)
                return
            tmp = p.with_suffix(f".tmp{os.getpid()}")
            tmp.write_text(json.dumps(_paused))
            os.replace(tmp, p)
    except OSError:
        pass  # then it is only forgotten at a restart


def recall() -> dict | None:
    m = _paused
    if not m:
        try:
            m = json.loads(p.read_text()) if (p := _paused_file()) else None
            m = {"entity": str(m["entity"]), "t": float(m["t"])} if m else None
        except (OSError, ValueError, KeyError, TypeError):
            return None
    return m if m and 0 <= time.time() - m["t"] < REMEMBER_S else None


def on_call(entities: list[str], service: str) -> None:
    """haact.call tells about every media_player call by Bob that worked."""
    if service == "media_pause":
        from . import haact
        try:
            ma = [e for e in entities if _ma(haact.state_of(e) or {})]
        except Exception:  # noqa: BLE001 - the pause itself worked
            ma = []
        remember(ma[0] if len(ma) == 1 else None)
    elif service == "media_play":
        remember(None)


# --- what he listened to last, for "play my music in the media room" some time after a pause (by voice, in the app or anywhere)
_last: dict | None = None  # {kind: ma | spotify, entity, t: last seen playing}; also in $OMI_INTAKE_DIR/last-music.json


def _last_file() -> Path | None:
    d = os.environ.get("OMI_INTAKE_DIR")
    return Path(d) / "last-music.json" if d else None


def last_music() -> dict | None:
    global _last
    if _last is None:
        try:
            m = json.loads(p.read_text()) if (p := _last_file()) else None
            _last = {"kind": str(m["kind"]), "entity": str(m["entity"]), "t": float(m["t"])} if m else {}
        except (OSError, ValueError, KeyError, TypeError):
            _last = {}
    return _last or None


def _played(kind: str, entity: str) -> None:
    global _last
    old, now = last_music(), time.time()
    _last = {"kind": kind, "entity": entity, "t": now}
    if old and (old["kind"], old["entity"]) == (kind, entity) and now - _last_saved[0] < 60:
        return
    _last_saved[0] = now
    _save_last()


_last_saved = [0.0]


def _save_last() -> None:
    try:
        if p := _last_file():
            tmp = p.with_suffix(f".tmp{os.getpid()}")
            tmp.write_text(json.dumps(_last or {}))
            os.replace(tmp, p)
    except OSError:
        pass


def _note_last(new: dict, old: dict) -> None:
    eid = str(new.get("entity_id") or "")
    if not eid.startswith("media_player.") or "playing" not in (new.get("state"), old.get("state")):
        return
    if new.get("state") != "playing":  # it stopped just now: that is the time that counts
        if (m := last_music()) and m["entity"] == eid:
            m["t"] = time.time()
            _save_last()
        return
    from . import haact
    try:
        queues = ma_queues(haact.states(max_age=600) or [], "playing")
    except Exception:  # noqa: BLE001
        queues = []
    if _ma(new):
        q = (new.get("attributes") or {}).get("active_queue")
        lead = next((x for x in queues if q and (x.get("attributes") or {}).get("active_queue") == q), new)
        _played("ma", lead["entity_id"])
    elif eid == PREFERRED and not queues and not is_feed(new) and (new.get("attributes") or {}).get("source"):
        _played("spotify", eid)


def _other(s: dict, entity: str) -> bool:
    """A player of its own: not that one, not its feed, not a receiver that only makes it loud."""
    eid = str(s.get("entity_id") or "")
    silent = eid == PREFERRED and not (s.get("attributes") or {}).get("source")  # Spotify between two songs names no source
    return eid.startswith("media_player.") and eid != entity and not is_feed(s) and not silent and eid not in _loud()[1]


def on_state(data: dict) -> None:
    """Something else was started: "resume" no longer means what was paused before."""
    new, old = data.get("new_state") or {}, data.get("old_state") or {}
    from . import near, volumes
    near.on_state(data)
    volumes.on_state({**data, "entity_id": data.get("entity_id") or new.get("entity_id")})
    _note_last(new, old)
    if (new.get("state") == "playing" and old.get("state") != "playing" and str(new.get("entity_id")).startswith("media_player.")
            and (m := recall()) and _other(new, m["entity"])):
        remember(None)


def _since(s: dict, t: float) -> bool:
    try:
        return datetime.fromisoformat(str(s.get("last_changed"))).timestamp() > t
    except ValueError:
        return False


def resumable(states: list[dict]) -> dict | None:
    """The Music Assistant player paused by voice, if nothing plays now and nothing else was paused later."""
    m, states = recall(), _single(states)
    if not m or any(s.get("state") == "playing" and not is_feed(s) and str(s.get("entity_id")).startswith("media_player.") for s in states):
        return None
    if any(s.get("state") == "paused" and _other(s, m["entity"]) and _since(s, m["t"]) for s in states):
        return None
    group = lambda s: (s.get("attributes") or {}).get("mass_player_type") == "group"  # a stopped group is "off"  # noqa: E731
    return next((s for s in states if s.get("entity_id") == m["entity"] and (s.get("state") in ("paused", "idle") or group(s) and s.get("state") == "off")), None)


def _changed(s: dict | None) -> float:
    try:
        return datetime.fromisoformat(str((s or {}).get("last_changed"))).timestamp()
    except ValueError:
        return 0.0


def _hidden(states: list[dict], cmd: str, player: dict | None) -> dict | None:
    """The queue that is meant, on a player that Home Assistant doesn't show (his phone, in the car). What Home Assistant shows as playing comes first; for "resume" it
    is what stopped last. A queue nobody has touched for hours isn't started."""
    from . import maqueues, musicmove
    if cmd not in SPOKEN or cmd in VOLUME or not maqueues.enabled() or player and player.get("state") == "playing":
        return None
    qs = sorted(maqueues.hidden(maqueues.read(), states), key=maqueues.used, reverse=True)
    if on := next((q for q in qs if q.get("state") == "playing" and q.get("available")), None):
        return on
    q = qs[0] if qs and cmd == "play" else None
    return q if q and time.time() - maqueues.used(q) <= musicmove.pickup_s() and maqueues.used(q) > _changed(player) else None


def _to_hidden(q: dict, cmd: str, device, turn_id, transcript) -> dict:
    from . import haact, maqueues
    e, name = maqueues.entity(q), str(q.get("display_name"))
    if not q.get("available"):
        who = "Your phone" if maqueues.find([q], name=maqueues.PHONE) else name
        return {"ok": False, "error": "player not connected", "entity": e, "spoken": f"{who} isn't connected to Music Assistant. " + (
            "Open the Music Assistant app on it, or name a room." if who == "Your phone" else "Name another room.")}
    if cmd == "play" and q.get("state") == "playing":
        return {"ok": True, "already": f"{e} already playing", "entity": e, "spoken": "It's already playing.", "track_before": maqueues.song(q)}
    svc, had = SERVICES[cmd][0], {**q, "at": maqueues.position(q)}
    r = haact.call("media_player", svc, {}, entities=[e], path="fast", device=device, turn_id=turn_id, transcript=transcript,
                   caller=maqueues.sender("player_queues/" + maqueues.SENDS[svc], timeout=8, queue_id=q["queue_id"]))
    out = {"service": f"media_player.{svc}", "entity": e, "track_before": maqueues.song(q)}
    if r.get("replaced"):
        return {**out, "ok": True, "replaced": True, "spoken": "I left that, because you asked for something else after it."}
    if not r.get("ok"):
        return {**out, "ok": False, "error": r.get("error") or r.get("approval") or "call failed", "spoken": f"Couldn't reach {'your phone' if maqueues.find([q], name=maqueues.PHONE) else name}."}
    ok = maqueues.took(had, svc)
    if not ok:
        still = "I couldn't check it" if ok is None else {"play": "it isn't playing yet", "next": "it's still on the same song", "previous": "it's still on the same song"}.get(cmd, "it still shows as playing")
        return {**out, "ok": False, "sent": True, "error": still, "spoken": f"I sent that, but {still}."}
    if cmd in ("pause", "stop"):
        time.sleep(env.num("OMI_PAUSED_MARGIN_S", "0.3"))
    return {**out, "ok": True, "spoken": SPOKEN[cmd]}


def to_resume(q: str) -> bool:
    """Is there something to go on with, so that "play" must not fetch Spotify into the room? What was paused by voice; and for "resume" and
    the like also whatever else is paused."""
    from . import haact
    try:
        st = haact.states(max_age=0) or []
    except Exception:  # noqa: BLE001
        return False
    if resumable(st):
        return True
    if not re.search(r"\b(?:resume|unpause|continue|keep)\b", q, re.I):
        return False
    h = _hidden(st, "play", p := resolve(st, "play"))
    return bool(p) and not h or bool(h and h.get("available"))  # his phone has gone: then its queue is fetched into this room


# --- a receiver plays through real speakers: no big jumps by voice (a misheard "volume 100")
STEP, JUMP = 0.05, 0.10
NAMED = 0.125  # "by 10" on a scale of 80. More than that is cut off and said: 15 is easily misheard as 50


def steps(entity: str) -> int:
    """How many steps its own scale has, from OMI_VOLUME_STEPS: {"media_player.<receiver>": 80}. A bare number is on that scale, the number
    on its display: "40" is half, "by 10" is ten of them. Without a setting it is per cent. "40 percent" is always per cent."""
    try:
        return max(1, int(json.loads(os.environ.get("OMI_VOLUME_STEPS") or "{}").get(entity) or 100))
    except (ValueError, AttributeError, TypeError):
        return 100


def _on_scale(n: int, scale: int) -> float:
    """The level for step n. Players cut the decimals off after multiplying, and 0.29 * 100 is 28.999."""
    lvl = round(n / scale, 4)
    return lvl if int(lvl * scale) == n else round(lvl + 0.1 / scale, 4)


def shown(entity: str, lvl: float, percent: bool = False) -> str:
    """A level in the words he uses for this player."""
    return f"{lvl * 100:.0f} percent" if percent and steps(entity) != 100 else f"{lvl * steps(entity):.0f}"


_asked: dict[str, dict] = {}  # receiver -> {level, up, req, t}: how loud it was when the agent began on this request, and what it added
ASKED_S = 120


def _allowed(real: str, cur: float) -> dict:
    """All the agent's calls for one request share one limit, whatever name of the player they use: ten times +10 went from 0.4 to 1.0, and
    the receiver, Music Assistant and Spotify each had a count of their own. A new spoken request begins anew."""
    from . import ledger
    now, req, u = time.time(), ledger.last_request(), _asked.get(real)
    if not u or u["req"] != req or now - u["t"] > ASKED_S:
        u = _asked[real] = {"level": cur, "up": 0.0, "req": req, "t": now}
    return u


def _up_too_far(e: str, real: str, cur: float) -> bool:
    """volume_up names no level, so ten in a row passed the limit for one go: 0.5 -> 0.625 (2026-12-25). Added up, because Home Assistant
    shows a new level late. A receiver goes up one of its own steps; for another player Home Assistant takes 10 %."""
    u, step = _allowed(real, cur), 1 / steps(real) if e in _loud()[1] else 0.1
    if max(cur, u["level"] + u["up"]) + step > u["level"] + JUMP + 0.001:
        return True
    u["up"] += step
    return False


def _loud() -> tuple[set, set]:
    """-> (players whose loudness a receiver makes, those receivers), from OMI_VOLUME_OF."""
    try:
        m = json.loads(os.environ.get("OMI_VOLUME_OF") or "{}")
        return set(m), {str(v) for v in m.values()}
    except (ValueError, AttributeError, TypeError):
        return set(), set()


def on_receiver(entity: str) -> bool:
    """Spotify counts wherever it plays: played directly on a receiver, its volume is the receiver's (2026-12-24)."""
    return entity == PREFERRED or any(entity in x for x in _loud())


def _volume_keys(v) -> bool:
    if isinstance(v, dict):
        return any("volume" in str(k).lower() and str(k).lower() != "is_volume_muted" or _volume_keys(x) for k, x in v.items())
    return isinstance(v, (list, tuple)) and any(map(_volume_keys, v))


def _members(entity: str, state: dict) -> list[str] | None:
    """The other players in this group; [] = a group that doesn't show them (Cast); None = a single player."""
    from . import haact
    a = state.get("attributes") or {}
    shown = [x for k in ("group_members", "entity_id") for x in (a.get(k) if isinstance(a.get(k), (list, tuple)) else [a.get(k)] if a.get(k) else [])]
    if others := [str(x) for x in shown if x != entity]:
        return others
    if on_receiver(entity):
        return None  # known, and it has its own limit
    meta = haact.meta()
    if a.get("mass_player_type") == "group" or not meta or "group" in str((meta.get(entity) or {}).get("model") or "").lower():
        return []  # also when the registry can't be read: then nobody knows
    return None


def _ordinary(entity: str) -> bool:
    """A single player that exists and is no receiver, none that plays on one, and not Spotify."""
    from . import haact
    try:
        st = haact.state_of(entity)
    except Exception:  # noqa: BLE001
        return False
    return bool(st) and entity.startswith("media_player.") and not on_receiver(entity) and _members(entity, st) is None


def agent_volume(domain: str, service: str, entities: list[str], data: dict, device: str | None = None) -> str | None:
    """For the voice agent's own calls: why this one may not run, or None. The only way it can set a volume is media_player.volume_set
    with a number, on players named by their entity id; at most 10 % louder than now where a receiver may be behind it. A group only while
    it shows its members and all of them are ordinary single players."""
    if (domain, service) == ("media_player", "volume_up"):
        from . import duck, haact
        for e in entities:
            if not on_receiver(e):
                continue
            duck.release_for_volume(device)
            try:
                real = duck.loud_of(haact.state_of(e) or {"entity_id": e})
                cur = duck.level(haact.state_of(real))
            except Exception:  # noqa: BLE001
                real, cur = e, None
            if cur is None or _up_too_far(e, real, cur):
                return "NOT DONE: that is as much louder as goes in one go. Tell him so; go higher only when he asks again."
        return None
    if (domain, service) != ("media_player", "volume_set"):
        return ("NOT DONE: a volume can only be set with media_player.volume_set. Leave it out of this call."
                if domain != "siren" and _volume_keys(data) else None)
    from . import duck, haact
    plain = "NOT DONE: name each player by its media_player entity id (no area, device or 'all'), with volume_level from 0 to 1 and nothing else."
    try:
        want = float(data["volume_level"]) if set(data) == {"volume_level"} and not isinstance(data["volume_level"], bool) else -1
    except (TypeError, ValueError):
        want = -1
    if not entities or not 0 <= want <= 1 or not all(re.fullmatch(r"media_player\.[a-z0-9_]+", e) for e in entities):  # NaN fails too
        return plain
    duck.release_for_volume(device)  # compare with the real level, not with the dip
    for e in entities:
        try:
            st = haact.state_of(e)
            name = duck.loud_of(st) if st and on_receiver(e) else e
            real = haact.state_of(name) if st and on_receiver(e) else None
        except Exception:  # noqa: BLE001
            st = real = None
        if not st:
            return plain
        if (group := _members(e, st)) is not None and not (group and all(map(_ordinary, group))):
            return f"NOT DONE: {e} is a group whose speakers can't all be checked, or one of them is a receiver or Spotify. Name the speakers one by one."
        if on_receiver(e):
            cur = duck.level(real)
            u = _allowed(name, cur) if cur is not None else None
            if u and cur + 0.001 < want <= cur + JUMP + 0.001 and want > u["level"] + JUMP + 0.001:
                return "NOT DONE: that is as much louder as goes in one go. Tell him so; go higher only when he asks again."
            if cur is None or want > cur + JUMP + 0.001:
                top = "its level now is unknown" if cur is None else f"it is at {cur * 100:.0f}, so at most {(cur + JUMP) * 100:.0f} in one go"
                return f"NOT DONE: too big a jump, {top}. Tell him the level it is at; go higher only when he asks again."
            u["up"] = max(u["up"], want - u["level"])  # counts for a volume_up after it
    return None


def resolve(states: list[dict], cmd: str) -> dict | None:
    """Active media_player: 'playing' first (fallback 'paused' for play/resume and also for
    previous/stop/volume/mute); several -> spotify_damon, then most recently changed. See _fed for Music Assistant."""
    players = _single([s for s in states if s.get("entity_id", "").startswith("media_player.")])
    decided, player = _fed(players, cmd)
    if decided:
        return player
    order = ["playing"] + (["paused"] if cmd != "pause" else [])
    for st in order:
        cands = [p for p in players if p.get("state") == st]
        if not cands:
            continue
        for p in cands:
            if p["entity_id"] == PREFERRED:
                return p
        return max(cands, key=lambda p: p.get("last_changed") or "")
    return None


def plan(cmd: dict, player: dict) -> tuple[str, dict, str]:
    """-> (service, data, spoken confirmation). Volume: 0-100 -> 0-1; up/down nudge 10 %. On a receiver or Spotify: up 5 %, and never more than
    10 % louder in one go."""
    eid = player["entity_id"]
    c = cmd["cmd"]
    if c in SERVICES:
        svc, extra = SERVICES[c]
        return svc, {"entity_id": eid, **extra}, SPOKEN[c]
    cur = (player.get("attributes") or {}).get("volume_level")
    if c == "volume_by":
        return _plan_by(cmd, eid, 0.5 if cur is None else float(cur))
    scale = 100 if cmd.get("percent") else steps(eid)
    if on_receiver(eid):
        cur = float(cur)
        lvl = cmd["level"] / scale if c == "volume_set" else cur + (STEP if c == "volume_up" else -0.1)
        lvl, short = round(min(1.0, max(0.0, lvl), cur + JUMP), 4 if steps(eid) != 100 else 3), min(lvl, 1.0) > cur + JUMP + 0.001
        return "volume_set", {"entity_id": eid, "volume_level": lvl}, (
            f"I stopped at {shown(eid, lvl, cmd.get('percent'))}. Say it again to go higher." if short else f"Volume {shown(eid, lvl, cmd.get('percent'))}.")
    if c == "volume_set":
        lvl = cmd["level"] / scale
    else:
        cur = 0.5 if cur is None else float(cur)
        lvl = cur + (0.1 if c == "volume_up" else -0.1)
    lvl = round(min(1.0, max(0.0, lvl)), 2)
    return "volume_set", {"entity_id": eid, "volume_level": lvl}, f"Volume {round(lvl * 100)}."


def _plan_by(cmd: dict, eid: str, cur: float) -> tuple[str, dict, str]:
    """One call to the level that many steps away, on the player's own scale. On a receiver or Spotify never more than NAMED louder in one go."""
    scale = steps(eid)
    at, by = round(cur * scale), cmd["by"] if cmd["unit"] == "step" else round(cmd["by"] * scale / 100) or (1 if cmd["by"] > 0 else -1)
    top = min(scale, int((cur + NAMED) * scale + 0.01)) if on_receiver(eid) and by > 0 else scale
    to = max(0, min(at + by, max(top, at)))
    did, data = abs(to - at), {"entity_id": eid, "volume_level": _on_scale(to, scale)}
    if not did:
        return "volume_set", data, "It's as loud as it goes." if by > 0 else "It's at zero already."
    size = f"{did} step{'s' if did > 1 else ''}" if scale != 100 and cmd["unit"] == "step" else ""
    if to < at + by and to < scale:
        return "volume_set", data, f"Up {size or did}, the most in one go. Say it again to go higher."
    return "volume_set", data, f"{'Up' if by > 0 else 'Down'} {size}." if size else f"Volume {shown(eid, to / scale, cmd['unit'] == 'percent')}."


def track(state: dict | None) -> str | None:
    """'Title - Artist' from an HA media_player state (None if unknown)."""
    a = (state or {}).get("attributes") or {}
    t = " - ".join(x for x in (a.get("media_title"), a.get("media_artist")) if x)
    return t or None


def now_playing(entity: str) -> tuple[str | None, str | None]:
    """-> (state, track) of one media_player right now; (None, None) on any error. Never raises."""
    try:
        if not entity or not os.environ.get("OMI_HASS_URL") or not os.environ.get("OMI_HASS_TOKEN"):
            return None, None
        from . import haact
        st = haact.state_of(entity) or {}
        return st.get("state"), track(st)
    except Exception:
        return None, None


STILL = "I sent that, but it still shows as playing."
UNSEEN = "I sent that, but I can't see whether it stopped."


def _ask(entity: str) -> dict | None:
    """Straight from Home Assistant, past the live copy."""
    from . import duck
    return duck._getter(entity) if duck._getter else _ha("GET", f"/api/states/{entity}")


def _silent(entity: str, ask) -> bool | None:
    """Has this player stopped, and every speaker in its group? None: it can't be seen."""
    from . import maqueues

    def get(e: str) -> dict | None:
        try:
            return ask(e)
        except Exception:  # noqa: BLE001 - Home Assistant can't be reached: the pause was sent all the same
            return None

    s = get(entity) or {}
    seen = [s, *(get(e) or {} for e in (s.get("attributes") or {}).get("group_members") or [] if e != entity)]
    if any(x.get("state") in ("playing", "buffering") for x in seen):
        return False
    if s.get("state") in ("paused", "idle", "off", "standby", "on"):
        return True  # a member that has gone doesn't play
    q = next((q for q in maqueues.read() or [] if maqueues.entity(q) == entity), None) if maqueues.enabled() else None
    return q.get("state") != "playing" if q else None  # his phone, which Home Assistant loses when it stops


def stopped(entities: list[str]) -> bool | None:
    """After a pause or stop: "Paused." is said only once the music has really stopped (Damon, 2026-12-26), whoever says it. False: it still plays. None: can't be seen.

    Home Assistant shows a group of Google speakers as paused 0.27 s before the speakers in it (0.13 to 0.31 s, 46 of 46 times from 12-21 on), so all of them count. Spotify is asked
    only now and then: 1.2 to 3.1 s. What a speaker shows and what is heard can still differ a little: OMI_PAUSED_MARGIN_S on top, not where "Paused." is played by the
    paused player itself."""
    from . import aloud, haact
    end = time.monotonic() + env.num("OMI_PAUSED_WAIT_S", "3.5")
    while True:
        r = [_silent(e, haact.state_of) for e in entities]
        if all(r):
            if not all(map(aloud.confirms, entities)):
                time.sleep(env.num("OMI_PAUSED_MARGIN_S", "0.3"))
            return True
        if time.monotonic() >= end:
            break
        time.sleep(0.05 if haact._states_cache["live"] else 0.25)
    r = [_silent(e, _ask) for e in entities]  # the live copy may have stood still
    return True if all(r) else False if False in r else None


def _happened(svc: str, data: dict, before) -> bool:
    """Does the player show by now what was asked of it?"""
    from . import duck
    s = duck._get(data["entity_id"]) or {}
    if svc == "media_play":
        return s.get("state") == "playing"
    if svc in ("media_pause", "media_stop"):
        return _silent(data["entity_id"], _ask) is True
    if svc in ("media_next_track", "media_previous_track"):
        return s.get("state") == "playing" and bool(before) and track(s) != before
    v = (s.get("attributes") or {}).get("volume_level")
    return svc == "volume_set" and v is not None and abs(v - data["volume_level"]) < 0.02


def execute(cmd: dict, device: str | None = None, turn_id: str | None = None, transcript: str | None = None,
            volume_player: str | None = None, room_player: str | None = None) -> dict:
    """Run cmd on the active player; a room's own `room_player` comes first while it plays, and its
    `volume_player` (receiver) for volume and mute while that is on. -> {ok, service, entity, spoken[, error]}. Never raises."""
    try:
        if not os.environ.get("OMI_HASS_URL") or not os.environ.get("OMI_HASS_TOKEN"):
            return {"ok": False, "error": "no HA config", "spoken": "Media control isn't set up."}
        from . import duck, haact, musicmove
        musicmove.heard(cmd["cmd"])
        if cmd["cmd"] in VOLUME:
            duck.release_for_volume(device)  # "louder" counts from the real level, not from the dip
        st = musicmove.after_move(haact.states(max_age=0) or [])  # live mirror, else a fresh fetch
        by = {s.get("entity_id"): s for s in st}
        named = cmd.get("target") or None
        if cmd.get("again") and _last_by.get("device") != device:
            return {"ok": False, "error": "nothing to repeat here", "spoken": "Tell me louder or quieter, and by how much."}
        if named and not duck.awake(by.get(named)):
            return {"ok": False, "error": "receiver is off", "entity": named, "spoken": "That receiver is off."}
        if cmd["cmd"] in VOLUME:
            player = by[named] if named else by.get(volume_player) if duck.awake(by.get(volume_player)) else resolve(st, cmd["cmd"])
            if player:
                v = by.get(duck.loud_of(player))
                player = duck.corrected(v if duck.awake(v) else player)
        else:
            own = by.get(room_player) or {}
            player = own if own.get("state") in (("playing", "paused") if cmd["cmd"] == "play" else ("playing",)) else (
                cmd["cmd"] == "play" and resumable(st) or resolve(st, cmd["cmd"]))
        if q := _hidden(st, cmd["cmd"], player):
            return _to_hidden(q, cmd["cmd"], device, turn_id, transcript)
        if not (player and player["entity_id"] in (room_player, volume_player, named)) and (ask := several(st)):
            return {"ok": False, "error": "several queues play", "spoken": ask}
        if not player:
            return {"ok": False, "error": "no active player", "spoken": "Nothing's playing."}
        if cmd["cmd"] == "play" and player.get("state") == "playing":  # ledger: already true -> no-op
            return {"ok": True, "already": f"{player['entity_id']} already playing", "entity": player["entity_id"],
                    "spoken": "It's already playing.", "track_before": track(player)}
        if cmd["cmd"] in ("volume_up", "volume_down", "volume_set", "volume_by") and on_receiver(player["entity_id"]) and (
                (player.get("attributes") or {}).get("volume_level") is None):
            return {"ok": False, "error": "receiver level unknown", "entity": player["entity_id"], "spoken": "I can't see how loud it is now, so I left it."}
        louder = cmd["cmd"] == "volume_up" or cmd["cmd"] == "volume_by" and cmd["by"] > 0
        if (louder or cmd["cmd"] == "volume_set") and any(map(on_receiver, (player.get("attributes") or {}).get("group_members") or [])):
            now = (player.get("attributes") or {}).get("volume_level")
            if louder or now is None or cmd["level"] / 100 > now:  # one step for a group can be a big one for a member
                return {"ok": False, "error": "group with a receiver", "entity": player["entity_id"],
                        "spoken": "That's playing on several speakers, the receiver too, so I left it. Name the one to turn up."}
        svc, data, spoken = plan(cmd, player)
        from . import haact, late  # logged + context-attributed as bob_voice_fast
        d = {k: v for k, v in data.items() if k != "entity_id"}
        r = haact.call("media_player", svc, d, entities=[data["entity_id"]], path="fast", device=device,
                       turn_id=turn_id, transcript=transcript)
        if r.get("replaced"):
            return {"ok": True, "replaced": True, "entity": data["entity_id"], "spoken": "I left that, because you asked for something else after it."}
        if r.get("unknown"):
            say = late.line("I sent that, but the player hasn't answered yet.", lambda: _happened(svc, data, track(player)), spoken)
            if say != spoken:
                return {"ok": False, "sent": True, "error": r["error"], "entity": data["entity_id"], "spoken": say}
            r = {**r, "ok": True}
        if not r.get("ok"):
            raise RuntimeError(r.get("error") or "call failed")
        if svc in ("media_pause", "media_stop") and not (quiet := stopped([data["entity_id"]])):
            return {"ok": False, "sent": True, "error": "not seen stopped" if quiet is None else "still shown as playing", "service": f"media_player.{svc}",
                    "entity": data["entity_id"], "spoken": late.line(UNSEEN if quiet is None else STILL, lambda: _happened(svc, data, None), spoken)}
        if svc == "volume_set":
            musicmove.new_level(data["entity_id"], data["volume_level"])
            if cmd["cmd"] != "volume_set":  # for "another 10"
                _last_by.clear()
                _last_by.update(dir=-1 if cmd["cmd"] == "volume_down" or cmd.get("by", 1) < 0 else 1, unit=cmd.get("unit", "step"),
                                target=named or "", device=device, t=time.time())
        return {"ok": True, "context_id": r.get("context_id"), "service": f"media_player.{svc}", "entity": data["entity_id"], "data": data,
                "spoken": spoken, "track_before": track(player)}
    except Exception as e:
        err = f"{type(e).__name__}: {e}"[:200]
        if cmd["cmd"] == "play" and (locals().get("player") or {}).get("entity_id") == PREFERRED:  # its last device went to sleep
            return {"ok": False, "error": err, "entity": PREFERRED, "spoken": "Spotify has no device to play on. Name a room, or open Spotify on your phone."}
        return {"ok": False, "error": err, "spoken": "Couldn't reach the player."}
