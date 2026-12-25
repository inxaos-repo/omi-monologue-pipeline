"""Wake a phone that sleeps between two polls, so that a line for it is spoken now or not at all.

An idle phone asks for speech only every 90 s or so. When a line is queued and no poll is open, Home Assistant's companion app on that phone is
asked to send our app a broadcast, and our app polls at once. The message holds no text and nothing about the line.

OMI_PHONE_WAKE = {"<device>": {"notify": "notify.mobile_app_x", "package": "<our app>", "action": "<its action>"}}. Empty = off: such a phone
then behaves as before. Fields: https://companion.home-assistant.io/docs/notifications/notification-commands#broadcast-intent
"""
from __future__ import annotations

import json
import os
import re
import time

_last: dict[str, float] = {}


def conf(device: str) -> dict | None:
    try:
        c = json.loads(os.environ.get("OMI_PHONE_WAKE") or "{}").get(device)
        ok = (re.fullmatch(r"notify\.mobile_app_\w+", c["notify"]) and re.fullmatch(r"[A-Za-z]\w*(?:\.\w+)+", c["package"])
              and re.fullmatch(r"[A-Za-z]\w*(?:\.\w+)+", c["action"]))
        return c if ok else None
    except (ValueError, AttributeError, TypeError, KeyError):
        return None


def wake(device: str, now: float | None = None) -> bool:
    """True if Home Assistant took it. At most one every OMI_PHONE_WAKE_GAP_S: one wake keeps the phone polling for minutes."""
    c, now = conf(device), now or time.time()
    if not c or now - _last.get(device, 0) < float(os.environ.get("OMI_PHONE_WAKE_GAP_S", "5")):
        return False
    _last[device] = now
    from . import haact
    try:
        haact._default_call("notify", c["notify"].split(".", 1)[1], {
            "message": "command_broadcast_intent",
            "data": {"ttl": 0, "priority": "high", "intent_package_name": c["package"], "intent_action": c["action"]}}, None)
    except Exception as e:  # noqa: BLE001 - then the time limit decides
        print(f"[omi-speak] could not wake {device}: {type(e).__name__}", flush=True)
        return False
    print(f"[omi-speak] woke {device}", flush=True)
    return True
