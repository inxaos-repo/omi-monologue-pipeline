"""Duck the playing HA media_player while a wake turn runs (OMI_DUCK, default on; =0 disables).

on_wake() fires on the first wake-turn chunk the server sees: it never blocks (background thread),
uses only the cached HA states (or one single-entity GET of the preferred player; never a full
/api/states fetch), lowers volume to OMI_DUCK_RATIO (0.2) x current and remembers the original.

There is one dip per player, held by every device that is talking; the last one to finish restores it. Restored on every end
of a turn: played, timed out, failed, or over without speech. OMI_DUCK_MAX_S (20 s, 60 s in all) is the net under that; it waits while an answer is still being said. A
restore that fails is tried again, and dips are kept in $OMI_INTAKE_DIR/ducks.json so a restart doesn't leave the music low.

HA is slow to show a new volume (Spotify: seconds), so its reading is not trusted blindly: a state older than Bob's own last
volume command, or one that still shows the level from before it, says nothing. Only a level that is neither the dip nor the
original means that someone else changed it, and then it is left alone. The volume never goes above the level before the dip.

A player whose loudness is set elsewhere (a receiver behind a Music Assistant player) is named in OMI_VOLUME_OF:
{"media_player.<plays>": "media_player.<has the volume>"}.

A volume, source or room change in a turn restores first and then runs (haact.call -> release_for_volume), so it starts from
the real level and nothing undoes it afterwards.
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
from datetime import datetime
from pathlib import Path

NEAR = 0.015                        # rounding; more would swallow a small change by hand
TOL = 0.028                         # our own levels come back changed: 0.14 was sent, the receiver made 0.1375 (11 of 80) of it, Music Assistant read 0.13 and
                                    # put that back, and it became 0.125. Two steps of 80 (2026-12-25 16:55: taken for his knob, and the music stayed down)
NET_S, NET_BELOW = 15.0, 0.10       # the net: so long after an answer, this far below his level = stuck
RETRY_S = (2, 5, 15, 30, 60)        # then every RETRY_LATE_S while the dip is younger than KEEP_S (HA is down)
RETRY_LATE_S, KEEP_S = 60, 3600
LOOK_S = (2, 2, 4, 6)               # after a restore: when to look whether the player really came back
OWNS_VOLUME = {"volume_set", "volume_up", "volume_down", "volume_mute", "select_source", "join", "unjoin"}

_lock = threading.RLock()           # the tables below
_ios: dict[str, threading.RLock] = {}  # entity -> one volume change at a time there, so a restore can't overtake its dip


def _io(entity: str) -> threading.RLock:
    with _lock:
        return _ios.setdefault(entity, threading.RLock())


_dips: dict[str, dict] = {}         # entity -> {entity, orig, level, holders, t, timer}
_owed: dict[str, dict] = {}         # entity -> dip whose restore has not worked yet
_known: dict[str, dict] = {}        # entity -> {level, prev, at, seen}: Bob's last volume command; seen = HA has shown it
_seen: dict[str, int] = {}          # device -> last wake_ms handled (one duck per wake)
_own = threading.local()            # .on while duck itself calls HA
_caller = None                      # tests: haact caller override
_getter = None                      # tests: entity state getter override


# --- which levels are Bob's own -----------------------------------------------------------------
_after: dict[str, dict] = {}        # entity -> {orig: his level, levels: Bob's own, end}: the last dip or answer there, until he changes the volume himself


def _levels(d: dict) -> list[float]:
    """What Bob has set for this dip: listening, before the clip, his voice."""
    return [d[k] for k in ("level", "before", "ours") if d.get(k) is not None]


def _bobs(v: float | None, levels: list[float]) -> bool:
    return v is not None and any(abs(v - x) <= TOL for x in levels)


def _over(d: dict) -> None:  # under _lock
    a = _after[d["entity"]] = {"entity": d["entity"], "orig": d["orig"], "levels": _levels(d), "end": time.time(), "clip": d.get("ours") is not None}
    _later(_env("OMI_DUCK_NET_S", NET_S), _net, a)


LATE_S = 10.0  # so long after an answer its player may still put a level back
_hand: dict[str, float] = {}         # entity -> when he last changed the volume himself, outside a dip


def _foreign(d: dict, v: float | None) -> bool:  # under _lock
    """In this dip: a level that is neither one of Bob's (of this answer, or of the one before if that ended less than 10 s ago: a player can answer late) nor
    the one from before. Once he has turned it in this dip, every further step is his, also one that passes a level of Bob's. Not once a clip has been sent:
    then the receiver is at Bob's voice, and a second answer that is queued would take that for his (20 became 17, 70 became 75)."""
    if v is not None and _on_its_way(d["entity"], v):
        return False
    if v is not None and d.get("turned") == "fade" and not d.get("sent"):
        return abs(v - d["level"]) > EXACT and abs(v - d["orig"]) > 0.001
    if v is None or d.get("turned") is True and not d.get("sent"):
        return v is not None and abs(v - d["orig"]) > 0.001
    a = _after.get(d["entity"]) or {}
    return abs(v - d["orig"]) > NEAR and not _bobs(v, _levels(d) + (a["levels"] if a and time.time() - a["end"] <= LATE_S else []))


# --- the way down as a short fade: one big step (58 -> 30) sounds like a dropout on the receiver (Damon, 2026-12-25) ----
WAIT_S = 3.0                         # so long after the last step Home Assistant may still report one
EXACT = 0.0063                       # half a step of 80: a report is one of our steps, or it isn't
_fades: dict[str, dict] = {}         # entity -> {on, stop, sent: [(level, when)], seen: the last one reported}


def _pending(entity: str) -> dict | None:  # under _lock
    """The fade there, while reports of its steps are still to come."""
    f = _fades.get(entity)
    return f if f and (f["on"] or f["seen"] < len(f["sent"]) - 1) and time.time() - f["sent"][-1][1] <= WAIT_S else None


def _on_its_way(entity: str, v: float) -> bool:
    """What Home Assistant shows is only a step of a fade: not a level of his, and not where the player is by now."""
    with _lock:
        f = _pending(entity)
        return bool(f) and (f.get("his") is None or abs(v - f["his"]) > EXACT) and any(abs(v - x) <= EXACT for x, _ in f["sent"])


def _cut(entity: str) -> None:
    with _lock:
        if (f := _fades.get(entity)) and not f.get("cmd"):  # what he asked for is finished first
            f["stop"].set()


def _conf(entity: str) -> dict | None:
    """How our own changes go at this player: {"of": 80, "fade": 4 (largest step), "fade_ms": 30, "fade_most_ms": 500, "ask_ms": 1000 (a big change he asks for; none
    = one step)}. The receiver of OMI_ROOM_VOICE brings its own, others are listed in OMI_FADE ({"media_player.x": {...}}, "of" 100). A player that is in neither
    goes in one step: whether it follows small steps, or beeps at each, has to be known first."""
    from . import aloud
    if c := aloud.conf(entity):
        return c if c.get("fade") else None
    try:
        c = json.loads(os.environ.get("OMI_FADE") or "{}").get(entity)
    except (ValueError, AttributeError):
        return None
    return {"of": 100, "fade_ms": 100, **c} if isinstance(c, dict) and c.get("fade") else None


def _how(entity: str) -> tuple[float, float, float] | None:
    """The way down when he speaks: (largest step, seconds between two, seconds at most). None = in one step."""
    c = _conf(entity)
    return (float(c["fade"]) / float(c.get("of", 80)), float(c.get("fade_ms", 30)) / 1000, float(c.get("fade_most_ms", 500)) / 1000) if c else None


def _percent(entity: str) -> bool:
    """A player that counts in whole percent, and cuts off instead of rounding: 0.57 arrives as 56."""
    from . import room
    c = _conf(entity)
    return float(c.get("of", 80)) == 100 if c else entity in room.all_near()


class glide:
    """A change he asked for, as a fade, up or down: `with glide(entities, level) as g:` sends all but the last step, the block sends that one. A bigger change takes
    longer, up to ask_ms. In one step: one or two steps of the player, a silent player, a group (its level is made of several, so a turn of his can't be told), and a
    player without ask_ms.
    His knob wins here too: his first turn ends it, g.by_hand is set and the last step must not be sent. If a step of ours went over his turn, his level is set again
    once all of ours have been reported, and again if he goes on turning (_mend)."""

    def __init__(self, entities: list[str], lvl) -> None:
        ok = isinstance(lvl, (int, float)) and not isinstance(lvl, bool) and not getattr(_own, "on", False)
        self.ents = sorted(e for e in set(entities) if (_conf(e) or {}).get("ask_ms")) if ok else []
        self.lvl, self.fades = lvl, {}

    @property
    def by_hand(self) -> bool:
        with _lock:
            return any(f.get("his") is not None for f in self.fades.values())

    def __enter__(self):
        for e in self.ents:
            _io(e).acquire()
        ths = [threading.Thread(target=self._steps, args=(e,), daemon=True, name="glide") for e in self.ents]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        return self

    def __exit__(self, *a):
        with _lock:
            for e, f in self.fades.items():  # an old report shows the level from before, not a step in between
                if (k := _known.get(e)) and f.get("his") is None:
                    k["prev"] = f["start"]
        for e in self.ents:
            _io(e).release()

    def _steps(self, e: str) -> None:
        from . import aloud
        f = None
        try:
            c = _conf(e)
            of, s = float(c.get("of", 80)), _get(e)
            play = s if aloud.player_of(e) == e else _get(aloud.player_of(e))
            at = (s or {}).get("attributes") or {}
            if not awake(s) or (play or {}).get("state") != "playing" or at.get("is_volume_muted") or set(at.get("group_members") or []) - {e}:
                return
            start = level(s)
            if start is None or abs(self.lvl - start) <= 2.5 / of:
                return
            most = float(c["ask_ms"]) / 1000
            took = min(most, max(0.3, abs(self.lvl - start) * 2 * most))  # half the scale = all of it
            n = min(math.ceil(abs(self.lvl - start) * of / float(c["fade"]) - 0.001), max(1, int(took * 1000 / float(c.get("fade_ms", 30)))))
            f = {"on": True, "stop": threading.Event(), "sent": [(start, time.time())], "seen": 0, "cmd": True, "start": start}
            with _lock:
                if old := _pending(e):
                    f["sent"] = old["sent"][old["seen"]:] + f["sent"]
                self.fades[e] = _fades[e] = f
            t0 = time.time()
            for i in range(1, n):
                if i > 1 and f["stop"].wait(max(0.0, t0 + took * (i - 1) / n - time.time())) or f["stop"].is_set():
                    return
                v = round((start + (self.lvl - start) * i / n) * of) / of
                with _lock:
                    f["sent"].append((round(v, 4), time.time()))
                if not _set(e, round(v, 4), None, "fade") or time.time() - t0 > most:
                    break  # slow today, or refused: the rest at once
            f["stop"].wait(max(0.0, t0 + took * (n - 1) / n - time.time()))
        except Exception as x:  # noqa: BLE001 - the change itself still goes out
            _log(f"no fade for {e}: {type(x).__name__}: {x}")
        finally:
            if f:
                with _lock:
                    f["on"] = False
                    if f.get("his") is None:
                        f["sent"].append((self.lvl, time.time()))  # goes out next
                    elif f["seen"] == len(f["sent"]) - 1 and f.get("over"):
                        _later(0, _mend, e, f)

    def shown(self) -> dict[str, float]:
        """What the players show, once they have had time for it. Only then Bob confirms it."""
        end, out = time.time() + _env("OMI_FADE_READ_S", 1.5), {}
        for e in self.fades:
            while (v := _reported(_get(e))) is None or abs(v - self.lvl) > NEAR:
                if time.time() > end or self.by_hand:
                    break
                time.sleep(0.05)
            if v is not None:
                out[e] = v
        return out


def _asked(e: str, f: dict, v: float, i: int | None) -> bool:  # under _lock
    """A report during a change he asked for, or while its steps are still to come; i = the step it is. Else it is his knob."""
    if i is not None:
        f["seen"] = i
        f["over"] = f.get("his") is not None and abs(f["sent"][i][0] - f["his"]) > EXACT  # ours came after his turn
        if f["over"] and not f["on"] and i == len(f["sent"]) - 1:
            _later(0, _mend, e, f)
        return True
    if f.get("his") is None:
        _later(WAIT_S + 0.1, _mend, e, f)  # if one of ours is never reported
    f["his"], f["over"] = v, False
    if k := _known.get(e):
        k.update(prev=None, seen=True)  # what is shown from here on is no old report of ours
    f["stop"].set()
    _hand[e] = time.time()
    _after.pop(e, None)
    return True


def _mend(e: str, f: dict) -> None:
    """He turned the knob, a step of ours that was on its way went over it, and the player is still at that step: his level again. If he turns once more meanwhile,
    that is a turn after ours again, and so on: it ends where he stops."""
    with _io(e):
        with _lock:
            if _fades.get(e) is not f or e in _dips or e in _owed:
                return
            x, last = f["his"], f["sent"][-1][0]
        v = _reported(_get(e))
        if v is None or abs(v - x) <= EXACT or abs(v - last) > EXACT:
            return
        with _lock:
            f["sent"].append((x, time.time()))  # expected too: a turn reported before it came first
            f["on"], f["over"] = True, False
        try:
            ok = _set(e, x, None, "his knob")
        finally:
            with _lock:
                f["on"] = False
                if f["over"] and f["seen"] == len(f["sent"]) - 1:
                    _later(0, _mend, e, f)
    _log(f"{e}: he turned it to {x:.4g} while it was changing; set again ok={ok}")


def _down(d: dict, device: str | None) -> bool | None:  # under _io
    """To the level of the dip, in small steps if the player's settings ask for it, the first one at once. None = ended early: by his knob, by the clip, or by the end
    of the turn. Then the music stays where it is until the dip is over. The way up is always one step: there his knob and a fade would fight for the last word."""
    e, start, lvl, how = d["entity"], d["orig"], d["level"], _how(d["entity"])
    if not how or start - lvl <= how[0]:
        return _set(e, lvl, device, "down")
    step, gap, most = how
    n = math.ceil((start - lvl) / step - 0.001)
    path = [round(start - step * i, 4) for i in range(1, n)] + [lvl]
    t0, i, ok = time.time(), 0, None
    with _lock:
        old = _pending(e)  # the dip before: what it sent is still to be reported, and comes first
        f = _fades[e] = {"on": True, "stop": threading.Event(), "sent": (old["sent"][old["seen"]:] if old else []) + [(start, time.time())], "seen": 0}
        d["steps"] = path  # a restart in the middle finds the music on one of these
        _save()
    try:
        while i < n:
            if i and f["stop"].wait(gap):
                return None
            i = n if time.time() - t0 > most else i + 1  # slow today: the rest at once
            with _lock:
                if f["stop"].is_set():
                    return None
                f["sent"].append((path[i - 1], time.time()))  # known before it is sent: the report can be faster than the answer
            ok = _set(e, path[i - 1], device, "down")
            if not ok:
                return False
        return True
    finally:
        with _lock:
            f["on"] = False
            d["level"] = f["sent"][-1][0]
            d.pop("steps", None)
            if k := _known.get(e):
                k["prev"] = start
            _save()


def _fading(e: str, v: float) -> bool:  # under _lock
    """A report while steps are still to come. They come in the order they were sent, so one that doesn't fit is his knob: the first ends the fade for good, and the last
    one is his level. If a step of ours went over it, the music is at that step until the dip ends, and then at his level."""
    f = _pending(e)
    if not f:
        return False
    at = lambda a, b: next((i for i in range(a, min(b, len(f["sent"]))) if abs(v - f["sent"][i][0]) <= EXACT), None)  # noqa: E731
    if (i := at(f["seen"], f["seen"] + 2 if f["stop"].is_set() else len(f["sent"]))) is not None:  # once he has turned it, none is skipped any more
        if i > f["seen"] + 1:
            f["skipped"] = (f["seen"] + 1, i)
        if f.get("cmd"):
            return _asked(e, f, v, i)
        f["seen"] = i
        return True
    a = _after.get(e)
    if a and time.time() - a["end"] <= LATE_S and _bobs(v, a["levels"]):
        return True  # from the answer before, reported late
    if (s := f.pop("skipped", None)) and (i := at(*s)) is not None:  # a step that seemed to be left out still came: the one that came too early was his knob
        early = f["sent"][s[1]][0]
        if f.get("cmd"):
            _asked(e, f, early, None)
            return _asked(e, f, v, i)
        f["seen"], v = i, early
    if f.get("cmd"):
        return _asked(e, f, v, None)
    f["stop"].set()
    d = _dips.get(e)
    if not d or d.get("sent") or d.get("cmd"):
        return False
    d.update(orig=v, turned="fade")
    d["level"] = f["sent"][-1][0]
    for h in _held.values():
        if h["entity"] == e:
            h.update(orig=v, level=d["level"])
    _save()
    return True


def _turned(d: dict, v: float, late: bool = False) -> None:  # under _lock
    """He turned the knob while Bob was listening or preparing the answer: that is his level from now on, and nothing goes up or down to another.
    late = our step before the clip has gone out already: it stays known as ours, and his level comes back after the clip."""
    d.update(orig=v, turned="late" if late else True)  # late: reports of our step are still to come, so the levels keep counting as ours
    if not late:
        d["level"] = v
        d.pop("before", None)
    for h in _held.values():
        if h["entity"] == d["entity"]:
            h.update(orig=v, level=d["level"])
    _save()


def his(entity: str, v: float | None) -> float | None:
    """The level now, unless it is a leftover of Bob's own: then his from before the first dip. For a minute after an answer, until he changes it."""
    with _lock:
        a = _after.get(entity)
    if v is None or not a or a.get("home") and not a["clip"] or time.time() - a["end"] > 60 or abs(v - a["orig"]) <= NEAR or not _bobs(v, a["levels"]):
        return v
    return a["orig"]


def leftover(entity: str, v: float) -> bool:
    """Never remembered as his. A Music Assistant player shows the level of its receiver, a group that of its speakers."""
    from . import room
    e = volume_of(entity)
    with _lock:
        if e in _dips or e in _owed or _on_its_way(e, v):
            return True
        low = {*_dips, *_owed} & set(room.all_near())
    if low and low & set(((_get(entity) or {}).get("attributes") or {}).get("group_members") or []):
        return True
    return abs((his(e, v) or 0) - v) > TOL


def _net(a: dict) -> None:
    """Independent of everything above: some time after an answer, with no dip open, the player is still well below his level and he didn't touch it. Once."""
    e = a["entity"]
    with _io(e):
        with _lock:
            if _after.get(e) is not a or a.get("home") and not a["clip"] or e in _dips or e in _owed:
                return  # he changed it, or a newer dip has its own net
        s = _get(e)
        v = _reported(s) if awake(s) else None
        if v is None or v >= a["orig"] - NET_BELOW:
            return
        ok = _set(e, a["orig"], None, "net")
    _log(f"NET: {e} was still at {v:.4g} {time.time() - a['end']:.0f} s after an answer, his level is {a['orig']:.4g}; restored ok={ok}")


def _down_to(entity: str, orig: float) -> float:
    """How low the music goes while he talks. Never louder than it was."""
    from . import aloud
    x = aloud.listening_level(entity)
    return min(orig, x) if x is not None else round(orig * _ratio(), 2)


def enabled() -> bool:
    return os.environ.get("OMI_DUCK", "1") not in ("0", "false", "no", "off")


def _env(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _ratio() -> float:
    return min(1.0, max(0.0, _env("OMI_DUCK_RATIO", 0.2)))


def _log(m: str) -> None:
    print(f"[duck] {m}", flush=True)


# --- what the volume really is ------------------------------------------------------------------
def _get(entity: str) -> dict | None:
    if _getter:
        return _getter(entity)
    from . import haact
    try:
        return haact.state_of(entity)  # live websocket mirror, else one REST GET
    except Exception:
        return None


def _reported(state: dict | None) -> float | None:
    v = ((state or {}).get("attributes") or {}).get("volume_level")
    return float(v) if isinstance(v, (int, float)) else None


def level(state: dict | None) -> float | None:
    """The player's volume: what HA shows, unless that is older than Bob's own last volume command."""
    v = _reported(state)
    with _lock:
        k = _known.get((state or {}).get("entity_id") or "")
    if v is None or not k or time.time() - k["at"] > 120:
        return v
    if abs(v - k["level"]) > EXACT and _on_its_way(state["entity_id"], v):
        return k["level"]
    if abs(v - k["level"]) <= NEAR:
        k["seen"] = True
    lagging = k["prev"] is not None and abs(v - k["prev"]) <= NEAR and time.time() - k["at"] < 15
    if k.get("seen") and not lagging:  # HA has caught up: from here on every other level is someone's own. Except, for 15 s,
        return v  # the level from before the command: HA may show that once more, and a dip taken from it would stay
    try:
        old = datetime.fromisoformat(str(state.get("last_updated"))).timestamp() < k["at"]
    except ValueError:
        old = False
    return k["level"] if old or lagging else v


def corrected(state: dict) -> dict:
    """The same state with the real volume, for 'louder' and 'quieter'."""
    v = level(state)
    return state if v is None else {**state, "attributes": {**(state.get("attributes") or {}), "volume_level": v}}


def on_volume_call(entities: list[str], service: str, data: dict, before: bool, device: str | None = None) -> None:
    """haact.call tells about every media_player call by Bob, before and after it ran."""
    if before:
        _own.sent = time.time()
        if service in OWNS_VOLUME and not getattr(_own, "on", False):
            release_for_volume(device)
        return
    v = data.get("volume_level")
    if not getattr(_own, "on", False):
        with _lock:
            for e in entities:
                if service in OWNS_VOLUME:
                    _after.pop(e, None)  # his own choice
                    _hand[e] = time.time()
            for d in (_dips[e] for e in entities if e in _dips and _dips[e].get("ours") is not None):  # it counts from the end of the announcement on
                d.pop("by_hand", None)
                if service == "volume_set" and isinstance(v, (int, float)):
                    d.update(orig=float(v), cmd=True)
                elif service in ("volume_up", "volume_down"):
                    d.update(orig=min(1.0, max(0.0, d["orig"] + (0.0125 if service == "volume_up" else -0.0125))), cmd=True)
            _save()
    if service != "volume_set" or not isinstance(v, (int, float)):
        return
    for e in entities:
        with _lock:
            _known[e] = {"level": float(v), "prev": (_known.get(e) or {}).get("level"),
                         "at": getattr(_own, "sent", None) or time.time(), "seen": False}  # when it was sent: what is reported from then on is newer, also before the answer


def volume_of(entity: str) -> str:
    """The entity that really sets this player's loudness."""
    try:
        return str(json.loads(os.environ.get("OMI_VOLUME_OF") or "{}").get(entity) or entity)
    except (ValueError, AttributeError):
        return entity


def loud_of(state: dict) -> str:
    """The same for what plays now: Spotify played straight on a receiver is as loud as that receiver. Its own number stays behind there: it
    said 0.49 while the receiver was at 0.6, and a dip that put 0.49 back took the music down (2026-12-25)."""
    from . import media, musicmove
    e = state["entity_id"]
    if e == media.PREFERRED and not media.is_feed(state):
        src = musicmove._base((state.get("attributes") or {}).get("source"))
        rx = next((vol[0] for _, s, vol, _ in musicmove.TARGETS if vol and src and musicmove._base(s) == src), None)
        if rx in media._loud()[1]:
            return rx
    return volume_of(e)


def real_level(state: dict | None) -> float | None:
    """How loud it is when nobody talks: during a dip, the level it goes back to."""
    with _lock:
        d = _dips.get((state or {}).get("entity_id") or "") or _owed.get((state or {}).get("entity_id") or "")
    return d["orig"] if d else his((state or {}).get("entity_id") or "", level(state))


def awake(state: dict | None) -> bool:
    return bool(state) and state.get("state") not in ("off", "standby", "unavailable", "unknown", None)


def _playing(player: str | None = None) -> dict | None:
    """What to turn down: `player` (a room's own) while it is on, else the playing media_player from the cached states
    (any age <= 10 min) or one entity GET."""
    from . import haact, media
    if player:
        s = _get(volume_of(player))
        return s if awake(s) else None
    st = haact._states_cache.get("states") or []
    if st and time.time() - haact._states_cache.get("t", 0) < 600:
        p = media.resolve(st, "pause")  # 'pause' -> playing players only
        if p and set((p.get("attributes") or {}).get("group_members") or []) - {p["entity_id"]}:
            return None  # a group: its volume is an average, and setting it down and up again need not give each speaker its own back
        if p:
            if (v := loud_of(p)) != p["entity_id"]:
                s = _get(v)
                return s if awake(s) else None
            fresh = _get(p["entity_id"])  # confirm + current volume (single entity, cheap)
            return fresh if fresh and fresh.get("state") == "playing" else None
    s = _get(media.PREFERRED)
    if s and s.get("state") == "playing" and (v := loud_of(s)) != s["entity_id"]:
        s = _get(v)
        return s if awake(s) else None
    return s if s and s.get("state") == "playing" and not media.is_feed(s) else None


def _set(entity: str, lvl: float, device: str | None, why: str) -> bool:
    from . import haact
    _own.on = True
    try:
        with _lock:
            if (f := _pending(entity)) and not f["on"]:  # comes after the steps still to be reported
                f["sent"].append((lvl, time.time()))
        r = haact.call("media_player", "volume_set", {"volume_level": round(min(1.0, round(lvl, 2) + 0.002), 4) if _percent(entity) else lvl}, entities=[entity], path="fast",
                       device=device, transcript=f"[duck {why}]", caller=_caller)
        return bool(r.get("ok"))
    except Exception:
        return False
    finally:
        _own.on = False


# --- dips that must survive a restart -----------------------------------------------------------
def _file() -> Path | None:
    d = os.environ.get("OMI_INTAKE_DIR")
    return Path(d) / "ducks.json" if d else None


def _save() -> None:  # under _lock
    p = _file()
    if not p:
        return
    try:
        o = {e: {k: d[k] for k in ("orig", "level", "before", "t", "ours", "until", "steps") if d.get(k) is not None} for e, d in {**_owed, **_dips}.items()}
        if not o:
            p.unlink(missing_ok=True)
            return
        tmp = p.with_suffix(f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(o))
        os.replace(tmp, p)
    except OSError as e:
        _log(f"not saved: {e}")


AGAIN_S, AGAIN_MOST_S = 2.0, 90.0
_watch = [None]  # what the last process left; reset() ends the looking


def _still_speaking(d: dict, end: float) -> None:
    """The last process ended while Bob spoke through this player. The announcement goes on, and at its end the player puts back what it found: the dip."""
    e = d["entity"]
    newer = lambda: e in _dips or _hand.get(e, 0) > d["t"] or (k := _known.get(e)) is not None and abs(k["level"] - d["orig"]) > 0.001  # noqa: E731
    with _lock:
        if time.time() > end or d.get("watch") is not _watch[0] or newer():
            return
        owed = e in _owed  # the first restore is still being tried
    v = None if owed else _reported(_get(e))
    with _lock:
        if _foreign(d, v):  # he has turned it since: his choice, and the looking is over
            _hand[e] = time.time()
            return _log(f"{e} is at {v:.4g} after a restart: changed by hand, left alone")
    if _bobs(v, _levels(d)) and abs(v - d["orig"]) > NEAR and abs(v - d.get("ours", 9)) > TOL:
        with _io(e):
            with _lock:
                if newer() or e in _owed:
                    return
            ok = _set(e, d["orig"], None, "restore")
        _log(f"{e} was put back to the dip after a restart; restored {d['orig']:.2f} ok={ok}")
    _later(AGAIN_S, _still_speaking, d, end)


def recover() -> int:
    """At start: undo what the last process left low."""
    p = _file()
    try:
        old = json.loads(p.read_text()) if p else {}
    except (OSError, ValueError):
        return 0
    n = 0
    for e, d in old.items():
        if isinstance(d, dict) and time.time() - float(d.get("t", 0)) < KEEP_S:
            n += 1
            d = {"entity": e, "orig": float(d["orig"]), "level": float(d["level"]), "t": d["t"], **{k: d[k] for k in ("ours", "before", "until", "steps") if d.get(k)}}
            _undo(d, None, "restart")
            if d.get("ours"):
                _watch[0] = _watch[0] or object()
                d["watch"] = _watch[0]
                _later(AGAIN_S, _still_speaking, d, time.time() + max(AGAIN_MOST_S, d.get("until", 0) - time.time()))
    with _lock:
        _save()
    return n


# --- dip and restore ----------------------------------------------------------------------------
def on_wake(device: str | None, wake_ms, player: str | None = None, near: list[str] | None = None, to: float | None = None) -> threading.Thread | None:
    """Fire-and-forget duck for a new wake turn; `player` = the room's own; near = the single speakers around it, each turned down to `to` of its own level.
    Returns the thread (tests) or None."""
    if not enabled() or not device or not wake_ms:
        return None
    from . import haact
    if not haact.configured() and _caller is None:
        return None
    with _lock:
        if _seen.get(device) == wake_ms:
            return None
        _seen[device] = wake_ms
    th = threading.Thread(target=_duck_near if near else _duck, args=(device, wake_ms, near, to) if near else (device, wake_ms, player), daemon=True, name="duck")
    th.start()
    return th


def _join(device: str, entity: str | None = None, asked: bool = True) -> bool:
    with _lock:
        ds = [_dips[entity]] if entity in _dips else [] if entity else [d for d in _dips.values() if device in d["holders"]]
        for d in ds:
            d["holders"].add(device)
            if asked:
                d.setdefault("woke", {})[device] = time.time()
            _arm(d)
        return bool(ds)


def _duck_near(device: str, wake_ms, near: list[str], to: float | None) -> None:
    """Whatever really plays there, alone or in a group: a speaker of a group shows "playing" too. One by one, because a group's volume is one number for all."""
    ths = []
    for e in near:
        s = _get(e)
        if s and s.get("state") == "playing" and not (s.get("attributes") or {}).get("is_volume_muted"):
            ths.append(threading.Thread(target=_duck, args=(device, wake_ms, None, s, to), daemon=True, name="duck"))
            ths[-1].start()
    for t in ths:
        t.join()


def _duck(device: str, wake_ms, player: str | None = None, p: dict | None = None, to: float | None = None) -> None:
    asked = not isinstance(wake_ms, str)  # else Bob starts talking: no new question
    try:
        if _join(device, p["entity_id"] if p else None, asked):  # still ducked from a previous turn: keep its original
            return
        p = p or _playing(player)
        if not p:
            return
        entity = p["entity_id"]
        with _io(entity):
            p = _get(entity) or p  # a change he asked for may just have been finished: from its end, not from the middle of it
            if _join(device, entity, asked):
                return
            with _lock:
                owed = _owed.pop(entity, None)
                orig = owed["orig"] if owed else his(entity, level(p))
                if orig is None or orig <= 0.05:
                    return
                lvl = round(orig * to, 2) if to else _down_to(entity, orig)
                # known before it happens: a turn that ends right now still finds it, and so does a restart
                d = _dips[entity] = {"entity": entity, "orig": orig, "level": lvl, "holders": {device}, "t": time.time(), "timer": None, "woke": {device: time.time()} if asked else {}}
                _arm(d)
                _save()
                _known.setdefault(entity, {"level": orig, "prev": None, "at": 0.0})["level"] = orig
            ok = lvl == orig or _down(d, device)
        _log(f"{device}: {entity} {orig:.2f} -> {lvl:.2f}" + ("" if ok else " ended early" if ok is None else " failed"))
        if ok is False:  # it may still have arrived
            _finish(entity, device, "dip failed")
    except Exception as e:
        _log(f"duck failed: {type(e).__name__}: {e}")


def _arm(d: dict) -> None:  # under _lock
    if d.get("timer"):
        d["timer"].cancel()
    since = d.get("said") or d["t"]  # a new question after a long answer has its own minute
    left = min(_env("OMI_DUCK_MAX_S", 20.0), since + 60 - time.time(), _most(d) - time.time())
    d["timer"] = _later(left, _timeout, d["entity"])


def _most(d: dict) -> float:
    """Until when a dip may last while an answer is being said."""
    return max(d["t"] + _env("OMI_DUCK_TALK_S", 180.0), d.get("until", 0))


def _talking(device: str) -> bool:
    """Bob's answer is still being said there."""
    if device.startswith(VOICE):
        return True  # release_voice always comes; the limit is OMI_DUCK_TALK_S
    from . import responder, room, speak
    if speak.playing(device) or responder.hearing(device):
        return True
    sat = room.speakers().get(room.split(device)[0], {}).get("satellite")
    return bool(sat) and (_get(sat) or {}).get("state") in ("responding", "listening")  # listening: he paused, and it hears him out


def _timeout(entity: str) -> None:
    """The net: nothing ended the turn. A long answer isn't that case; the music stays down until it is over, at most OMI_DUCK_TALK_S."""
    with _lock:
        d = _dips.get(entity)
        holders = list(d["holders"]) if d else []
    if not d:
        return
    try:
        talking = time.time() < _most(d) and any(_talking(h) for h in holders)
    except Exception:  # noqa: BLE001
        talking = False
    with _lock:
        if _dips.get(entity) is not d:
            return  # over in the meantime
        if talking:
            d["said"] = time.time()
            d["timer"] = _later(min(2.0, _env("OMI_DUCK_MAX_S", 20.0), _most(d) - time.time()), _timeout, entity)
            return
    _finish(entity, None, "timeout")


def _later(s: float, fn, *a) -> threading.Timer:
    t = threading.Timer(max(0.05, s), fn, args=a)
    t.daemon = True
    t.start()
    return t


def ducked(device: str) -> dict | None:
    with _lock:
        return next(({k: v for k, v in d.items() if k != "timer"} for d in _dips.values() if device in d["holders"]), None)


def woke_since(device: str | None, t: float | None) -> bool:
    """He has started a new question there since t: the dip is that one's now."""
    with _lock:
        return bool(t) and any(d.get("woke", {}).get(device, 0) > t for d in _dips.values() if device in d["holders"])


def on_answer(device: str, item: dict) -> None:
    """A long answer starts now. It can take longer than the net to write, and then the music is back already: down again for this one."""
    from . import turns
    if len(item.get("text", "")) >= 200 and item.get("source") != "voice-ack" and not ducked(device) and turns.open_turn(device):
        on_wake(device, f"say:{item.get('id')}")


def on_turn_end(device: str | None) -> None:
    """Turn over: restore in the background (never blocks the caller; may hold turns._lock)."""
    if device and ducked(device):
        threading.Thread(target=restore, args=(device, "turn_end"), daemon=True, name="unduck").start()


VOICE = "voice:"
_held: dict[str, dict] = {}  # an answer's hold -> the dip it held, for when it ends after the dip's own limit


def hold_voice(entity: str, ours: float, most: float = 0.0, dip: bool = False) -> str:
    """Bob speaks through this player's own speakers next, at level ours. Whatever puts a level back meanwhile puts back the dip, so the dip stays until
    release_voice. Without a dip the level now is remembered the same way. most = the seconds this may take at the very most.
    dip = turn the music down now if nobody did."""
    key = f"{VOICE}{time.time():.6f}"
    with _io(entity):
        seen = level(_get(entity))
        now = his(entity, seen)
        with _lock:
            d = _dips.get(entity)
            if d is not None and not d.get("cmd") and _foreign(d, seen):  # turned while he was talking
                _turned(d, seen)
            if d is None and now is not None:
                owed = _owed.pop(entity, None)
                d = _dips[entity] = {"entity": entity, "orig": owed["orig"] if owed else now, "level": owed["level"] if owed else now, "holders": set(), "t": time.time(),
                                     "timer": None, "flat": not owed}
            if d is not None:
                d["holders"].add(key)
                d["ours"] = ours
                d["until"] = max(d.get("until", 0), time.time() + most)
                down = dip and d.get("flat")
                if down:
                    d["level"], d["flat"] = _down_to(entity, d["orig"]), False
                _held[key] = {"entity": entity, "orig": d["orig"], "level": d["level"], "t": d["t"]}
                _arm(d)
                _save()
        if d is not None and down:
            _down(d, None)
    return key


def before_clip(entity: str, lvl: float | None, voice=None) -> float | None:
    """The clip is sent next. The music comes up a little just before Bob speaks; the player puts this level back after the clip. Never above his own, and not at all
    if he has turned the knob since he was heard. voice(his level) -> how loud Bob is then. Returns how loud Bob is to be."""
    _cut(entity)
    with _io(entity):
        v = level(_get(entity))
        with _lock:
            d = _dips.get(entity)
            if not d:
                return None
            if not d.get("cmd") and _foreign(d, v):
                _turned(d, v)
            d["sent"] = True
            if voice:
                d["ours"] = voice(d["orig"])
            step = lvl is not None and not d.get("turned") and d["level"] + 0.001 < lvl < d["orig"]
            if step:
                d["before"] = lvl
            _save()
            ours = d.get("ours")
        if step:
            _set(entity, lvl, None, "before the clip")
    return ours


def release_voice(entity: str, key: str) -> None:
    """The announcement is really over, and its player has put back the level it found."""
    with _io(entity):
        with _lock:
            d = _dips.get(entity)
            if not d or key not in d["holders"]:
                d = _held.pop(key, None)  # it had run out, so the music came up already; the player may put the dip back only now
                if d:
                    d["watch"] = _watch[0] = _watch[0] or object()
                    _later(0, _still_speaking, d, time.time() + 10)
                return
            _held.pop(key, None)
            d["holders"].discard(key)
            by_hand = d.pop("by_hand", None)
            turned = d.get("turned")
            for k in ("raised", "back", "sent", "turned"):
                d.pop(k, None)
            if (own := d.pop("his", None)) is not None:  # changed after the player had put its level back: that is his, as it is
                d.update(orig=own, cmd=True)
            elif by_hand is not None:  # he turned the knob while Bob spoke: the music moves by as much
                d["orig"] = round(max(0.05, min(d["orig"] + by_hand - d["ours"], d["orig"] + 0.10)), 4)
            if any(h.startswith(VOICE) for h in d["holders"]):
                return _save()  # the next answer is waiting
            left, flat = set(d["holders"]), d.pop("flat", False)
            _save()
        if left:
            if flat or turned or d.get("before"):  # he spoke again during the answer: there was no dip yet, or the music had come up a little for the clip
                with _lock:
                    d["level"] = _down_to(entity, d["orig"])
                _set(entity, d["level"], None, "down")
            return
        _finish(entity, None, "voice_end")


def on_level(data: dict) -> None:
    """A state_changed event: someone turns the volume while Bob speaks through it."""
    e = str(data.get("entity_id") or "")
    with _lock:
        if (x := _reported(data.get("new_state"))) is not None and _fading(e, x):
            return
        if (a := _after.get(e)) and e not in _dips and e not in _owed and (x := _reported(data.get("new_state"))) is not None:
            if abs(x - a["orig"]) <= NEAR:
                a["home"] = True
            elif not _bobs(x, a["levels"]) or a.get("home") and (not a["clip"] or time.time() - a["end"] > LATE_S):
                if not _bobs(x, a["levels"]):
                    _hand[e] = time.time()
                _after.pop(e)  # he turned it: neither Bob's nor the one from before, or it had been back already. (A player that answers late puts its level back late.)
        d = _dips.get(e)
        if d and x is not None and d.get("turned") == "fade" and not d.get("sent") and not d.get("cmd") and _foreign(d, x):
            return _turned(d, x)  # nothing of ours is still to come: where the knob is now, the music is
        v = _reported(data.get("new_state")) if d and d.get("ours") is not None else None
        if v is None or d.get("cmd"):
            return
        if not d.get("sent"):  # no clip yet: he is talking, or the answer is being prepared
            if _foreign(d, v):
                _turned(d, v)
            return
        put_back = [d[k] for k in ("level", "before") if d.get(k) is not None] + ([d["orig"]] if d.get("turned") == "fade" else [])
        if abs(v - d["ours"]) <= TOL and not d.get("back"):
            d["raised"] = True
            d.pop("by_hand", None)
        elif d.get("raised") and _bobs(v, put_back):  # the level the player had found, as it comes back
            d["back"] = True
        elif d.get("back"):
            if abs(v - d["orig"]) > NEAR and not _bobs(v, [d["ours"]]):
                d["his"] = v
        elif d.get("raised"):
            d["by_hand"] = v
        elif _foreign(d, v):  # turned just before the clip, and Home Assistant tells us only now
            _turned(d, v, late=True)


def restore(device: str, why: str = "turn_end") -> bool:
    """This device is done. True if the volume was put back."""
    with _lock:
        mine = [d for d in _dips.values() if device in d["holders"]]
        for d in mine:
            d["holders"].discard(device)
        over = [d["entity"] for d in mine if not d["holders"]]  # else someone else is still talking
    return _finish_all(over, device, why)


def _finish_all(entities: list[str], device: str | None, why: str) -> bool:
    """Several speakers come up together."""
    if len(entities) < 2:
        return any([_finish(e, device, why) for e in entities])
    got = []
    ths = [threading.Thread(target=lambda e=e: got.append(_finish(e, device, why)), daemon=True, name="unduck") for e in entities]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    return any(got)


def _finish(entity: str, device: str | None, why: str) -> bool:
    with _lock:
        d = _dips.pop(entity, None)
        if d and d.get("timer"):
            d["timer"].cancel()
        if d:
            _owed[entity] = d  # until it worked
    return _undo(d, device, why) if d else False


def _undo(d: dict, device: str | None, why: str, n: int = 0) -> bool:
    e = d["entity"]
    _cut(e)
    with _io(e):
        with _lock:
            if (n or why != "restart") and _owed.get(e) is not d:
                return False  # a new dip or a volume command took over
            _owed[e] = d
        state = _get(e)
        now, gone = level(state), bool(state) and state.get("state") in ("unavailable", "unknown")
        # after an answer only what was seen to be his counts (release_voice), never a level that merely looks foreign
        moved = d.get("ours") is None and now is not None and abs(now - d["orig"]) > NEAR and abs(now - d["level"]) > NEAR and not d.get("cmd")
        if d.get("turned") and e in _fades and d.get("ours") is None and (x := _reported(state)) is not None:  # not level(): one step from the level before isn't an old report here
            now, moved = x, abs(x - d["orig"]) > EXACT and abs(x - d["level"]) > EXACT
        if moved and (_on_its_way(e, now) or any(abs(now - x) <= EXACT for x in d.get("steps", []))):
            moved = False
        ok = not moved and not gone and _set(e, d["orig"], device, "restore")  # volume only: never resumes a paused player
        with _lock:
            if moved or ok or time.time() - d["t"] > KEEP_S:
                _owed.pop(e, None)
            else:
                _later(RETRY_S[n] if n < len(RETRY_S) else RETRY_LATE_S, _undo, d, device, why, n + 1)
            _save()
            k = _known.get(e)
            if ok:
                _over(d)
    _log(f"{device}: {e} volume moved to {now} ({why}); not restoring" if moved else f"{device}: {e} restore {d['orig']:.2f} ({why}) ok={ok}")
    if ok:
        _later(LOOK_S[0], _look, d, k, device, 0, False)
    return ok


def _look(d: dict, k: dict | None, device: str | None, n: int, again: bool) -> None:
    """HA said yes to the restore; is the player really back? If it still shows the dip after LOOK_S: once more."""
    e = d["entity"]
    with _lock:
        if _known.get(e) is not k or e in _dips or e in _owed:
            return  # a newer volume command or dip
        if not _after.get(e):
            return  # he has turned it since: his choice, whatever level he passes
    state = _get(e)
    v = _reported(state)
    level(state)  # notes that HA has caught up
    if v is not None and abs(v - d["orig"]) <= NEAR:
        with _lock:
            if a := _after.get(e):
                a["home"] = True
        return _log(f"{e} is back at {v:.2f}")
    if v is not None and not _on_its_way(e, v) and not _bobs(v, _levels(d)):
        with _lock:  # turned while the restore was under way, before _after knew of it: the net leaves it alone too
            _after.pop(e, None)
            _hand[e] = time.time()
        return _log(f"{e} is at {v:.2f} now: changed by someone else")
    if n + 1 < len(LOOK_S):
        _later(LOOK_S[n + 1], _look, d, k, device, n + 1, again)
        return
    if again or v is None:
        return _log(f"{e} NOT confirmed back at {d['orig']:.2f}: HA shows {v}")
    with _io(e):
        with _lock:
            if _known.get(e) is not k or e in _dips or e in _owed or not _after.get(e):
                return
        ok = _set(e, d["orig"], device, "restore again")
        with _lock:
            k = _known.get(e)
    _log(f"{device}: {e} still showed {v:.2f}, restored again ok={ok}")
    _later(LOOK_S[0], _look, d, k, device, 0, True)


def release_for_volume(device: str | None = None) -> None:
    """A volume, source or room command is about to run: put the real level back now (sync), and never again after it."""
    with _lock:
        entities = [e for e, d in _dips.items() if not any(h.startswith(VOICE) for h in d["holders"])]  # else the level is Bob's voice right now
    _finish_all(entities, device, "volume_cmd")
    with _lock:
        _owed.clear()
        _save()


def reset() -> None:  # tests
    global _caller, _getter
    with _lock:
        for d in _dips.values():
            if d.get("timer"):
                d["timer"].cancel()
        for t in (_dips, _owed, _known, _seen):
            t.clear()
    _caller = _getter = _watch[0] = None
    _held.clear()
    _after.clear()
    _hand.clear()
    for f in _fades.values():
        f["stop"].set()
    _fades.clear()
