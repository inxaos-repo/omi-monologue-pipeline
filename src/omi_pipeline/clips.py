"""Commands for a player that is saying an announcement of ours. Music Assistant throws pause, play, skip and previous away while one plays, and still reports success
(players/helpers.py, ignored_while_announcing; found 2026-12-25). So they are held until it is over, sent then, and only then confirmed. "Stop" works by itself:
Music Assistant carries it out after the announcement.
"""
from __future__ import annotations

import os
import threading
import time

HELD = {"media_play", "media_pause", "media_play_pause", "media_next_track", "media_previous_track"}
_STATE = {"media_play", "media_pause", "media_play_pause", "media_stop", "turn_off", "turn_on", "toggle", "play_media", "transfer_queue", "select_source"}  # what comes later replaces what waits
_cv = threading.Condition()
_waiting: list[list] = []  # held commands: [what it waits for], until sent or dropped
_playing: list[dict] = []  # {player, most: until when at the very most, seq}
_n = 0  # counts the commands that say what plays
_last: dict[str, int] = {}  # entity -> the latest of them
_stopped: dict[str, tuple[int, float]] = {}  # entity -> the pause or stop that worked last: (its number, when)
_over_pause: dict[str, dict] = {}  # player -> {n, until}: a clip on a player that is paused
LAG_S = 1.5  # Home Assistant may still show the clip as "playing" for a moment


def is_clip(domain: str, service: str, data: dict) -> bool:
    return domain == "music_assistant" and service == "play_announcement" or domain == "media_player" and service == "play_media" and bool(data.get("announce"))


def number(entities: list[str]) -> int:
    """The latest command for any of these."""
    with _cv:
        return max((_last.get(e, 0) for e in entities), default=0)


def stopped(entities: list[str], n: int) -> None:
    """A pause or stop, number n, worked."""
    with _cv:
        _stopped.update({e: (n, time.time()) for e in entities})


def just_stopped(player: str, volume: str, within: float) -> int | None:
    """Bob paused or stopped this player a moment ago, and nothing was sent to it or its receiver since. -> the number of that command"""
    with _cv:
        n, t = _stopped.get(player, (0, 0.0))
        return n if n and time.time() - t <= within and max(_last.get(player, 0), _last.get(volume, 0)) <= n else None


def view(s: dict | None) -> dict | None:
    """While a clip plays on a paused player, Home Assistant says "playing". The music isn't, and "resume" must not hear that it is."""
    if not s or not _over_pause or s.get("state") != "playing":
        return s
    e = s.get("entity_id")
    with _cv:
        o = _over_pause.get(e)
        if not o:
            return s
        speaking = any(c is o["clip"] for c in _playing) and o["clip"]["most"] > time.time()
        if not speaking and (time.time() > o["until"] or _last.get(e, 0) > o["n"]):  # over, or the music was started again
            _over_pause.pop(e)
            return s
    return {**s, "state": "paused"}


def begin(players: list[str], data: dict, after: tuple[int, list[str]] | None = None) -> list[dict] | None:
    """after = (n, entities): the clip belongs to pause number n, and None comes back if one of these got another command since. Checked and noted in one go, so a
    "resume" comes either before the clip, and it isn't sent, or after it, and waits for its end."""
    most = time.time() + float(os.environ.get("OMI_HASS_SLOW_S", "42")) + len(str(data.get("message") or "")) / 9 + 5
    new = [{"player": p, "most": most, "seq": 0} for p in players]
    with _cv:
        if after:
            if max((_last.get(e, 0) for e in after[1]), default=0) > after[0]:
                return None
            for c in new:
                _over_pause[c["player"]] = {"clip": c, "n": after[0], "until": most + LAG_S}
        _playing.extend(new)
    return new


def end(clips: list[dict], unknown: bool = False, text: str = "") -> None:
    """unknown = no answer in time: it may still be playing, for as long as its words take."""
    with _cv:
        for c in clips:
            if unknown:
                c["most"] = min(c["most"], time.time() + 6 + len(text) / 9)
            else:
                _playing[:] = [x for x in _playing if x is not c]
            if (o := _over_pause.get(c["player"])) and o["clip"] is c:
                o["until"] = (c["most"] if unknown else time.time()) + LAG_S
        _cv.notify_all()


def _on(players: list[str]) -> list[dict]:  # under _cv
    """The clips that these players, or a group they belong to, are saying."""
    now = time.time()
    _playing[:] = [c for c in _playing if c["most"] > now]
    if not _playing:
        return []
    from . import haact
    groups = {s.get("entity_id"): set((s.get("attributes") or {}).get("group_members") or []) for s in haact._states_cache.get("states") or [] if str(s.get("entity_id")).startswith("media_player.")}
    return [c for c in _playing if any(c["player"] == p or c["player"] in groups.get(p, ()) or p in groups.get(c["player"], ()) for p in players)]


def _behind(players: list[str]) -> list[dict]:  # under _cv
    """The clips of a player whose receiver is named: switched off there, it is off."""
    from . import duck
    return [c for c in _playing if c["player"] not in players and duck.volume_of(c["player"]) in players]


def _off(player: str) -> bool:
    """The player's receiver has been switched off since, by whatever route: a skip would switch it on again."""
    from . import duck
    e = duck.volume_of(player)
    s = duck._get(e) if e != player else None
    return bool(s) and s.get("state") in ("off", "standby")


def arrive(players: list[str], service: str) -> list[tuple[dict, int]]:
    """A command came in. -> what it has to wait for"""
    global _n
    with _cv:
        if service in _STATE | HELD:
            _n += 1
            _last.update({p: _n for p in players})
        on = _on(players)
        for c in on + _behind(players):
            if service in _STATE:
                c["seq"] += 1
                _cv.notify_all()
        held = [(c, c["seq"]) for c in on] if service in HELD else []
        if held:
            _waiting.append(held)
        return held


def done(held: list) -> None:
    """Sent, or dropped."""
    with _cv:
        _waiting[:] = [h for h in _waiting if h is not held]
        _cv.notify_all()


def let_through(player: str, most: float = 5.0) -> bool:
    """Before the next clip: commands that waited for the last one go first, or they would be thrown away after all. True = there were some."""
    until = time.monotonic() + most
    with _cv:
        mine = lambda: any(c["player"] == player for h in _waiting for c, _ in h)  # noqa: E731
        if not mine():
            return False
        while mine() and (left := until - time.monotonic()) > 0:
            _cv.wait(left)
        return True


def wait(held: list[tuple[dict, int]], most: float | None = None) -> str:
    """-> free | replaced (he said something else for that player since) | waiting (`most` seconds are over)"""
    end_ = time.monotonic() + most if most is not None else None
    with _cv:
        while True:
            if any(c["seq"] != n for c, n in held):
                return "replaced"
            now = time.time()
            left = max((c["most"] - now for c, _ in held if any(c is x for x in _playing)), default=0)
            if left <= 0:
                break
            if end_ is not None:
                if (rest := end_ - time.monotonic()) <= 0:
                    return "waiting"
                left = min(left, rest)
            _cv.wait(min(left, 1.0))
        mine = {id(c) for c, _ in held}
        turn = time.monotonic() + 10  # "pause", then "skip": in the order he said them
        while (h := next((h for h in _waiting if any(id(c) in mine for c, _ in h)), held)) is not held and (left := turn - time.monotonic()) > 0:
            _cv.wait(left)
    time.sleep(float(os.environ.get("OMI_CLIP_AFTER_S", "0.3")))  # Music Assistant puts the volume back first
    return "replaced" if any(c["seq"] != n for c, n in held) or any(_off(c["player"]) for c, _ in held) else "free"


def reset() -> None:  # tests
    with _cv:
        _playing.clear()
        _waiting.clear()
        _last.clear()
        _stopped.clear()
        _over_pause.clear()
        _cv.notify_all()
