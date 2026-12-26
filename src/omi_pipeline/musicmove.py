"""Voice 'play in the media room' / 'move the music to <room|group>'.

Three ways, and "moved" is said only while the target really plays:
- Music Assistant plays its own queue: that queue is handed over (song and position go along). Spotify then says "playing" too, with the source
  "Music Assistant Playback"; that is only where the queue gets its music, never a reason to go through Spotify. If the hand-over fails, it is said.
- Spotify itself plays on one of its devices, and can see the target: pause, select the source, check it took, play. (Loft: the receiver's volume after that, Spotify resets it.)
- Spotify can't see it: Music Assistant plays the same thing there. It can only load what it knows: the playlist by its exact name, from this
  song on, else the song alone. Spotify plays on until the new place has started, so a failed start costs nothing.
After a failed start nothing is started again; the answer says what plays now.
Spotify can come on, or change the volume, seconds after the last look, also after a start that seemed to fail. So the target is watched for
30 s more (_watch). Known and accepted: turning it up by hand in those 30 s is undone; a spoken volume command ends the watch.
Every player keeps its own level: the one it has, or when it is off the one he last used there (volumes.py). Every HA call goes through haact.call (logged, gated).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.request

from . import maqueues, volumes

SPOTIFY = os.environ.get("OMI_SPOTIFY_ENTITY", "media_player.spotify_damon")
LOFT_RX = "media_player.tx_nr686"
LOFT_VOL = 0.7125

# spoken target -> (Spotify source, post-play volume (entity, level) | None, spoken name)
TARGETS = [
    (r"(?:the )?media ?room(?: speakers)?", "Media Room", None, "the media room"),
    (r"(?:the )?(?:loft|onkyo)(?: receiver)?|upstairs", "Onkyo TX-NR686 ED2853", (LOFT_RX, LOFT_VOL), "the loft"),
    (r"(?:the )?downstairs", "The Downstairs | Music Assistant", None, "downstairs"),
    (r"(?:the )?whole house(?: speakers)?|everywhere|all (?:the )?(?:rooms|speakers)", "Whole House | Music Assistant", None,
     "the whole house"),
    (r"(?:the )?bedroom(?: speakers)?", "Bedroom Speakers | Music Assistant", None, "the bedroom"),
    (r"(?:the )?house and (?:the )?patio(?: speakers)?", "House and Patio | Music Assistant", None, "the house and patio"),
    # one speaker each, known to Music Assistant only
    (r"(?:the )?patio(?: speakers)?", "Patio Speakers", None, "the patio"),
    (r"(?:the )?kitchen(?: display)?", "Kitchen display", None, "the kitchen"),
    (r"(?:the |my )?office", "Office speaker", None, "the office"),
    (r"(?:the )?garage", "Garage Mini", None, "the garage"),
    (r"(?:the )?downstairs hall(?:way)?", "Downstairs Hallway speaker", None, "the downstairs hallway"),
    (r"(?:the )?upstairs hall(?:way)?", "Upstairs Hallway speaker", None, "the upstairs hallway"),
    (r"(?:the )?master bedroom", "Master Bedroom speaker", None, "the master bedroom"),
    (r"(?:the )?(?:master )?bathroom", "Master Bathroom Mini", None, "the bathroom"),
    (r"(?:the )?media ?room mini", "Media Room Mini", None, "the media room mini"),
    # the Music Assistant app on his phone, not the Omi app that Bob talks through; in the car it plays there
    (r"(?:the |my |his |your )?(?:phone|car|truck|pixel)", maqueues.PHONE, None, "your phone"),
]
SINGLE = {t[1] for t in TARGETS[TARGETS.index(next(t for t in TARGETS if t[1] == "Patio Speakers")):]}
# Spotify's name -> Music Assistant's, where they differ: "Media Room" is a receiver, and a TV and a small speaker are called much the same
MA_NAME = {"media room": "media room receiver"}

_VERB = r"(?:move|switch|send|put|take|shift|transfer)"
# 'my music', 'the song', 'this spotify', 'it', 'this'. Truncated targets ('the down') never prefix-match:
# an ASR-truncated room is ambiguous, so it falls through to the agent rather than acting on a guess.
_MUSIC = r"(?:(?:my|the|this|our) )?(?:music|spotify|song|songs|audio|playback|tunes)|it|this"
_PATTERNS = [
    rf"^{_VERB} (?:{_MUSIC}) (?:over )?(?:to|into|in|on|onto) (?P<t>.+)$",
    rf"^play (?:{_MUSIC}) (?:in|on|to|through) (?P<t>.+)$",
    rf"^play (?:in|on|through) (?P<t>.+)$",
    rf"^(?:start|resume|continue|unpause) (?:{_MUSIC}) (?:in|on) (?P<t>.+)$",
    rf"^(?:play|start|resume|continue|unpause) (?:{_MUSIC}) (?P<t>downstairs|upstairs|everywhere)$",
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
        m = re.match(p, re.sub(rf"^(?:pause|stop) (?:{_MUSIC}) and (?:then )?", "", t))  # moving pauses it anyway
        if m:
            tg = target(m.group("t"))
            if tg and tg["source"] in SINGLE and not re.search(r"\b(?:music|spotify|songs?|audio|playback|tunes)\b", t):
                return None  # "put it in the kitchen" need not be about music
            if tg:
                return {"action": "music_move", **tg}
    return None


def enabled() -> bool:
    return os.environ.get("OMI_MUSIC_MOVE", "1").lower() in ("1", "true", "yes", "on")


def plan(cmd: dict, dry: bool = False) -> list[dict]:
    if cmd["source"] == maqueues.PHONE:
        return [{"check": "the phone is connected to Music Assistant, else nothing happens"}, {"service": "music_assistant.transfer_queue", "to": cmd["source"]}, {"check": "same songs, song and position"}]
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


def _base(name) -> str:
    """The Spotify Connect name of a group with and without the suffix older Music Assistant versions gave it."""
    return re.sub(r"\s*\|\s*music assistant$", "", str(name or "").strip().lower())


def _at(name: str) -> str:
    return name if name in ("downstairs", "upstairs") else f"{'on' if name in ('the patio', 'your phone') else 'in'} {name}"


def _to(name: str) -> str:
    return name if name in ("downstairs", "upstairs") else f"to {name}"


def _attr(s: dict | None, k: str):
    return ((s or {}).get("attributes") or {}).get(k)


def clean_name(s: dict) -> str:
    """The same as he would say it: "Media Room Receiver"."""
    n = re.sub(r"\s*\(music assistant\)$", "", " ".join(str(_attr(s, "friendly_name") or "").split()), flags=re.I)
    return re.sub(r"^(.+) \1$", r"\1", n, flags=re.I)


SETTLE_S = 10
_moved: dict = {}  # the last move that worked: where to, and when


def after_move(states: list[dict]) -> list[dict]:
    """Just after a move the old place can still say "playing" for some seconds, and "pause" was asked back: "2 places". While the new place
    plays, the old one counts as stopped."""
    from . import media
    if not _moved or time.time() - _moved["t"] > SETTLE_S:
        return states
    to = _moved["to"]
    if not any(s.get("entity_id") == to and s.get("state") == "playing" for s in states):
        return states
    q = next((_attr(s, "active_queue") for s in states if s.get("entity_id") == to), None)
    old = lambda s: s.get("entity_id") != to and s.get("state") == "playing" and s.get("entity_id") in _moved["old"] and not (q and _attr(s, "active_queue") == q)  # noqa: E731
    return [{**s, "state": "idle"} if old(s) and (s["entity_id"] == SPOTIFY or media._ma(s)) else s for s in states]


def _ma_name(s: dict) -> str:
    """Home Assistant puts the device's name before the player's: "Media Room Receiver Media Room Receiver (Music Assistant)"."""
    n = re.sub(r"\s*\(music assistant\)$", "", " ".join(str(_attr(s, "friendly_name") or "").lower().split()))
    return re.sub(r"^(.+) \1$", r"\1", n)


def _ma_player(states: list[dict], cmd: dict) -> dict | None:
    """The Music Assistant player for this target: the one on its receiver, else the one with the target's name."""
    from . import duck
    ma = [s for s in states if (_attr(s, "mass_player_type") or _attr(s, "app_id") == "music_assistant") and s.get("state") not in (None, "unavailable", "unknown")]
    if cmd.get("volume"):
        hit = [s for s in ma if duck.volume_of(s["entity_id"]) == cmd["volume"][0]]
    else:
        name = _base(cmd["source"])
        hit = [s for s in ma if _ma_name(s) == MA_NAME.get(name, name)]
    return hit[0] if len(hit) == 1 else None


def _slow_call(domain: str, service: str, data: dict, target: dict | None) -> dict:
    """Starting a playlist takes longer than an ordinary call. Asked once: the normal path would ask again after 5 s and restart it."""
    req = urllib.request.Request(os.environ["OMI_HASS_URL"].rstrip("/") + f"/api/services/{domain}/{service}",
                                 json.dumps({**data, **(target or {})}).encode(),
                                 {"Authorization": f"Bearer {os.environ['OMI_HASS_TOKEN']}", "Content-Type": "application/json"}, method="POST")
    said = len(str(data.get("message") or "")) / 12  # an announcement is answered when it has been said
    with urllib.request.urlopen(req, timeout=float(os.environ.get("OMI_MOVE_CALL_S", "40")) + (said if said > 25 else 0)) as r:
        r.read()
    return {}


_entry: list[str] = []


def playlist_uri(name: str) -> str | None:
    """The playlist with exactly this name in Music Assistant's library (one, or none). Read only."""
    from .media import _ha
    if not _entry:
        _entry.extend(e["entry_id"] for e in _ha("GET", "/api/config/config_entries/entry") or [] if e.get("domain") == "music_assistant")
    r = _ha("POST", "/api/services/music_assistant/get_library?return_response",
            {"config_entry_id": _entry[0], "media_type": "playlist", "search": name, "limit": 50})
    hit = [i["uri"] for i in ((r or {}).get("service_response") or {}).get("items") or [] if str(i.get("name") or "").strip() == name.strip()]
    return hit[0] if len(hit) == 1 else None


def _position(s: dict) -> float:
    """Where the song is now: HA gives the place and the moment it was there."""
    from datetime import datetime
    p = float(_attr(s, "media_position") or 0)
    if s.get("state") == "playing":
        try:
            p += max(0.0, time.time() - datetime.fromisoformat(str(_attr(s, "media_position_updated_at"))).timestamp())
        except ValueError:
            pass
    return min(p, float(_attr(s, "media_duration") or p))


def queue_of(entity: str) -> dict | None:
    """Music Assistant's queue on this player: {items, current_index, current_item, shuffle_enabled, repeat_mode}. Read only; None = unreadable."""
    from .media import _ha
    try:
        r = _ha("POST", "/api/services/music_assistant/get_queue?return_response", {"entity_id": entity})
        q = ((r or {}).get("service_response") or {}).get(entity)
        return q if isinstance(q, dict) and isinstance(q.get("items"), int) else None
    except Exception:  # noqa: BLE001
        return None


def pickup_s() -> float:
    """A queue that stopped longer ago than this is not started again by "play my music in ..."."""
    return float(os.environ.get("OMI_PICKUP_H", "4")) * 3600


def _holds(s: dict) -> bool:
    """A stopped player still shows its song while its queue has one; an emptied queue shows none."""
    return bool(_attr(s, "media_content_id") or _attr(s, "media_title"))


def waiting(s: dict) -> int:
    """How many songs wait on this stopped player. Unreadable, but showing a song: 1."""
    q = queue_of(s["entity_id"])
    return q["items"] if q else int(_holds(s))


def left_off(states: list[dict]) -> tuple[list[dict], bool]:
    """Nothing plays: the Music Assistant queue he listened to last, wherever and however it was stopped. -> (players, too old).
    More than one only if nobody knows which. Empty if Spotify itself was last, or there is none."""
    from datetime import datetime

    from . import media
    m = media.last_music()
    if m and m["kind"] == "spotify":
        return [], False
    if m:
        s = next((x for x in states if x.get("entity_id") == m["entity"]), None)
        if s and s.get("state") in ("paused", "idle", "off", "on", "standby"):
            if waiting(s):
                return [s], time.time() - m["t"] > pickup_s()

    def when(s):
        try:
            return datetime.fromisoformat(str(s.get("last_changed"))).timestamp()
        except ValueError:
            return 0.0
    # not seen by us, or that player is empty now: a queue that waits somewhere else, by what Home Assistant shows
    held = sorted((s for s in media.ma_queues(states, "paused", "idle", "off", "standby") if _holds(s) and not (m and s["entity_id"] == m["entity"]) and waiting(s)), key=when, reverse=True)
    if not held:
        return [], False
    near = [s for s in held if when(held[0]) - when(s) < 60]
    return near, bool(when(held[0])) and time.time() - when(held[0]) > pickup_s()


OPEN_MAX, OPEN_AT = 0.80, 0.75  # a receiver that comes on louder than the first starts at the second; his own level there is 0.70 to 0.75


def sleeping(states: list[dict], cmd: dict) -> bool:
    """The place he named is a receiver that is off."""
    ma = _ma_player(states, cmd)
    return bool(ma) and not cmd.get("volume") and ma.get("state") == "off" and _attr(ma, "volume_level") is None and bool(int(_attr(ma, "supported_features") or 0) & 128)


def first_words(cmd: dict) -> str:
    """Said while the move runs."""
    from . import haact
    try:
        if sleeping(haact.states(max_age=600) or [], cmd):
            return f"Turning on the receiver {_at(cmd['name'])}."
    except Exception:  # noqa: BLE001
        pass
    return f"Moving the music to {cmd.get('name') or 'there'}."


RAISE = 0.10  # at most this much louder in one go, as in media.JUMP
_busy: set[str] = set()
_lock = threading.Lock()


class _Levels:
    """How loud a place is before the music comes: its own level now; off, the one he last used there; never seen, its usual one. Never the
    level of the room the music comes from. lower(): never above that; safe to repeat, at every look. settle(): once, at the end, also back up to it."""

    def __init__(self, ids, usual: float | None, get, call):
        self.get, self.call, self.usual = get, call, usual
        self.before = {e: self._level(e) for e in ids}

    @classmethod
    def of(cls, cmd: dict, ma: dict | None, get, call):
        if cmd.get("volume"):
            return cls([cmd["volume"][0]], cmd["volume"][1], get, call)
        if cmd["source"] == maqueues.PHONE:
            return cls([], None, get, call)  # his phone's volume is his own business
        return cls((list(_attr(ma, "group_members") or []) or [ma["entity_id"]]) if ma else [], None, get, call)

    def unknown(self) -> bool:
        """Nothing holds the loudness of a speaker here: it shows no level (it is off) and has no usual one. One that is gone can't play."""
        return self.usual is None and any(v is None and _state(self.get, e).get("state") != "unavailable" for e, v in self.before.items())

    def _level(self, e: str) -> float | None:
        from . import duck
        v = _attr(duck.corrected(_state(self.get, e)), "volume_level")
        return float(v) if isinstance(v, (int, float)) else None

    def _set(self, up: bool) -> None:
        for e, was in self.before.items():
            now, his = self._level(e), was if was is not None else volumes.last(e)
            if was is None and his is not None and his > OPEN_MAX:
                his = OPEN_AT  # it comes on now, and he may not expect that much
                volumes.given(e, OPEN_AT)
            want = his if his is not None else self.usual
            if now is None or want is None:
                continue
            if not up or his is None or self.usual is None and was is not None:
                want = min(want, now)  # only ever quieter
            want = round(want, 4)
            if abs(want - now) > 0.004:
                self.call("volume_set", e, {"volume_level": want})

    def lower(self) -> None:
        self._set(up=False)

    def settle(self) -> None:
        self._set(up=True)


# --- after the move: one watch at a time, and it only lowers
_watch_lock = threading.Lock()  # held for each look, so an ended watch does nothing any more
_watching: tuple[threading.Event, _Levels] | None = None
_heard = [0, ""]  # how many spoken music commands came so far, and the last one
_newest = 0  # the count at which the newest move began
_ended_by: dict[int, str] = {}  # count -> the command, for those that end a move: pause, stop, another move


_moving: list[_Levels] = []  # moves under way


def new_level(entity: str, level) -> None:
    """A volume he asked for while a move runs. For the receiver itself it becomes the level the move keeps to, at most RAISE higher than
    before, else the move would undo it. Spotify's own level can only lower that: it may be the phone's, at 90 %."""
    try:
        level = float(level)
    except (TypeError, ValueError):
        return
    from . import duck
    for lv in list(_moving):
        for e in lv.before:
            was = lv.before[e]
            if e in (entity, duck.volume_of(entity)):
                lv.before[e] = level if was is None else min(level, was + RAISE)
            elif entity == SPOTIFY and lv.usual is not None and was is not None:
                lv.before[e] = min(was, level + 0.02)  # Spotify and the receiver it plays on differ a little


def _watch(levels: _Levels) -> None:
    global _watching
    seconds, every = float(os.environ.get("OMI_MOVE_WATCH_S", "30")), float(os.environ.get("OMI_MOVE_WATCH_EVERY_S", "0.5"))
    if seconds <= 0 or not levels.before:
        return
    stop = threading.Event()

    def run():
        until = time.monotonic() + seconds
        while time.monotonic() < until and not stop.wait(every):
            with _watch_lock:
                if stop.is_set():
                    return
                _look(levels)
    with _watch_lock:
        if _watching:
            _watching[0].set()
        _watching = (stop, levels)
    threading.Thread(target=run, daemon=True, name="loudness-watch").start()


def _look(levels: _Levels) -> None:
    try:
        levels.lower()
    except Exception as e:  # noqa: BLE001 - the next look tries again
        print(f"[omi-music] loudness watch: {type(e).__name__}: {e}"[:200], flush=True)


def end_watch() -> None:
    """A new move or a volume command takes over. One last look first, so that "louder" counts from the right level, not from a jump."""
    global _watching
    with _watch_lock:
        if _watching and not _watching[0].is_set():
            _watching[0].set()
            _look(_watching[1])
        _watching = None


def heard(service: str) -> None:
    """Every spoken music command, quick or through the agent, as it arrives. Volume ends the watch; the rest stops a move that has not
    started to play yet. Pause and skip leave the watch alone: Spotify can still come on loud after them."""
    if service in ("volume_up", "volume_down", "volume_set", "volume_by"):
        end_watch()
    elif service not in ("mute", "unmute", "volume_mute"):
        with _lock:
            _heard[:] = [_heard[0] + 1, service]
            _note_end(service)


def _note_end(service: str) -> None:
    kind = service.removeprefix("media_")
    if kind in ("pause", "stop", "move"):
        _ended_by[_heard[0]] = kind
        for k in sorted(_ended_by)[:-20]:
            del _ended_by[k]


def execute(cmd: dict, *, device=None, turn_id=None, transcript=None, caller=None, get_state=None, states=None,
            sleep=time.sleep, waits=(2.0, 3.0, 4.0)) -> dict:
    """-> {handled, ok, spoken, error?, note?}. note: said even after "Moving the music ..." was. Never raises."""
    with _lock:
        if cmd["source"] in _busy:  # the same sentence heard twice
            return {"handled": True, "ok": True, "already": True, "spoken": "I'm still working on that."}
        _busy.add(cmd["source"])
    global _newest
    box: dict = {}  # "levels": what to watch, once something may have started to play
    n = -1
    try:
        with _lock:  # an earlier move that has not started yet gives way
            _heard[:] = [_heard[0] + 1, "move"]
            _note_end("move")
            n = _newest = _heard[0]
        end_watch()
        r = _move(cmd, device, turn_id, transcript, caller, get_state or _default_get_state, states, sleep, waits, n, box)
        if r.get("ok") and r.get("entities") and n == _newest:
            _moved.update(to=r["entities"][0], old=box.get("old") or (), t=time.time())
        return {"handled": True, **r}
    except Exception as e:
        return {"handled": True, "ok": False, "spoken": "Couldn't move the music.",
                "error": f"{type(e).__name__}: {e}"[:200]}
    finally:
        if box.get("moving") in _moving:
            _moving.remove(box["moving"])
        if "levels" in box and n == _newest:  # else the newer move has the watch
            _watch(box["levels"])
        with _lock:
            _busy.discard(cmd["source"])


def _move(cmd, device, turn_id, transcript, caller, get_state, states, sleep, waits, n, box) -> dict:
    from . import duck, haact, media

    def c(svc, eid, data=None, domain="media_player", how=None):
        return haact.call(domain, svc, data or {}, entities=[eid], path="fast", device=device,
                          turn_id=turn_id, transcript=transcript, caller=caller or how)

    def start(*a) -> dict:
        """A call after which music may play at the target, now or later, whatever it answers."""
        had = "levels" in box
        box["levels"] = levels
        r = c(*a)
        if r.get("gated") and not had:  # not sent
            box.pop("levels")
        return r

    def plays(eid, ok=lambda s: True, tries=6, every=1.0, or_there=False):
        """Playing at two looks in a row: a player can say "playing" for a moment before it gives up."""
        n = 0
        levels.lower()  # Spotify brings its own volume along: 50 -> 76 for some seconds on 2026-12-24
        for _ in range(tries):
            for _ in range(2):
                sleep(every / 2)
                levels.lower()
            s = _state(get_state, eid)
            good = s.get("state") == "playing" and ok(s)
            if not good and or_there and ma:  # Home Assistant asks Spotify every 30 s only; the player itself shows it at once
                t = _state(get_state, ma["entity_id"])
                good = t.get("state") == "playing" and (_attr(t, "app_id") == "spotify" or _attr(t, "source") == "Spotify")
            n = n + 1 if good else 0
            if n == 2:
                return True
        return False
    def until(ok, most: float) -> None:
        """Wait for Spotify to show it, `most` seconds at the longest; the check after it decides."""
        for _ in range(max(1, int(most / 0.25))):
            if ok(_state(get_state, SPOTIFY)) or _heard[0] != n:
                return
            sleep(0.25)
    duck.release_for_volume(device)  # the old room back to its level first; the new one has its own
    s = _state(get_state, SPOTIFY)
    try:
        st = after_move((states or haact.states)(max_age=0) or [])
    except Exception:  # noqa: BLE001 - then only the Spotify way is open
        st = []
    box["old"] = {x["entity_id"] for x in st if x.get("state") == "playing" and str(x.get("entity_id")).startswith("media_player.")}
    ma, where = _ma_player(st, cmd), _at(cmd["name"])
    levels = _Levels.of(cmd, ma, get_state, c)
    box["moving"] = levels
    _moving.append(levels)

    def left(entity: str, source: str | None = None) -> str:
        """The start failed: what plays now? It only looks. Nothing is started again: he may have paused it or picked another place
        meanwhile, which can't be told from a failure, and Spotify could come on loud in the wrong room."""
        now = _state(get_state, entity)
        if now.get("state") in (None, "unavailable", "unknown") or _newest != n:  # unreadable, or a newer move is at it
            return ""
        if now["state"] != "playing" or entity == SPOTIFY and media.is_feed(now):
            return " The music has stopped."
        if entity != SPOTIFY or _attr(now, "source") == source:
            return " It's still playing where it was."
        return "" if _base(_attr(now, "source")) == _base(cmd["source"]) else " Spotify is playing somewhere else now."
    def ended() -> str | None:
        """He paused, stopped or moved it somewhere else since this move began."""
        return next((v for k, v in sorted(_ended_by.items(), reverse=True) if k > n), None)

    def given_up() -> dict | None:
        """It does not play there, and that is what he asked for: no failure, and nothing to tell him."""
        why = {"pause": "You said pause", "stop": "You said stop", "move": "You asked for another place"}.get(ended() or "")
        return {"ok": False, "stopped": True, "known": True, "error": f"ended by {ended()}", "spoken": f"{why}, so I left it at that."} if why else None

    def overtaken() -> dict | None:
        """A music command came in since this move began: don't start it any more."""
        if _heard[0] == n:
            return None
        why = {"pause": "You said pause", "stop": "You said stop"}.get(_heard[1].removeprefix("media_"), "Another music command came in")
        return {"ok": False, "stopped": True, "known": bool(ended()), "error": f"stopped: {_heard[1]} came in", "spoken": f"{why}, so I didn't start it {where}."}
    was_playing = s.get("state") == "playing" and not media.is_feed(s)
    spotify_left = lambda: left(SPOTIFY, _attr(s, "source")) if was_playing else ""  # noqa: E731
    refused = {"ok": False, "gated": True, "error": "approval needed", "spoken": (  # noqa: E731
        f"Playing {where} goes through Music Assistant, and from this speaker that needs your OK first. I didn't move it. Your phone can do it.")}
    done = {"ok": True, "spoken": f"Music moved to {cmd['name']}." if cmd["name"] != "downstairs" else "Music moved downstairs.", "source": cmd["source"]}
    too_open = {"ok": False, "error": "level unknown", "spoken": (  # noqa: E731
        f"I can't see how loud {cmd['name']} is set while it's off, so it could start very loud. I left the music alone. Turn it on first, then ask me again.")}
    failed = lambda err: {"ok": False, "error": err, "spoken": (  # noqa: E731
        f"Music Assistant couldn't start it {where}. Spotify sometimes refuses it for a few minutes after another device was paused, so try again shortly.")}

    def wake_up() -> dict | None:
        """A receiver that is off shows no level: on first, then look, and only then the music. None = go on."""
        dark = [e for e, v in levels.before.items() if v is None and _state(get_state, e).get("state") != "unavailable"]
        able = [e for e in dark if int(_attr(_state(get_state, e), "supported_features") or 0) & 128]
        if len(able) < len(dark):
            return too_open
        for e in able:
            r = c("turn_on", e)
            if r.get("gated"):
                return {**refused, "spoken": f"Turning on the receiver {where} needs your OK from this speaker, so I didn't move the music. Your phone can do it."}
        for _ in range(int(float(os.environ.get("OMI_POWER_ON_S", "20")) * 2)):
            if gone := overtaken():
                return gone
            for e in able:
                levels.before[e] = levels._level(e)
            if None not in levels.before.values():
                break
            sleep(0.5)
        else:
            return {"ok": False, "error": "no level after turn_on", "spoken": f"The receiver {where} didn't come on, so I left the music alone."}
        for e in able:
            his = volumes.last(e)
            want = levels.before[e] if his is None else his
            if want > OPEN_MAX:
                want = OPEN_AT
                volumes.given(e, OPEN_AT)
            if abs(want - levels.before[e]) > 0.004:
                c("volume_set", e, {"volume_level": want})
            levels.before[e] = want
        return None

    def replaces(eid: str) -> str:
        """Another queue waits in that room: moving this one there ends it, and he is told."""
        q = queue_of(eid)
        n = q["items"] if q else 0
        return f" That replaced the {n} songs that were waiting there." if n > 1 else " That replaced the song that was waiting there." if n else ""

    def carried(had: dict | None) -> str | None:
        """Everything that was queued comes along. What to say if it didn't."""
        got = queue_of(ma["entity_id"]) if had else None
        if not got:
            return None
        name = lambda q: str((q.get("current_item") or {}).get("name") or "") if isinstance(q.get("current_item"), dict) else ""  # noqa: E731
        print(f"[omi-music] queue: {had['items']} songs at {had.get('current_index')} -> {got['items']} at {got.get('current_index')}, shuffle {had.get('shuffle_enabled')} -> "
              f"{got.get('shuffle_enabled')}, repeat {had.get('repeat_mode')} -> {got.get('repeat_mode')}, same song {name(had) == name(got)}", flush=True)
        if got["items"] < had["items"]:
            return f"Playing {where}, but only {got['items']} of the {had['items']} queued songs came along."
        return None

    def whole_queue(q: dict, dest: dict) -> dict:
        """The queue `q`, by Music Assistant itself: same songs, same song, same place. "Moved" only after looking."""
        eid = ma["entity_id"] if ma else "media_player." + re.sub(r"\W+", "_", maqueues.PHONE.lower())
        here = q["queue_id"] == dest["queue_id"]
        if here and q.get("state") == "playing":
            return {"ok": True, "already": True, "spoken": f"Already playing {where}."}
        if levels.unknown() and (no := wake_up()):
            return no
        if gone := overtaken():
            return gone
        now = lambda: maqueues.find(maqueues.read(), queue_id=dest["queue_id"])  # noqa: E731
        waiting = 0 if here else int(dest.get("items") or 0)
        lost = f" That replaced the {waiting} songs that were waiting there." if waiting > 1 else " That replaced the song that was waiting there." if waiting else ""
        spotify = was_playing
        if spotify:  # the same song in two places: this one has the whole queue
            if c("media_pause", SPOTIFY).get("gated"):
                return refused
            until(lambda x: x.get("state") != "playing", waits[0])
        had, t0 = {**q, "at": maqueues.position(q)}, time.time()
        if here:
            r = start("media_play", eid, {}, "media_player", maqueues.sender("player_queues/play", queue_id=q["queue_id"]))
        else:
            r = start("transfer_queue", eid, {"source_player": q.get("display_name"), "auto_play": True}, "music_assistant",
                      maqueues.sender("player_queues/transfer", source_queue_id=q["queue_id"], target_queue_id=dest["queue_id"], auto_play=True))
        if r.get("gated"):
            return refused
        there = None
        for k in range(12):  # an error can come although it did arrive
            there = now() or there
            if there and int(there.get("items") or 0) >= had["items"]:
                break
            if not r.get("ok") and k > 3 or overtaken():
                break
            sleep(0.5)
            levels.lower()
        src = None if here or r.get("ok") else maqueues.find(maqueues.read(), queue_id=q["queue_id"])  # an error, and as many songs there: perhaps they were there before
        arrived = bool(there) and int(there.get("items") or 0) > 0 and (here or r.get("ok") or int(there["items"]) >= had["items"] and src is not None and not maqueues.held(src))
        if arrived and ma:
            media._played("ma", eid)
        look = get_state if ma and not phone else lambda e: maqueues.as_state(now())
        playing = False
        if r.get("ok") or arrived:
            count = 0
            for _ in range(20):
                for _ in range(2):
                    sleep(0.5)
                    levels.lower()
                count = count + 1 if _state(look, eid).get("state") == "playing" else 0
                if count == 2:
                    playing = True
                    break
        if not playing:
            if gone := given_up():
                return gone
            back = maqueues.find(maqueues.read(), queue_id=q["queue_id"]) or {}
            more = (" The whole queue is there now, but it doesn't play. Say play, or start it in the app." if arrived and not here else " It's still playing where it was." if back.get("state") == "playing" else
                    " Your queue is still where it was." if maqueues.held(back) else " And the queue isn't where it was any more, so look in the app." if back else "") + (" Spotify is paused." if spotify else "")
            return {"ok": False, "error": r.get("error") or "target not playing", "spoken": f"Music Assistant couldn't {'start' if here or arrived else 'move'} it {where if here or arrived else _to(cmd['name'])}.{more}{lost if arrived else ''}"}
        levels.settle()
        got = now()
        print(f"[omi-music] queue by Music Assistant: {had['items']} songs at {had.get('current_index')} -> {(got or {}).get('items')} at {(got or {}).get('current_index')}, "
              f"{had['at']:.0f} s -> {maqueues.position(got) if got else -1:.0f} s", flush=True)
        if here:
            return {**done, "spoken": f"Playing {where}.", "service": "media_player.media_play", "entities": [eid]}
        short = maqueues.came_along(had, got, time.time() - t0)
        text = f"Playing {where}{short or ''}.{lost}" if short or lost else done["spoken"]
        return {**done, "spoken": text, **({"note": text} if short or lost else {}), "service": "music_assistant.transfer_queue", "entities": [eid], "queue": {
            "songs": (got or {}).get("items"), "of": had["items"], "song": maqueues.song(got or {}), "checked": bool(got)}}

    # 0. what Music Assistant itself says, also about players that Home Assistant doesn't show
    qs, phone = maqueues.read(), cmd["source"] == maqueues.PHONE
    dest = maqueues.of_player(qs, ma, MA_NAME.get(_base(cmd["source"]), cmd["source"])) if qs else None
    if phone and not (dest["available"] if dest else ma):
        return {"ok": False, "error": "phone not connected", "spoken": "Your phone isn't connected to Music Assistant, so I left the music where it is. Open the Music Assistant app on it, then ask me again."}
    if qs is not None:
        found, old = maqueues.pick(qs, s, was_playing, media.last_music(), pickup_s())
        if len(found) > 1:
            names = " and ".join(str(q.get("display_name")) for q in found[:3])
            return {"ok": False, "error": "several queues", "spoken": f"Music is {'playing' if found[0].get('state') == 'playing' else 'waiting'} in more than one place: {names}. I moved nothing."}
        if found and old:
            return {"ok": False, "error": "queue too old", "spoken": (
                f"Your last queue stopped more than {pickup_s() / 3600:g} hours ago, so I didn't start it. Tell me what to play, or start it in the app.")}
        if found:
            if not dest or not dest.get("available") or not ma and not phone:
                return {"ok": False, "error": "no such Music Assistant player", "spoken": f"Music Assistant can't reach {cmd['name']} right now, so I left the music where it is."}
            return whole_queue(found[0], dest)
        if phone and s.get("state") not in ("playing", "paused"):
            return {"ok": False, "error": "nothing to carry over", "spoken": "I can't find any music to move to your phone. Name a song or a playlist."}

    # 1. Music Assistant's own queue: the one that plays, else the one he listened to last, also long after a pause
    queue = [] if was_playing or qs is not None else media.ma_queues(st, "playing")
    if not queue and not was_playing and qs is None:
        queue, old = left_off(st)
        if queue and old:
            return {"ok": False, "error": "queue too old", "spoken": (
                f"Your last queue stopped more than {pickup_s() / 3600:g} hours ago, so I didn't start it. Tell me what to play, or start it in the app.")}
    if len(queue) > 1:
        return {"ok": False, "error": "several queues", "spoken": (media.several(st) or "Music is paused in more than one place.") + " I moved nothing."}
    if queue:
        if not ma:
            return {"ok": False, "error": "no such Music Assistant player", "spoken": f"Music Assistant can't reach {cmd['name']} right now, so I left the music where it is."}
        if queue[0]["entity_id"] == ma["entity_id"] and queue[0]["state"] == "playing":
            return {"ok": True, "already": True, "spoken": f"Already playing {where}."}
        if levels.unknown() and (no := wake_up()):
            return no
        src_id = queue[0]["entity_id"]
        had, lost = queue_of(src_id), ""
        if src_id == ma["entity_id"]:  # paused right there: nothing to move
            r = start("media_play", src_id)
        else:
            there = queue_of(ma["entity_id"]) or {}
            same = bool(had and had.get("queue_id")) and there.get("queue_id") == had["queue_id"]  # a player of the group shows the group's own queue
            lost = "" if same else replaces(ma["entity_id"])
            r = start("transfer_queue", ma["entity_id"], {"source_player": src_id, "auto_play": True}, "music_assistant", _slow_call)
            there = queue_of(ma["entity_id"]) if not r.get("ok") and not r.get("gated") else None
            if r.get("ok") or there and had and there["items"] >= had["items"] and not (queue_of(src_id) or had)["items"]:  # an error, but it did arrive
                media._played("ma", ma["entity_id"])  # the queue is there now, whether it starts or not: "try again" must find it
            else:
                lost = ""
        if r.get("gated"):
            return refused
        if not r.get("ok") or not plays(ma["entity_id"], tries=20):
            if gone := given_up():
                return gone
            return {"ok": False, "error": r.get("error") or "target not playing", "spoken": f"Music Assistant couldn't move it {_to(cmd['name'])}.{left(src_id)}{lost}"}
        levels.settle()
        if src_id == ma["entity_id"]:
            return {**done, "spoken": f"Playing {where}.", "service": "media_player.media_play", "entities": [src_id]}
        short = carried(had) or (f"Playing {where}." if lost else "")
        return {**done, **({"spoken": short + lost, "note": short + lost} if short else {}), "service": "music_assistant.transfer_queue", "entities": [ma["entity_id"]]}

    # 2. Spotify itself
    srcs = _attr(s, "source_list") or []
    src = next((x for x in srcs if x == cmd["source"]), None) or next((x for x in srcs if _base(x) == _base(cmd["source"])), None)
    if src and _attr(s, "source") == src and s.get("state") == "playing":
        return {"ok": True, "already": True, "spoken": f"Already playing {where}."}
    if (src or not srcs) and not media.is_feed(s) and not phone:  # a feed is no playback of its own; what it was fetching goes the third way
        src, asleep = src or cmd["source"], bool(ma) and sleeping(st, cmd)
        if asleep and (no := wake_up()):
            return no
        if s.get("state") == "playing":
            c("media_pause", SPOTIFY)
            until(lambda x: x.get("state") != "playing", waits[0])
        r = start("select_source", SPOTIFY, {"source": src})
        if not r.get("ok"):
            return {"ok": False, "spoken": "Couldn't reach Spotify." + spotify_left(), "error": r.get("error")}
        until(lambda x: _attr(x, "source") == src, waits[1])
        if gone := overtaken():
            return gone
        got = _attr(_state(get_state, SPOTIFY), "source")
        if got != src:
            return {"ok": False, "spoken": f"Spotify didn't switch to {cmd['name']}." + spotify_left(), "error": f"source is {got!r}"}
        levels.lower()
        if gone := overtaken():
            return gone
        r = start("media_play", SPOTIFY)
        if not plays(SPOTIFY, lambda x: _attr(x, "source") == src, tries=40 if asleep else 12, or_there=True):
            if gone := given_up():
                return gone
            return {"ok": False, "spoken": f"Spotify wouldn't start {where}." + (spotify_left() or " Say play, or start it in the app."),
                    "error": r.get("error") or "not playing after play"}
        for _ in range(int(waits[2] * 2) if cmd.get("volume") else 0):  # Spotify's own volume can come late
            sleep(0.5)
            levels.lower()
        levels.settle()
        now = _state(get_state, SPOTIFY)  # Spotify itself keeps list, order, shuffle and repeat when the device changes
        short = "Only this song came along, though: Spotify shows no list any more." if _attr(s, "media_playlist") and _attr(now, "source") == src and _attr(now, "media_title") and not _attr(now, "media_playlist") else ""
        return {**done, **({"spoken": f"Playing {where}. {short}", "note": f"Playing {where}. {short}"} if short else {}),
                "service": "media_player.select_source", "entities": [SPOTIFY], "source": src}

    # 3. the same thing through Music Assistant
    if not ma:
        return {"ok": False, "error": "source not in source_list", "spoken": f"I can't reach {cmd['name']} from Spotify, and Music Assistant doesn't have it right now."}
    track, title = str(_attr(s, "media_content_id") or ""), _attr(s, "media_title")
    if s.get("state") not in ("playing", "paused") or not re.fullmatch(r"spotify:track:\w+", track):
        return {"ok": False, "error": "nothing to carry over", "spoken": f"Spotify can't see {cmd['name']}, and I don't know what to play there. Name a song or a playlist."}
    if levels.unknown() and (no := wake_up()):
        return no
    ways, name = [(track, "track", None)], _attr(s, "media_playlist")
    try:
        uri = playlist_uri(name) if name else None
    except Exception:  # noqa: BLE001
        uri = None
    if uri:
        ways.insert(0, (uri, "playlist", track.rsplit(":", 1)[1]))
    levels.lower()
    err, lost = None, replaces(ma["entity_id"])
    for media_id, kind, first in ways:
        r = start("play_media", ma["entity_id"], {"media_id": media_id, "media_type": kind, "enqueue": "replace", **({"start_item": first} if first else {})},
              "music_assistant", _slow_call)
        if r.get("gated"):
            return refused
        levels.lower()
        if r.get("ok"):
            break
        err = r.get("error")  # the playlist may no longer hold this song: then the song alone
    if not r.get("ok") or not plays(ma["entity_id"], lambda x: not title or _attr(x, "media_title") == title, tries=20):
        gone = given_up()
        if gone and ended() != "move":
            return gone  # paused there: "resume" goes on with it
        c("media_stop", ma["entity_id"])  # it must not start by itself later
        if gone:
            return gone
        f = failed(err or "target not playing")
        return {**f, "spoken": f["spoken"] + spotify_left() + (lost if r.get("ok") else "")}
    levels.settle()
    now = _state(get_state, SPOTIFY)
    if now.get("state") == "playing" and not media.is_feed(now) and _attr(now, "source") == _attr(s, "source"):
        c("media_pause", SPOTIFY)  # the old place, if it did not stop by itself
    if kind == "playlist":  # the list came along: so do shuffle and repeat
        if _attr(s, "shuffle") is True:
            c("shuffle_set", ma["entity_id"], {"shuffle": True})
        if _attr(s, "repeat") in ("one", "all"):
            c("repeat_set", ma["entity_id"], {"repeat": _attr(s, "repeat")})
    pos, sought = _position(s if s.get("state") == "paused" or _attr(now, "media_content_id") != track or media.is_feed(now) else now), True
    if pos >= 15:
        sought = c("media_seek", ma["entity_id"], {"seek_position": round(pos, 1)}).get("ok") and plays(ma["entity_id"])
        if not sought and _state(get_state, ma["entity_id"]).get("state") != "playing":
            if gone := given_up():
                return gone
            c("media_stop", ma["entity_id"])
            f = failed("stopped after seek")
            return {**f, "spoken": f["spoken"] + spotify_left()}
    note = " ".join(x for x in ("Only this song, though: I couldn't take the rest of the list along." if kind == "track" else "",
                                "It starts from the beginning of the song." if not sought else "", lost.strip()) if x)
    text = f"Playing {where}, through Music Assistant." + (f" {note}" if note else "")
    return {**done, "spoken": text, **({"note": text} if note else {}), "service": "music_assistant.play_media", "entities": [ma["entity_id"]], "carried": kind}


def for_agent(r: dict, asked_aloud: bool) -> dict:
    """The result as an agent reads it. "spoken": "Music moved downstairs." looked as if that had been said: the agent kept quiet, the music had moved, and all he
    heard was "Still working on it" (2026-12-25 15:03)."""
    if not asked_aloud or not r.get("spoken"):
        return r
    return {**{k: v for k, v in r.items() if k not in ("spoken", "handled")}, "say": r["spoken"], "note": "NOT SAID YET, nobody has heard this. Say it now with speak, on the speaker that asked."}
