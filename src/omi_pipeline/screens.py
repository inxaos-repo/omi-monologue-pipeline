"""Bob's list leaves the big screens when guest mode goes on, whoever put it there. Anything else that is shown stays.

Needs OMI_SCREENS_URL (the dashboard) and OMI_SCREENS_TOKEN. Without them nothing can be cleared, and the log says so.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.parse
import urllib.request

NAMES = ("wallach", "ecaz")


def _call(method: str, screen: str) -> dict:
    url = os.environ["OMI_SCREENS_URL"].rstrip("/") + "/api/wallach/spotlight?" + urllib.parse.urlencode({"screen": screen})
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + os.environ["OMI_SCREENS_TOKEN"]}, method=method)
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read() or b"{}") or {}


def _list_on(screen: str) -> bool:
    d = _call("GET", screen)
    if d.get("screen") != screen:
        raise ValueError("not an answer about this screen")
    return bool((d.get("showing") or {}).get("list"))  # nothing shown: no "showing" at all


def _clear(screen: str) -> bool:
    """True = no list there (any more)."""
    try:
        if _list_on(screen):
            _call("DELETE", screen)
            print(f"[omi-screens] guest mode: the list is off {screen}", flush=True)
            return not _list_on(screen)
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[omi-screens] {screen}: {type(e).__name__}", flush=True)
        return False


def _run(waits: tuple = (0, 2, 5, 10)) -> None:
    from . import guests, voiceguard
    left: list[str] = []
    for n, wait in enumerate(waits):  # more than once: one that was asked for just before can still come up
        time.sleep(wait)
        if not guests.on():
            return
        left = [s for s in NAMES if not _clear(s)]
        if not left and n:
            return
    voiceguard.telegram_send("⚠️ Guest mode is on, but I couldn't check or clear your list on " + " and ".join({"wallach": "Wallach", "ecaz": "the Loft screen"}[s] for s in left) + ".")


def clear_lists() -> threading.Thread | None:
    """Beside the command: guest mode itself never waits for a screen."""
    if not (os.environ.get("OMI_SCREENS_URL") and os.environ.get("OMI_SCREENS_TOKEN")):
        print("[omi-screens] OMI_SCREENS_URL / OMI_SCREENS_TOKEN not set: a list on a screen stays until its time is up", flush=True)
        return None
    th = threading.Thread(target=_run, daemon=True, name="clear-lists")
    th.start()
    return th
