"""The garage door: the one gated thing that may be opened and closed on demand.

OMI_GARAGE_DOORS = the door's own cover entity (comma list; empty = none, everything stays gated). Only cover.open_cover,
close_cover and stop_cover on exactly that entity, with no other field. From Damon's own speakers, phone, pendant and
Telegram; not in guest mode and not from a shared speaker. toggle, positions, areas, groups, scripts, other covers, locks and
the alarm go through the normal gate.

The answer is what the door did, read from Home Assistant after the move.
"""
from __future__ import annotations

import os
import time

SERVICES = ("open_cover", "close_cover", "stop_cover")


def doors() -> set[str]:
    return {x.strip().lower() for x in os.environ.get("OMI_GARAGE_DOORS", "").split(",") if x.strip().startswith("cover.")}


NOT_HIS = ("The garage door wasn't moved: these words were heard after a question of yours, without \"Hey Bob\", and the voice wasn't recognised. Tell him to say "
           "\"Hey Bob, open the garage\" (or close), or let him confirm it in Telegram. ")


def allowed(domain: str, service: str, entities: list[str], data: dict, agent: str, device: str | None, unsure: bool = False) -> bool:
    """`unsure`: nobody knows whether he said it (goon.unsure). A "yes" from the television must not open the house; stopping the door is always fine."""
    if unsure and agent != "main" and service != "stop_cover":
        return False
    from . import guests, room
    return (domain == "cover" and service in SERVICES and len(entities) == 1 and entities[0] in doors() and not data
            and not guests.on() and (agent == "main" or bool(device) and room.is_private(device)))


def _read(entity: str) -> tuple[str, float | None]:
    from .media import _ha
    s = _ha("GET", f"/api/states/{entity}") or {}
    a = s.get("attributes") or {}
    if a.get("entity_id"):
        raise ValueError("that is a group, not a door")
    p = a.get("current_position")
    return str(s.get("state") or "unknown"), float(p) if isinstance(p, (int, float)) else None


def _is(want: str, st: str, pos: float | None) -> bool:
    return st == "closed" if want == "closed" else st == "open" and (pos is None or pos >= 95)


def _where(st: str, pos: float | None) -> str:
    return st if pos is None or st in ("closed", "unavailable", "unknown") or pos >= 95 else f"{st}, at {pos:.0f} percent"


def move(service: str, entity: str, send, read=_read, sleep=time.sleep, clock=time.monotonic) -> dict:
    """send() -> the result of the HA call. -> that result plus door, moved and message (what to tell Damon)."""
    out = lambda ok, msg, r=None, st=None, pos=None: {**(r or {}), "ok": ok, "door": st, "position": pos, "message": msg}  # noqa: E731
    try:
        st, pos = read(entity)
    except Exception as e:  # noqa: BLE001
        return out(False, f"Nothing was sent: the garage door can't be read ({type(e).__name__}).")
    if st in ("unavailable", "unknown"):
        return out(False, "Nothing was sent: the garage door opener is offline, so its state is unknown.", st=st)
    want, going, back = ("open", "opening", "closing") if service == "open_cover" else ("closed", "closing", "opening")
    if service != "stop_cover" and _is(want, st, pos):
        return out(True, f"The garage door is already {want}.", st=st, pos=pos)
    first, r = (st, pos), send()
    if r.get("unknown"):  # sent, but Home Assistant hasn't answered: the door itself will tell, and only that is reported
        r = {k: v for k, v in r.items() if k not in ("sent", "unknown", "error")}
    elif not r.get("ok"):
        return out(False, f"The garage door command failed. The door was {_where(st, pos)}.", r, st, pos)
    end, moved = clock() + float(os.environ.get("OMI_GARAGE_WAIT_S", "35")), False
    if service == "stop_cover":
        end = clock() + 4
    while True:
        sleep(1)
        try:
            st, pos = read(entity)
        except Exception:  # noqa: BLE001
            st, pos = "unknown", None
        moved = moved or st == going or (st, pos) != first and st not in ("unavailable", "unknown")
        late = clock() >= end
        if service == "stop_cover":
            if late:
                still = st in ("opening", "closing")
                return out(not still and st != "unknown", f"The garage door did not stop: it is still {st}." if still else f"The garage door is stopped: {_where(st, pos)}.", r, st, pos)
        elif _is(want, st, pos):
            return out(True, f"The garage door is {want}.", r, st, pos)
        elif moved and st == back:
            return out(False, f"The garage door reversed: it started {going} and is now {back}. Something may be in the way.", r, st, pos)
        elif moved and st == ("closed" if want == "open" else "open") and not late and st != going and (st, pos) == first:
            return out(False, f"The garage door did not stay {going}: it is {_where(st, pos)} again.", r, st, pos)
        if late:
            if st in ("unavailable", "unknown"):
                return out(False, "The command was sent, but the garage door went offline, so its state is unknown.", r, st, pos)
            if st == going:
                return out(False, f"The garage door is still {going} after {float(os.environ.get('OMI_GARAGE_WAIT_S', '35')):.0f} seconds. It is not {want} yet.", r, st, pos)
            return out(False, f"The garage door {'stopped before it was ' + want if moved else 'did not move'}: it is {_where(st, pos)}.", r, st, pos)
