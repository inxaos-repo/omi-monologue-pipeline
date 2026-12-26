"""Music Assistant's own list of queues. Home Assistant only knows the players that Music Assistant shows it: on 2026-12-26 his phone wasn't one of them, so
"move my music to the loft" took an old Spotify session and left the 50 songs that he had heard in the car behind, and said "moved".

OMI_MA_URL (http://host:8095) and OMI_MA_TOKEN (scopes queues.read, players.read and queues.control) switch it on. Without them, or when Music Assistant doesn't
answer, the move sees what Home Assistant shows, as before.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from datetime import datetime

PHONE = "My Phone"  # as Music Assistant calls the app on his phone; in the car it plays through that


def enabled() -> bool:
    return bool(os.environ.get("OMI_MA_URL") and os.environ.get("OMI_MA_TOKEN"))


def ask(command: str, timeout: float = 4, **args):
    r = urllib.request.Request(os.environ["OMI_MA_URL"].rstrip("/") + "/api", json.dumps({"command": command, "args": args}).encode(),
                               {"Authorization": f"Bearer {os.environ['OMI_MA_TOKEN']}", "Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as x:
        return json.loads(x.read() or b"null")


def read() -> list[dict] | None:
    """Every queue. None: not set up, or no answer."""
    if not enabled():
        return None
    try:
        r = ask("player_queues/all")
        return [q for q in r if isinstance(q, dict) and q.get("queue_id")] if isinstance(r, list) else None
    except Exception as e:  # noqa: BLE001 - never the address or the token in the log
        print(f"[omi-music] Music Assistant's queues can't be read: {type(e).__name__}", flush=True)
        return None


def _n(name) -> str:
    return re.sub(r"\s*[|(]\s*music assistant\)?$", "", " ".join(str(name or "").lower().split()))


def find(qs: list[dict] | None, queue_id: str | None = None, name: str | None = None) -> dict | None:
    if queue_id:
        return next((q for q in qs or [] if q["queue_id"] == queue_id), None)
    same = [q for q in qs or [] if _n(q.get("display_name")) == _n(name)]
    return max(same, key=lambda q: (bool(q.get("available")), used(q))) if same else None


def of_player(qs: list[dict] | None, ma: dict | None, name: str) -> dict | None:
    """The queue of the player that Home Assistant shows as `ma`. By name first: a member of a group shows the group's queue as its own."""
    a = (ma or {}).get("attributes") or {}
    return find(qs, name=a.get("friendly_name")) or find(qs, name=name) or (find(qs, queue_id=a["active_queue"]) if a.get("active_queue") else None)


def used(q: dict) -> float:
    """When it last played."""
    return time.time() if q.get("state") == "playing" else float(q.get("elapsed_time_last_updated") or 0)


def held(q: dict) -> bool:
    return int(q.get("items") or 0) > 0 and not q.get("ended")


def _song(q: dict) -> dict:
    c = q.get("current_item")
    return c if isinstance(c, dict) else {}


def song(q: dict) -> str:
    return str((_song(q).get("media_item") or {}).get("name") or _song(q).get("name") or "")


def position(q: dict) -> float:
    p = float(q.get("elapsed_time") or 0)
    return p + max(0.0, time.time() - float(q.get("elapsed_time_last_updated") or time.time())) if q.get("state") == "playing" else p


def _core(title) -> str:
    """"The Island (Lenzman Remix)" and "The Island - Lenzman Remix" are the same."""
    return "".join(re.findall(r"\w+", str(title or "").lower()))


def same_song(q: dict, spotify: dict) -> bool:
    a, m = spotify.get("attributes") or {}, _song(q).get("media_item") or {}
    track = str(a.get("media_content_id") or "").rsplit(":", 1)[-1]
    if track and (str(m.get("uri") or "").rsplit("/", 1)[-1] == track or any(str(p.get("item_id")) == track for p in m.get("provider_mappings") or [] if isinstance(p, dict))):
        return True
    t = _core(a.get("media_title"))
    return bool(t) and t in (_core(m.get("name")), _core(f"{m.get('name') or ''} {m.get('version') or ''}"), _core(str(_song(q).get("name") or "").split(" - ", 1)[-1]))


def _spotify_at(spotify: dict, last: dict | None) -> float:
    """When Spotify itself last played, as far as anybody knows."""
    t = float(last["t"]) if (last or {}).get("kind") == "spotify" else 0.0
    if spotify.get("state") == "paused":
        try:
            t = max(t, datetime.fromisoformat(str((spotify.get("attributes") or {}).get("media_position_updated_at")).replace("Z", "+00:00")).timestamp())
        except ValueError:
            pass
    return t


def pick(qs: list[dict], spotify: dict, spotify_plays: bool, last: dict | None, recent_s: float) -> tuple[list[dict], bool]:
    """-> (the queue to move, is it too old). Nothing: it is Spotify's. More than one: can't tell.
    What plays now comes first. A queue that has stopped counts if it is recent, and then also instead of a Spotify that holds the same song."""
    have = sorted(filter(held, qs), key=used, reverse=True)
    on, off = [q for q in have if q.get("state") == "playing"], [q for q in have if q.get("state") != "playing"]
    fresh = [q for q in off if time.time() - used(q) <= recent_s]
    twin = next((q for q in on + fresh if same_song(q, spotify)), None) if spotify.get("state") in ("playing", "paused") else None
    if spotify_plays:  # Home Assistant can be slow to see that Spotify stopped; a queue from hours ago with the same song is another matter
        return ([twin] if twin and time.time() - used(twin) < 600 else []), False
    if on:
        return on, False
    if twin:
        return [twin], False
    at = _spotify_at(spotify, last)
    if fresh:
        if at > used(fresh[0]):
            return [], False
        return [q for q in fresh if used(fresh[0]) - used(q) < 60], False
    return (off[:1], True) if off and not at else ([], False)


def as_state(q: dict | None) -> dict:
    """A player that Home Assistant doesn't show, in its words."""
    if not q or not q.get("available"):
        return {"state": "unavailable", "attributes": {}}
    return {"state": q.get("state") or "idle", "attributes": {"friendly_name": q.get("display_name"), "media_title": song(q), "app_id": "music_assistant"}}


def sender(command: str, timeout: float = 45, **args):
    """For haact.call(caller=...): the same log and the same OKs as every other call, only sent to Music Assistant itself."""
    def send(domain, service, data, target):
        ask(command, timeout=timeout, **args)
        return {}
    return send


# --- pause, resume and skip on a player that Home Assistant doesn't show, or shows as unavailable: the app on his phone, in the car
SENDS = {"media_pause": "pause", "media_play": "play", "media_stop": "stop", "media_next_track": "next", "media_previous_track": "previous"}


def entity(q: dict) -> str:
    """What Home Assistant would call it."""
    return "media_player." + re.sub(r"\W+", "_", _n(q.get("display_name"))).strip("_")


def hidden(qs: list[dict] | None, states: list[dict]) -> list[dict]:
    """The queues with something in them that no player in Home Assistant stands for."""
    names, ids = set(), set()
    for s in states:
        a = s.get("attributes") or {}
        if str(s.get("entity_id")).startswith("media_player.") and s.get("state") not in (None, "unavailable", "unknown"):
            names.add(_n(a.get("friendly_name")))
            ids.add(a.get("active_queue"))
    return [q for q in qs or [] if held(q) and _n(q.get("display_name")) not in names and q["queue_id"] not in ids]


def instead(entities: list[str], service: str, state) -> object | None:
    """For haact.call: a command to a player that Home Assistant can't reach, sent to its queue. None: as always."""
    if service not in SENDS or len(entities) != 1 or not enabled():
        return None
    s = state(entities[0]) or {}
    if s.get("state") not in (None, "unavailable", "unknown"):
        return None
    q = next((q for q in read() or [] if entity(q) == entities[0] and q.get("available")), None)
    return sender("player_queues/" + SENDS[service], timeout=8, queue_id=q["queue_id"]) if q else None


def took(before: dict, service: str, wait_s: float = 2.0) -> bool | None:
    """Did it do that? None: can't be read."""
    end = time.monotonic() + wait_s
    while True:
        q = find(read(), queue_id=before["queue_id"])
        if q:
            done = {"media_play": q.get("state") == "playing", "media_next_track": q.get("current_index") != before.get("current_index") or not held(q),
                    "media_previous_track": q.get("current_index") != before.get("current_index") or position(q) < before["at"]}.get(service, q.get("state") != "playing")
            if done:
                return True
        if time.monotonic() >= end:
            return False if q else None
        time.sleep(0.15)


def came_along(had: dict, got: dict | None, waited: float = 0.0) -> str | None:
    """None: all of it, at the same song and place. Else what to say after "Playing in the loft"."""
    if not got:
        return ". I couldn't check whether the whole queue came along"
    a, b = int(had.get("items") or 0), int(got.get("items") or 0)
    if b < a:
        return f", but only {b} of the {a} queued songs came along"
    i, j, was, now = had.get("current_index"), got.get("current_index"), had["at"], position(got)
    if song(had) == song(got) and (i is None or j is None or i == j):
        return None if now >= was - 12 else ", but the song started over"
    d = float(_song(had).get("duration") or 0)
    if d and was + waited + 15 >= d and i is not None and j == i + 1:
        return None  # it was at its end
    return ", but not at the same song"
