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

"after_pause": "NETWORK" = "Paused." and "Stopped." come from the player that was just paused, whichever device heard him (Damon, 2026-12-25). Unset = off. The value is
the input the receiver must still be on: a clip switches a receiver on, or over to its own input. The pause itself never waits for this. Music Assistant plays the
clip as a stream of its own on a paused player, keeps the queue and the position, and starts nothing afterwards (controllers/players/announcements.py). Not sent if
he has said anything else or the player got another command since; and "resume" during the clip waits for its end (clips.py). In another room than the player's
the speaker there says it. "Muted." stays where it was.

"filler": 2.5 = when an answer takes longer than that, the small speaker he asked says a short line ("Give me a moment."), once (room.run). Unset = off.

"stop": true = "Hey Bob" while an answer plays stops it: the player goes down at once and stays down until the clip is over (duck.hush), and he is listened to. If he
then says nothing, the answer goes to Telegram. Unset = it plays on.

Time until he hears it: 2.9 s for AirPlay, measured, plus rendering, because the clip must be complete first: 1.1 s for a few words, 0.6 of the length for more.
Music Assistant plays what it has after 30 s, so a long clip would be cut: Home Assistant renders it first (ready()) and keeps it, and then it is sent.
1209 characters took 50 s to render (2026-12-25). A fixed line such as "Skipped." is rendered once.
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
import uuid

from . import env

MOVES = {"music_move"}
QUIET = {"paused.", "stopped.", "muted."}
NOT_ANSWERS = ("voice-ack", "voice-music-move", "followup", "outreach", "automation")  # lines of the phone that aren't the answer to what he asked
AFTER = {"paused.", "stopped."}
AFTER_S = 15.0  # this long after the pause it is still about that pause
SURE_S = 2.0  # refused this soon: nothing can have been heard yet
_lock = threading.Lock()
_one: dict[str, threading.Lock] = {}  # player -> one announcement at a time
said: list[dict] = []  # {room, text, t0, end}: what was said through big speakers, end None = now


NUMBERS = {"of": 80, "max": 0.82, "steps": 7, "above": 3, "least": 15, "fade_ms": 30, "fade_most_ms": 500, "listen": None, "before": None, "voice": None, "fade": None, "rise": None, "rise_ms": 80, "filler": None}


def _checked(room: str, c: dict) -> dict:
    """A number that isn't one is left out: its default counts, or that step isn't taken."""
    bad = [k for k in NUMBERS if k in c and (c[k] is None or math.isnan(env.number(c[k], math.nan, f"OMI_ROOM_VOICE {room} {k}")) or k == "of" and float(c[k]) <= 0)]
    return {k: v for k, v in c.items() if k not in bad} if bad else c


def rooms() -> dict:
    from . import where
    try:
        d = json.loads(os.environ.get("OMI_ROOM_VOICE") or "{}")
        return {where.key(k): _checked(k, v) for k, v in d.items() if isinstance(v, dict) and v.get("player") and v.get("volume")} if isinstance(d, dict) else {}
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


def own_line(room: str | None) -> float:
    """After how many seconds the small speaker there says a short line of its own. 0 = it can't: not set, or no music plays, or guests."""
    return max(0.0, float((usable(room) or {}).get("filler") or 0))


def confirms(entity: str) -> bool:
    return any(c["player"] == entity and c.get("after_pause") for c in rooms().values())


def quick(kind: str | None, text: str) -> bool:
    return kind in QUICK or text.strip().lower() in QUIET


def _still_paused(t: dict) -> bool:
    """The player he paused can say so itself: paused, its receiver on and on the same input, and nothing else plays through it. Reads only."""
    from . import clips, duck, guests, media, mode
    p, r = duck._get(t["player"]) or {}, duck._get(t["volume"]) or {}
    if guests.on() or not mode.speech_allowed() or p.get("state") not in ("paused", "idle") or not media._ma(p):
        return False
    if r.get("state") not in ("on", "playing", "paused", "idle") or str((r.get("attributes") or {}).get("source") or "").lower() != str(t["after_pause"]).lower():
        return False
    s = duck._get(media.PREFERRED) or {}
    if s.get("state") == "playing" and duck.loud_of({**s, "entity_id": media.PREFERRED}) == t["volume"]:
        return False
    return clips.just_stopped(t["player"], t["volume"], 60) == t["since"]


def _after_pause(room: str | None) -> dict | None:
    """The player that was just paused, for "Paused.". room = where he is, None = unknown."""
    from . import clips, duck, where
    for k, c in rooms().items():
        if not c.get("after_pause") or room and where.key(room) != k or not room and where._away():
            continue
        if (n := clips.just_stopped(c["player"], c["volume"], AFTER_S)) is None:
            continue
        t = {**c, "room": room or k, "since": n}
        base = duck.real_level(duck._get(c["volume"]))
        if base is not None and _still_paused(t):
            return {**t, "level": voice_level(c, base)}
    return None


def _fits(t: dict) -> bool:
    return _still_paused(t) if "since" in t else bool(usable(t["room"]))


def _gone_on(t: dict, asked: float) -> bool:
    """He has asked for something else since. After a pause that is anything, in any room, and also the music playing again."""
    from . import clips, duck, where
    if "since" not in t:
        return where.newer(t["room"], asked)
    return (where.newer_anywhere(asked) or clips.number([t["player"], t["volume"]]) > t["since"]
            or (duck._get(t["player"]) or {}).get("state") == "playing")


def _step(c: dict, name: str) -> float | None:
    return float(c[name]) / float(c.get("of", 80)) if c.get(name) is not None else None


def listening_level(volume: str) -> float | None:
    """While he talks: a room's own number for this receiver, None = the usual share of the level."""
    return next((_step(c, "listen") for c in rooms().values() if c["volume"] == volume), None)


def fade(volume: str) -> tuple[float, float, float] | None:
    """How this receiver goes down when he speaks: (largest step, seconds between two, seconds at most). None = in one step."""
    c = next((c for c in rooms().values() if c["volume"] == volume), None)
    return (_step(c, "fade"), float(c.get("fade_ms", 30)) / 1000, float(c.get("fade_most_ms", 500)) / 1000) if c and c.get("fade") else None


def rise(volume: str) -> tuple[float, float] | None:
    """How it comes back: (largest step, seconds between two). None = in one step."""
    c = next((c for c in rooms().values() if c["volume"] == volume), None)
    return (_step(c, "rise"), float(c.get("rise_ms", 80)) / 1000) if c and c.get("rise") else None


def voice_level(c: dict, his: float) -> float:
    of, most = float(c.get("of", 80)), float(c.get("max", 0.82))
    if c.get("voice") is None:
        return max(min(his + float(c.get("steps", 7)) / of, most), min(his, most))
    v = max(his + float(c.get("above", 3)) / of, float(c.get("least", 15)) / of)
    return min(max(min(v, _step(c, "voice")), his), most)


def target(room: str | None, text: str, kind: str | None = None) -> dict | None:
    from . import duck, where
    if text.strip().lower() in AFTER:
        return _after_pause(room)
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


QUICK = {"media", "music_move", "ha", "mode", "confirmation", "confirm"}  # "Skipped." is worth nothing once he has gone on; a failure is in Telegram anyway
OVERTAKEN = "not said, because you spoke again before it was ready"
LOST = "not said, because I was restarted before it was ready"
TTS = "tts.xtts_bridge"


def slow(text: str) -> bool:
    """Takes so long to render that the music plays on meanwhile, and goes down when the clip is there: 150 characters took 6 s, 1209 took 50 s."""
    return len(text) > env.num("OMI_ALOUD_DIP_CHARS", "150")


def start(t: dict, text: str, done, told: bool = False, may=None) -> threading.Thread:
    """Beside the turn. done(result, began, ended): said | unknown (sent, no answer) | not sent | overtaken (he spoke again before it could begin) |
    told (this process was taken for gone, and the text is in Telegram).
    told = all of it is in Telegram already. may() -> False = he went on with his question, and this answer has been taken back."""
    from . import duck
    asked, key = time.time(), None
    hold = lambda t, dip=False: duck.hold_voice(t["volume"], t["level"], most=90 + len(text) / 5, dip=dip)  # noqa: E731
    if not slow(text):
        key = hold(t)  # before the turn ends: for a short answer the music must not come up in between
    mine = _wait(text, told or "since" in t)  # "Paused." after a restart is worth nothing

    def work():
        nonlocal t, key, text
        began, res = asked, "not sent"
        try:
            with _lock:
                one = _one.setdefault(t["player"], threading.Lock())
            with one:
                began = time.time()
                res = _prepare(t, text, asked)
                if not res and not key:  # he may have changed the volume meanwhile, or paused
                    if now := target(t["room"], text):
                        t = now
                        key = hold(t, dip=True)
                    else:
                        res = "not sent"
                if not res:
                    res = "overtaken" if _gone_on(t, asked) else "not sent" if not _fits(t) else None
                if not res:
                    from . import late
                    if (true := late.now(text)) != text and ready(true, t.get("tts", TTS)):  # it happened while this waited
                        text = true
                    # after a skip the old song is still in the speakers: the music isn't turned up for "Skipped.", and Bob speaks over the quiet music
                    before = None if duck.changing(t["volume"], 5) and len(text.split()) <= 3 else _step(t, "before")
                    if (lvl := duck.before_clip(t["volume"], before, lambda his: voice_level(t, his))) is not None:
                        t["level"] = lvl  # he may have turned the knob since
                    res = _send(t, text, mine) if may is None or may() else "overtaken"
        except Exception as e:  # noqa: BLE001
            res = res or "not sent"
            print(f"[omi-aloud] {type(e).__name__}: {e}", flush=True)
        finally:
            if res == "not sent" and "since" in t and _gone_on(t, asked):
                res = "overtaken"  # it would not be true any more
            if key:
                duck.release_voice(t["volume"], key)
            if not _take(mine):
                res = "told"
        print(f"[omi-aloud] {t['room']}: {len(text)} characters at {t['level']:.2f}, {time.time() - began:.1f} s: {res}", flush=True)
        done(res, began, time.time())
    th = threading.Thread(target=work, daemon=True, name="aloud")
    th.start()
    return th


def _prepare(t: dict, text: str, asked: float) -> str | None:
    """Everything before the clip is sent. None = it may go."""
    from . import clips, where
    if _gone_on(t, asked):  # it waited behind another answer
        return "overtaken"
    if not _fits(t):
        return "not sent"
    clip = ready(text, t.get("tts", TTS))
    end = time.monotonic() + 25
    while where.listening(t["room"], where.last_asked(t["room"])) and not _gone_on(t, asked) and time.monotonic() < end:
        time.sleep(0.05)  # not over his words; and if it was only noise, or Bob himself, the answer is still wanted
    if _gone_on(t, asked):  # "stop", or the next question: nobody wants the old answer now, on any speaker
        return "overtaken"
    if clip and clips.let_through(t["player"]):  # "pause" during the last answer goes before this one
        time.sleep(0.5)
    return None if clip and _fits(t) else "not sent"  # guests, silent mode or no music since then: the player would be switched on for this


# --- an answer that waits must not get lost in a restart, nor be said and written both
# Two processes overlap at every rollout: the old one goes on speaking for up to half a minute. So each has its own file and shows every 2 s that it is alive.
_me = uuid.uuid4().hex[:8]
_pending: dict[str, str] = {}
_beat: list[threading.Thread | None] = [None]
BEAT_S, GONE_S, LOOK_FOR_S = 2.0, 12.0, 180.0


def _dir():
    from pathlib import Path
    d = os.environ.get("OMI_INTAKE_DIR")
    return Path(d) if d else None


def _file():
    d = _dir()
    return d / f"aloud-{_me}.json" if d else None


def _wait(text: str, told: bool) -> str | None:
    if told or not _file():
        return None
    mine = uuid.uuid4().hex[:8]
    with _lock:
        _pending[mine] = text
        _save()
        if not _beat[0] or not _beat[0].is_alive():
            _beat[0] = threading.Thread(target=_alive, daemon=True, name="aloud-alive")
            _beat[0].start()
    return mine


def _alive() -> None:
    while True:
        time.sleep(BEAT_S)
        with _lock:
            if not _pending:
                _beat[0] = None
                return
            try:
                os.utime(_file())
            except OSError:
                pass  # taken: _take() sees it


def _take(mine: str | None) -> bool:
    """It is about to be said, or needn't be any more. False = the next process thought this one was gone and has written it to him already."""
    if mine is None:
        return True
    with _lock:
        if _pending.pop(mine, None) is None:
            return True
        there = _file().exists()
        _save() if there else None
        return there


def _save() -> None:  # under _lock
    p = _file()
    try:
        if not _pending:
            p.unlink(missing_ok=True)
            return
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(_pending))
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)
    except OSError as e:
        print(f"[omi-aloud] {e}", flush=True)


def recover(look_for: float | None = None) -> int:
    """At the start, and for a while: what a process that is really gone still had to say goes to Telegram, once."""
    from . import voiceguard
    d, n, end = _dir(), 0, time.monotonic() + (LOOK_FOR_S if look_for is None else look_for)
    while d:
        for p in d.glob("aloud-*.json"):
            try:
                if p == _file() or time.time() - p.stat().st_mtime < GONE_S:
                    continue  # it lives, and may still say it
                mine = p.with_name(p.name + ".told")
                os.rename(p, mine)  # only one process gets it; and rather lost than twice
                left = json.loads(mine.read_text())
                mine.unlink(missing_ok=True)
                for text in left.values() if isinstance(left, dict) else ():
                    voiceguard.telegram_send(f"🔇 ({LOST}) {text}")
                    n += 1
            except (OSError, ValueError):
                continue
        if time.monotonic() >= end:
            break
        time.sleep(BEAT_S)
    return n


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


def _send(t: dict, text: str, mine: str | None) -> str:
    """-> said | unknown | not sent | told"""
    from . import haact
    if not _take(mine):  # from here on it is said, with or without us
        return "told"
    rec = {"room": t["room"], "text": text, "t0": time.time(), "end": None}
    with _lock:
        said.append(rec)
        del said[:-20]
    try:
        r = haact.call("music_assistant", "play_announcement", {"message": text, "tts_entity_id": t.get("tts", TTS), "use_pre_announce": False,
                                                                "announce_volume": round(t["level"] * 100)}, entities=[t["player"]], path="fast", transcript="[answer]",
                       after=(t["since"], [t["player"], t["volume"]]) if "since" in t else None)
        if r.get("replaced"):
            with _lock:
                said[:] = [x for x in said if x is not rec]
            return "overtaken"
        took = time.time() - rec["t0"]
        if r.get("unknown"):  # it may be playing still
            time.sleep(max(0.0, env.num("OMI_ALOUD_LEAD_S", "6") + len(text) / 9 - took))
        return "said" if r.get("ok") else "unknown" if r.get("unknown") or took > SURE_S else "not sent"
    finally:
        rec["end"] = time.time()


STOPPED = "you stopped this"


def stop(room: str | None, heard: float, dip: threading.Thread | None = None) -> bool:
    """He said "Hey Bob" there. True = an answer was playing, and it is as good as over. What still waits is held by where.listening, and dropped once he asks.
    dip = his new question joins the volume dip there; that comes first, or a very short turn ends before it was known."""
    from . import duck, where
    c = rooms().get(where.key(room))
    if not c or not c.get("stop"):
        return False
    with _lock:
        rec = next((x for x in said if x["end"] is None and where.key(x["room"]) == where.key(room) and x["t0"] < heard and not x.get("stopped")), None)
        if not rec:
            return False
        rec["stopped"] = time.time()

    kept = _wait(rec["text"], False)  # until it is clear whether he asks something: a restart meanwhile would lose it

    def work():
        if dip:
            dip.join(1)
        ok = duck.hush(c["volume"])
        print(f"[omi-aloud] {rec['room']}: stopped by \"Hey Bob\" after {rec['stopped'] - rec['t0']:.1f} s, turned down: {ok}", flush=True)
        end = time.monotonic() + 45
        time.sleep(env.num("OMI_STOPPED_WAIT_S", "8"))
        while where.listening(rec["room"]) and time.monotonic() < end:
            time.sleep(0.2)
        mine = _take(kept)  # False: the next process has sent it already
        if mine and not where.newer(rec["room"], heard) and not quick(None, rec["text"]):  # it woke for nothing, perhaps for Bob himself
            from . import voiceguard
            voiceguard.telegram_send(f"🔇 ({STOPPED}) {rec['text']}")
    threading.Thread(target=work, daemon=True, name="stopped").start()
    return True


def stop_worn(device: str, wake_ms, dip: threading.Thread | None = None) -> bool:
    """The same from the phone, which tells it with the first piece of the recording. Only in the room he is in."""
    from . import clock, where
    if not wake_ms or not any(c.get("stop") for c in rooms().values()) or not any(x["end"] is None for x in said):
        return False
    at = clock.ours(device, float(wake_ms) / 1000)
    return stop(where.guess(device, at - 3)["room"], at, dip)


def own_words(room: str | None, text: str, since: float | None, now: float) -> bool:
    """This room's microphone heard Bob from the big speakers. Judged by the real start and end, and only by his own words: a real request during an answer counts."""
    from . import ledger, where
    if text.rstrip().endswith("?"):
        return False
    heard = ledger.norm(text)
    with _lock:
        lines = [x for x in said if where.key(x["room"]) == where.key(room) and x["t0"] <= now and (x["end"] or now) >= (since or now - 9)]
    return any(heard == ledger.norm(x["text"]) or len(heard.split()) >= 3 and ledger.similarity(heard, ledger.norm(x["text"])) >= 0.8
               or since and x["t0"] > since and _cut_short(heard, ledger.norm(x["text"])) for x in lines)


def _cut_short(heard: str, line: str) -> bool:
    """"Skip." for Bob's "Skipped.", "Pause" for "Paused.": the microphone was open already when he began, so nobody called it for this (2026-12-26 12:55, one
    "next" skipped two songs). Called during or after his line, the same word is a request."""
    h, w = heard.split(), line.split()
    return 0 < len(h) <= len(w) <= 3 and all(len(a) >= 2 and b.startswith(a) for a, b in zip(h, w)) and 2 * len("".join(h)) >= len("".join(w[:len(h)]))


def reset() -> None:  # tests
    with _lock:
        said.clear()
        _one.clear()
        _pending.clear()
