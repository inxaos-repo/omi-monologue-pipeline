"""Bob's answer through a room's own big speakers, while Music Assistant plays there.

OMI_ROOM_VOICE = {"<room>": {"player": <Music Assistant player>, "volume": <what has the volume>, "tts": <tts entity>, "of": 80,
                          "listen": 30, "before": 48, "voice": 60, "above": 3, "least": 15, "max": 0.82, "fade": 4, "fade_ms": 30}}.
"fade": 4 = down in steps of at most 4 of 80, "fade_ms" apart, "fade_most_ms" (500) in all; without it in one.
Unset or {} = off: every answer comes from the speaker or phone, as before.

Damon's levels for the Loft, in steps of the receiver (2026-12-25, after a demo at 57): the music goes to "listen" while he talks, to "before" just before the clip,
and Bob speaks at "voice". Nothing of this raises the music: below 30 it stays, below 48 there is no step up. Bob is "above" his level by 3 steps, as in the demo, at
most at "voice" and at least at "least"; with louder music as loud as that.
Music Assistant mixes the clip over the music (18 dB quieter meanwhile), sets the volume for it and then puts back what it found, a step or two off. So duck.py keeps
the dip until the announcement is really over, and restores the level from before the first dip.

One answer, one speaker. Sent = never said anywhere else; only if it certainly wasn't sent does the old speaker say it.

Every answer there, "Done." as well (Damon, 2026-12-25), except: questions (the room speaker opens its microphone after those); "Paused.", "Stopped." and
"Muted.", because nothing plays then to mix into, and it would start or switch on a player; and anything about a move, which takes this very player along.
Those come from the speaker he asked. The length doesn't matter (Damon, 2026-12-25): music plays there, so the answer comes from there.

Time until he hears it: 2.9 s for AirPlay, measured, plus rendering, because the clip must be complete first: 1.1 s for a few words, 0.6 of the length for more.
Music Assistant plays what it has after 30 s, so a long clip would be cut: Home Assistant renders it first (ready()) and keeps it, and then it is sent.
1209 characters took 50 s to render (2026-12-25). A fixed line such as "Skipped." is rendered once.
"""
from __future__ import annotations

import json
import os
import threading
import time

MOVES = {"music_move"}
QUIET = {"paused.", "stopped.", "muted."}
NOT_ANSWERS = ("voice-ack", "voice-music-move", "followup", "outreach", "automation")  # lines of the phone that aren't the answer to what he asked
SURE_S = 2.0  # refused this soon: nothing can have been heard yet
_lock = threading.Lock()
_one: dict[str, threading.Lock] = {}  # player -> one announcement at a time
said: list[dict] = []  # {room, text, t0, end}: what was said through big speakers, end None = now


def rooms() -> dict:
    from . import where
    try:
        d = json.loads(os.environ.get("OMI_ROOM_VOICE") or "{}")
        return {where.key(k): v for k, v in d.items() if isinstance(v, dict) and v.get("player") and v.get("volume")} if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _playing(player: str) -> bool:
    from . import duck, media
    s = duck._get(player)
    return bool(s) and s.get("state") == "playing" and media._ma(s)


def usable(room: str | None) -> dict | None:
    """The room's settings if answers go through its big speakers right now. Reads only; nothing is switched on for this."""
    from . import guests, mode, where
    c = rooms().get(where.key(room))
    return c if c and not guests.on() and mode.speech_allowed() and _playing(c["player"]) else None


def _step(c: dict, name: str) -> float | None:
    return float(c[name]) / float(c.get("of", 80)) if c.get(name) is not None else None


def listening_level(volume: str) -> float | None:
    """While he talks: a room's own number for this receiver, None = the usual share of the level."""
    return next((_step(c, "listen") for c in rooms().values() if c["volume"] == volume), None)


def fade(volume: str) -> tuple[float, float, float] | None:
    """How this receiver goes down when he speaks: (largest step, seconds between two, seconds at most). None = in one step."""
    c = next((c for c in rooms().values() if c["volume"] == volume), None)
    return (_step(c, "fade"), float(c.get("fade_ms", 30)) / 1000, float(c.get("fade_most_ms", 500)) / 1000) if c and c.get("fade") else None


def voice_level(c: dict, his: float) -> float:
    of, most = float(c.get("of", 80)), float(c.get("max", 0.82))
    if c.get("voice") is None:
        return max(min(his + float(c.get("steps", 7)) / of, most), min(his, most))
    v = max(his + float(c.get("above", 3)) / of, float(c.get("least", 15)) / of)
    return min(max(min(v, _step(c, "voice")), his), most)


def target(room: str | None, text: str, kind: str | None = None) -> dict | None:
    from . import duck, where
    c = rooms().get(where.key(room))
    if not c or text.rstrip().endswith("?") or kind in MOVES or text.strip().lower() in QUIET or not usable(room):
        return None
    base = duck.real_level(duck._get(c["volume"]))
    if base is None:
        return None
    return {**c, "room": room, "level": voice_level(c, base)}


def for_worn(device: str, text: str | None = None, kind: str | None = None) -> dict | None:
    """The phone or pendant has an answer to a request: is he in a room whose big speakers play? Decided as late as possible, from every wake known by now."""
    from . import turns, where
    if not rooms() or not (when := turns.asked_between(device)):
        return None  # nobody asked
    room = where.guess(device, *when)["room"]
    return target(room, text, kind) if text is not None else usable(room)


OVERTAKEN = "not said, because you spoke again before it was ready"


def start(t: dict, text: str, done, may=None) -> threading.Thread:
    """Beside the turn. done(result, began, ended): said | unknown (sent, no answer) | not sent | overtaken (he spoke again before it could begin).
    may() is asked at the last moment before the clip goes out; False = the answer has been taken back."""
    from . import duck
    key = duck.hold_voice(t["volume"], t["level"], most=90 + len(text) / 5)  # before the turn ends: the music must not come up in between

    asked = time.time()

    def work():
        began, res = asked, "not sent"
        try:
            with _lock:
                one = _one.setdefault(t["player"], threading.Lock())
            with one:
                began = time.time()
                res = _say(t, text, asked, may)
        except Exception as e:  # noqa: BLE001
            print(f"[omi-aloud] {type(e).__name__}: {e}", flush=True)
        finally:
            duck.release_voice(t["volume"], key)
        print(f"[omi-aloud] {t['room']}: {len(text)} characters at {t['level']:.2f}, {time.time() - began:.1f} s: {res}", flush=True)
        done(res, began, time.time())
    th = threading.Thread(target=work, daemon=True, name="aloud")
    th.start()
    return th


def ready(text: str, tts: str) -> bool:
    """Home Assistant renders the whole clip and keeps it, so the player has it at once. No sound. False = no clip: nothing was sent anywhere."""
    from . import media
    t0 = time.time()
    try:
        path = (media._ha("POST", "/api/tts_get_url", {"engine_id": tts, "message": text}, timeout=20) or {})["path"]
        n = media._fetch(path, timeout=30 + len(text) / 8)
        if n > 1000:
            return True
        why = f"only {n} bytes"
    except Exception as e:  # noqa: BLE001
        why = f"{type(e).__name__}: {e}"
    print(f"[omi-aloud] no clip after {time.time() - t0:.1f} s: {why}", flush=True)
    return False


def _say(t: dict, text: str, asked: float, may=None) -> str:
    from . import clips, duck, haact, where
    if where.newer(t["room"], asked):  # it waited behind another answer
        return "overtaken"
    tts = t.get("tts", "tts.xtts_bridge")
    if not usable(t["room"]):
        return "not sent"
    clip = ready(text, tts)
    if where.newer(t["room"], asked):  # "stop", or the next question: nobody wants the old answer now, on any speaker
        return "overtaken"
    if not clip:
        return "not sent"
    if clips.let_through(t["player"]):  # "pause" during the last answer goes before this one
        time.sleep(0.5)
    if not usable(t["room"]):  # guests or silent mode since then, or the music has stopped: Music Assistant would switch the player on for this
        return "not sent"
    if (lvl := duck.before_clip(t["volume"], _step(t, "before"), lambda his: voice_level(t, his))) is not None:
        t["level"] = lvl  # he may have turned the knob since
    if may is not None and not may():
        return "overtaken"
    rec = {"room": t["room"], "text": text, "t0": time.time(), "end": None}
    with _lock:
        said.append(rec)
        del said[:-20]
    try:
        r = haact.call("music_assistant", "play_announcement", {"message": text, "tts_entity_id": tts, "use_pre_announce": False,
                                                                "announce_volume": round(t["level"] * 100)}, entities=[t["player"]], path="fast", transcript="[answer]")
        took = time.time() - rec["t0"]
        if r.get("unknown"):  # it may be playing still
            time.sleep(max(0.0, float(os.environ.get("OMI_ALOUD_LEAD_S", "6")) + len(text) / 9 - took))
        return "said" if r.get("ok") else "unknown" if r.get("unknown") or took > SURE_S else "not sent"
    finally:
        rec["end"] = time.time()


def own_words(room: str | None, text: str, since: float | None, now: float) -> bool:
    """This room's microphone heard Bob from the big speakers. Judged by the real start and end, and only by his own words: a real request during an answer counts."""
    from . import ledger, where
    if text.rstrip().endswith("?"):
        return False
    heard = ledger.norm(text)
    with _lock:
        lines = [x for x in said if where.key(x["room"]) == where.key(room) and x["t0"] <= now and (x["end"] or now) >= (since or now - 8) - 1]
    return any(heard == ledger.norm(x["text"]) or len(heard.split()) >= 3 and ledger.similarity(heard, ledger.norm(x["text"])) >= 0.8 for x in lines)


def reset() -> None:  # tests
    with _lock:
        said.clear()
        _one.clear()
