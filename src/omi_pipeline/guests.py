"""Guest mode: one switch that turns every house speaker into a shared one (no private notes, chats or answers there).

Off by default. State: $OMI_INTAKE_DIR/guests.json, next to mode.json; no deploy to flip it.
Anyone may turn it on, also by voice. Turning it off gives speakers more access, so that only works from Telegram.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

OFF_FROM = ("telegram", "main")
_CMD = re.compile(r"(?:/guests?|(?:hey |ok(?:ay)? )?(?:bob )?(?:please )?(?:turn |switch )?(?:(on|off) )?(?:the )?guests? mode)(?: (on|off|status))?")


def _path() -> Path:
    return Path(os.environ.get("OMI_INTAKE_DIR", "/data/intake")) / "guests.json"


def on() -> bool:
    try:
        return json.loads(_path().read_text())["on"] is not False
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError):
        return True  # unreadable: the careful side


def words(text: str) -> str:
    """For the normal output: what was said, or only how much of it while guests are here (or nobody knows)."""
    return f"({len((text or '').split())} words)" if on() else repr(text)


def set_on(value: bool, source: str) -> bool:
    if not value and source not in OFF_FROM:
        raise PermissionError("Guest mode can only be turned off from Telegram.")
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(f".tmp{os.getpid()}")
    tmp.write_text(json.dumps({"on": bool(value), "at": time.time(), "source": source}))
    os.replace(tmp, p)
    from . import media
    media.remember(None)  # "resume" must not bring back what was paused before the guests came, or by them
    if value:
        from . import screens
        screens.clear_lists()
    return on()


def handle_command(text: str, source: str) -> dict | None:
    """'/guests on|off|status' or 'guest mode on|off'. Confirmed in Telegram. None = not this command."""
    from . import voiceguard
    m = _CMD.fullmatch(re.sub(r"[^a-z/ ]+", " ", (text or "").lower()).strip().replace("  ", " "))
    if not m:
        return None
    want = m[1] or m[2]
    from . import room
    if want == "on" and not any(room.one_brain(d) for d in room.speakers()):  # nothing would change, so don't say it did
        voiceguard.telegram_send("👥 Guest mode does nothing yet: the house speakers aren't on the new setup. Not turned on.")
        return {"action": "guests", "on": on(), "refused": "not in use yet"}
    if want in ("on", "off"):
        try:
            set_on(want == "on", source)
        except PermissionError as e:
            voiceguard.telegram_send(f"⚠️ {e} Send /guests off here.")
            return {"action": "guests", "on": on(), "refused": str(e)}
    voiceguard.telegram_send("👥 Guest mode is on: house speakers don't use your notes or chats and say nothing private." if on()
                             else "🏠 Guest mode is off: house speakers may say private things, except passwords and codes.")
    return {"action": "guests", "on": on()}
