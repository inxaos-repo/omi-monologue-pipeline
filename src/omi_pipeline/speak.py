"""Outbound speech (Bob's voice) for phone bridges: queue -> Higgs TTS on the GPU host -> phone plays.

Speech OUTPUT path only. Nothing here acts on voice input; queued utterances come only from
authenticated callers (test trigger / future Bob reply path). See plans/one-bob-architecture.

Endpoints (Bearer $OMI_INGEST_TOKEN):
  POST /v1/speak?device=D             body JSON {"text": "...", "voice"?: "bob"} -> 202 {"id", "device", "chars"}
  POST /v1/speak/test?device=D        queue a canned test line (body optional)  -> 202 {...}
  GET  /v1/speak/next?device=D&wait=25  long-poll: 200 {"id","text","voice","queued_at","audio"} or 204
  GET  /v1/speak/audio?id=ID          streams raw PCM s16le mono (X-Sample-Rate: 24000) from Higgs as it renders
  GET  /v1/speak/result?id=ID&wait=20  {"state": waiting|playing|said|telegram|dropped|lost}; "said" = the phone reported that it played
  POST /v1/speak/played?device=D      body JSON {"id","ttfa_ms","played_ms","bytes"} -> 200 (logged + metrics)

The queue is in-memory (utterances are ephemeral; a pod restart drops undelivered ones) and
items expire after OMI_SPEAK_TTL_S (default 120s) so stale speech never plays late.

A phone that can be woken (OMI_PHONE_WAKE, see phonewake.py) is followed line by line (_follow): it is woken if it isn't listening, must fetch
the line within OMI_PHONE_FETCH_S (15), and must report that it played. Otherwise the text goes to Telegram, once, and is not spoken any more.

Env: OMI_TTS_URL (e.g. http://<ix-host>:8040/v1/audio/speech; unset -> /v1/speak* return 503),
OMI_TTS_MODEL (bosonai/higgs-tts-3-4b), OMI_TTS_VOICE (bob), OMI_SPEAK_TTL_S (120),
OMI_SPEAK_MAX_CHARS (1500, about 95 s; the turn is closed after 120 s), OMI_TTS_PART_CHARS (380: longer text is rendered in
parts, see longspeech.py).
"""
from __future__ import annotations

import base64
import json
import os
import random
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import deque
from pathlib import Path

from . import voices

SAMPLE_RATE = 24000
TEST_LINES = [
    "Testing, testing. This is Bob, coming to you live from a GPU in the basement.",
    "Voice check. If you can hear this, the speech path works, and I'm insufferably pleased about it.",
    "Hello, boss. This is a test of Bob's outbound voice. No actions were taken. Probably.",
]

_cv = threading.Condition()
_queues: dict[str, deque] = {}
_items: dict[str, dict] = {}
_polls: dict[str, int] = {}  # polls open now
_poll_end: dict[str, float] = {}


def tts_url() -> str | None:
    return os.environ.get("OMI_TTS_URL") or None


def ttl() -> float:
    return float(os.environ.get("OMI_SPEAK_TTL_S", "120"))


def max_chars() -> int:
    return int(os.environ.get("OMI_SPEAK_MAX_CHARS", "1500"))


# Per-source freshness: a short spoken reply is only worth playing soon after it was queued. When the
# phone is offline (wifi->cellular without VPN) it would otherwise play up to OMI_SPEAK_TTL_S later.
SHORT_TTL_SOURCES = ("voice-ack", "voice-confirm", "voice-ha", "voice-media", "voice-music-move",
                     "voice-answer", "voice-fast", "api", "followup")
expired_log: list[dict] = []


def managed(device: str | None) -> bool:
    from . import phonewake
    return phonewake.conf(device or "") is not None


def _confirm_by(item: dict) -> float:
    """By when a fetched line must have been reported as played: rendering, playing (about 15 characters a second) and some slack."""
    by = item["delivered_at"] + float(os.environ.get("OMI_PHONE_CONFIRM_S", "20")) + len(item.get("text", "")) / 10
    if broke := item.get("broke_at"):  # the connection is gone: what the phone has is over soon, and it says so if it still can
        by = min(by, max(broke, item["delivered_at"] + item.get("sent_s", 0)) + 10)
    return by


def broke(item: dict, sent: int) -> None:
    with _cv:
        item.update(broke_at=time.time(), sent_s=sent / 2 / SAMPLE_RATE)
        _cv.notify_all()


def _busy(device: str, now: float) -> bool:
    """The phone is playing an earlier line, so it can't fetch the next one yet. Caller holds _cv."""
    return any(v["device"] == device and v.get("delivered_at") and not v.get("outcome") and now < _confirm_by(v) for v in _items.values())


def playing(device: str) -> bool:
    """A line is being played on this phone, or was fetched and not reported yet."""
    with _cv:
        return _busy(device, time.time())


def _too_old(item: dict, now: float) -> bool:
    if now - item.get("queued_at", 0) > item_ttl(item):
        return True
    if not managed(item.get("device")):
        return False
    if _busy(item["device"], now):
        item["since"] = now  # the time while it plays something else does not count
        return False
    return now - item.get("since", item.get("queued_at", 0)) > float(os.environ.get("OMI_PHONE_FETCH_S", "15"))


def item_ttl(item: dict) -> float:
    if item.get("source") == "voice-ack":
        return min(ttl(), float(os.environ.get("OMI_SPEAK_ACK_TTL_S", "8")))
    if item.get("source") in SHORT_TTL_SOURCES:
        return min(ttl(), float(os.environ.get("OMI_SPEAK_REPLY_TTL_S", "30")))
    return ttl()


def original(item: dict) -> str:
    """What Bob wrote, for Telegram: the spoken text may have lost a wake phrase."""
    return item.get("full") or item.get("text", "")


def _on_expired(item: dict, now: float) -> None:
    """Drop cleanly: log speech_expired, close the turn's reply, Telegram only for non-trivial lines."""
    age = round(now - item.get("queued_at", now), 1)
    rec = {"id": item.get("id"), "device": item.get("device"), "source": item.get("source"),
           "text": item.get("text", "")[:120], "age_s": age, "reason": "speech_expired"}
    expired_log.append(rec)
    del expired_log[:-50]
    print(f"[omi-speak] speech_expired {item.get('id')} source={item.get('source')} age={age}s "
          f"(phone did not poll)", flush=True)
    text = original(item)
    # agent ('api') replies already went to Telegram via the hook; acks/confirmations are trivial
    fallback = item.get("source") in ("voice-answer", "followup") and len(text) >= int(
        os.environ.get("OMI_SPEAK_EXPIRED_TG_MIN_CHARS", "60"))

    ours = managed(item.get("device"))

    def bg():
        try:
            from . import turns
            turns.on_expired(item, age)
        except Exception:
            pass
        if ours:
            _instead(item, "not spoken, the phone didn't answer")
        elif fallback:
            try:
                from . import voiceguard
                voiceguard.telegram_send(f"🔇 (not spoken, phone offline) {text}")
            except Exception:
                pass
    threading.Thread(target=bg, daemon=True).start()


# Lines whose text is nowhere else. Media, light and approval lines have their own Telegram record, questions of outreach their own fallback.
TEXT_SOURCES = ("api", "voice-answer", "followup", "voice-fast")


def _instead(item: dict, why: str) -> None:
    """Not heard, as far as we know: its text goes to Telegram, once. From here on it can't be played any more."""
    with _cv:
        if item.get("outcome"):
            return
        item["outcome"] = "sending"
    ok = None
    if item.get("whole_sent"):  # too long to say in full, so Telegram had all of it already
        ok = True
    elif item.get("source") in TEXT_SOURCES:
        from . import voiceguard
        try:
            ok = voiceguard.telegram_send(f"🔇 ({why}) {original(item)}")
        except Exception:  # noqa: BLE001
            ok = False
    with _cv:
        item["outcome"] = "dropped" if ok is None else "telegram" if ok else "lost"
        _cv.notify_all()
    print(f"[omi-speak] {item['id']} ({why}): {item['outcome']}", flush=True)


def on_played(item_id: str, data: dict) -> None:
    """The phone's report. It also comes when playing failed, then without audio; and with part of it when the stream broke off."""
    item = _items.get(item_id)
    if item:
        try:
            voices.ends(item["device"], item_id, time.time() - float(data.get("played_ms") or 0) / 1000)
        except (TypeError, ValueError):
            voices.ends(item["device"], item_id)
    if not item or not managed(item.get("device")):
        return
    try:
        got = float(data.get("bytes") or 0)
    except (TypeError, ValueError):
        got = 0
    whole = item.get("pcm_bytes")  # None: we never got to the end of it ourselves
    if got <= 0 or whole is None or got < 0.8 * whole:
        threading.Thread(target=_instead, args=(item, "not fully spoken, playing it failed"), daemon=True).start()
        return
    with _cv:
        if not item.get("outcome"):
            item["outcome"] = "said"
        _cv.notify_all()


def audio_refused(item: dict | None) -> bool:
    """No audio for a line that is gone, whose text went to Telegram, or that was fetched so long ago that it would still be playing when
    its text goes there."""
    if not item or item.get("outcome") not in (None, "said"):
        return True
    late = time.time() - item.get("delivered_at", time.time()) > float(os.environ.get("OMI_PHONE_AUDIO_S", "10"))
    return late and managed(item.get("device"))


def result(item_id: str, wait: float = 0) -> dict | None:
    end = time.time() + max(0.0, min(wait, 30.0))
    with _cv:
        while True:
            item = _items.get(item_id)
            if not item:
                return None
            state = item.get("outcome") or ("playing" if item.get("delivered_at") else "waiting")
            left = end - time.time()
            if state not in ("waiting", "playing", "sending") or left <= 0:
                return {"id": item_id, "state": "waiting" if state == "sending" else state}
            _cv.wait(left)


def _follow(item: dict) -> None:
    """One line for a phone that can be woken, from the queue to "said" or Telegram."""
    from . import phonewake
    device, woken = item["device"], False
    while True:
        with _cv:
            now = time.time()
            _expire(now)
            if item.get("delivered_at") or item.get("expired_at"):
                break
            quiet = not _polls.get(device) and not _busy(device, now) and now - _poll_end.get(device, 0) > 1.5  # else it asks by itself
            if woken or not quiet or item.get("source") == "voice-ack":
                _cv.wait(0.25)
                continue
        woken = True
        phonewake.wake(device)
    if item.get("expired_at"):
        return  # _on_expired sees to it
    with _cv:
        while not item.get("outcome") and time.time() < _confirm_by(item):
            _cv.wait(max(0.01, min(1.0, _confirm_by(item) - time.time())))
    _instead(item, "maybe not heard, the phone didn't confirm it")


def _expire(now: float) -> None:
    for d, q in _queues.items():
        for iid in list(q):
            it = _items.get(iid)
            if it is None:
                q.remove(iid)
            elif _too_old(it, now):
                q.remove(iid)
                it["expired_at"] = now
                drop_prerender(iid)
                _on_expired(it, now)
    for k in [k for k, v in _items.items() if now - v["queued_at"] > ttl() + 600]:
        _items.pop(k, None)


# Sent back with every queued line: it is the last thing the model reads before its final reply, and old sessions full of recaps
# copy those otherwise. Worded for voice requests only, because main Bob speaks too and must still answer in his own chat.
NEXT = ("If you are answering a [ROOM SPEAKER REQUEST] or [VOICE REQUEST]: it was heard, no copy is wanted. Unless you still have to do something, "
        "output exactly NO_REPLY now and nothing else, even if earlier replies here were recaps. Only if something needs an OK, failed, was not "
        "found, or could not be said aloud: write that instead.")


MORE = " That's as much as I can say in one go. I'm sending the whole text to Telegram."
MORE_TEST = " That's as much as I can say in one go."


def shorten(text: str, limit: int, more: str = "") -> str:
    """At most `limit` characters, ending with a whole sentence where there is one, never inside a word."""
    from . import longspeech
    if len(text) <= limit:
        return text
    room = limit - len(more)
    p = longspeech.parts(text, room)[0]
    return (p if p[-1] in ".!?\u2026\"'\u201d\u2019)" else p.rstrip(",;:\u2014\u2013- ") + ".") + more


def _send_whole(item: dict, text: str) -> None:
    from . import voiceguard
    ok = voiceguard.telegram_send(f"\U0001f399\ufe0f {text}")
    print(f"[omi-speak] {item['id']}: too long to say in full, whole text to Telegram: ok={ok}", flush=True)


def enqueue(device: str, text: str, voice: str | None = None, source: str = "api") -> dict:
    text = " ".join((text or "").split())
    if not text:
        raise ValueError("empty text")
    from . import mode, room
    from . import goon, spoken
    tag = None
    if room.is_personal(device):
        device, tag = room.split(device)  # which question of the phone this answers
    if not mode.speech_allowed():
        goon.answered(tag)
        return _silenced(room.split(device)[0], text, source)
    full, long = text, len(text) > max_chars()
    if long:
        text = shorten(text, max_chars(), MORE_TEST if room.is_test(device) else MORE)
    text = spoken.reword(text)  # every answer, question and late result passes here; Telegram copies keep the original
    if room.is_room(device):
        return _to_room(device, text, source, full, long)
    item = {"id": uuid.uuid4().hex[:16], "device": device, "text": text, "full": full,
            "voice": voice or os.environ.get("OMI_TTS_VOICE", "bob"),
            "queued_at": time.time(), "source": source}
    if source in ("api", "voice-answer") and not goon.line(device, tag, item):
        return {**item, "held": True}
    if long:
        item["whole_sent"] = True
        threading.Thread(target=_send_whole, args=(item, full), daemon=True, name="speak-whole").start()
    from . import aloud, turns
    if room.hushed(device):  # a room speaker completes what this one only half heard
        item["outcome"] = "not said: completed by the room speaker"
        turns.end(device, "completed-elsewhere")
        return item
    big = None if source in aloud.NOT_ANSWERS else aloud.for_worn(device, text)
    if source == "voice-ack" and not big:
        quiet = room.quiet_ear(room.near(device))  # that one says a short line itself; the phone only if it doesn't
        dev = quiet or room.beside(device)
        if dev and (quiet or room.still_hears(dev)):  # not into a microphone that is still open
            item["outcome"] = "waits: the room speaker" + (" says one itself" if quiet else " still listens")
            threading.Thread(target=_when_it_stopped, args=(item, dev, room.ear(dev), (turns.open_turn(device) or {}).get("turn_id"), bool(quiet)), daemon=True, name="ack-waits").start()
            return item
    asked = not big and source not in aloud.NOT_ANSWERS and turns.open_turn(device) is not None
    if asked and room.beside(device):  # one of two speakers: which one shows when this one's turn ends
        with _cv:
            _expire(item["queued_at"])
            _items[item["id"]] = item
        if room.answers_for(item):
            turns.on_speak(device, item)
            return item
    with _cv:
        _expire(item["queued_at"])
        item["aloud"] = bool(big)
        _items[item["id"]] = item
        if not big:
            _queue(item)
    turns.on_speak(device, item)
    if big:
        if aloud.slow(text):  # the music plays on until the clip is there
            from . import duck
            duck.on_turn_end(device)
        aloud.start(big, text, lambda res, began, ended: _was_aloud(item, res, began, ended), told=bool(item.get("whole_sent")),
                    may=lambda: _begins(item))
        return item
    _render(item)
    return item


def _when_it_stopped(item: dict, dev: str, ear: dict | None, turn: str | None, quiet: bool = False) -> None:
    """The phone's "On it." beside a room speaker that still listens: said once that one has heard him out, so it is never part of his sentence and doesn't keep the
    microphone open. Not said if there is an answer by then, he has said "Hey Bob" there again, or his request is no longer the phone's.
    quiet = the room speaker says a short line itself (OMI_PHONE_QUIET): then the phone doesn't, unless none has come 3 s after it was due."""
    from . import aloud, env, mode, room, turns, where
    device, since = item["device"], item["queued_at"]
    end = time.monotonic() + env.num("OMI_ACK_WAIT_S", "3")  # Home Assistant's word can be lost: silence would be worse
    while room.ear(dev) is ear and room.still_hears(dev) and time.monotonic() < end:
        time.sleep(0.05)
    due = time.monotonic() + aloud.own_line(where.room_of(dev)) + env.num("OMI_ACK_WAIT_S", "3")
    while quiet and room.ear(dev) is ear and time.monotonic() < due and not spoken_since(device, since):
        if room.said_own(dev, ear["t"]):
            item["outcome"] = "not said: the room speaker did"
            return
        if not aloud.own_line(where.room_of(dev)):
            break  # the music has stopped: that one can't say it any more
        time.sleep(0.05)
    now = turns.open_turn(device)
    if (room.ear(dev) is not ear or not now or now.get("turn_id") != turn or spoken_since(device, since) or room.taken_over(device) or not mode.speech_allowed()):
        item["outcome"] = "not said: no longer needed"
        return
    item.pop("outcome", None)
    item["queued_at"] = time.time()
    with _cv:
        _expire(item["queued_at"])
        _items[item["id"]] = item
        _queue(item)
    turns.on_speak(device, item)
    _render(item)


def _queue(item: dict) -> None:  # under _cv
    _queues.setdefault(item["device"], deque()).append(item["id"])
    _cv.notify_all()


def _begins(item: dict) -> bool:
    """The clip goes out now, and nothing can call it back: from here on it counts as said."""
    with _cv:
        item["begun"] = not item.get("taken")
        return item["begun"]


def take_back(item_id: str) -> bool:
    """A line the phone hasn't fetched yet, or one the big speakers haven't begun (it may be cancelled already, because he spoke again): it isn't said."""
    with _cv:
        it = _items.get(item_id)
        if it and it.get("aloud"):
            it["taken"] = not it.get("begun")
            return it["taken"]
        q = _queues.get((it or {}).get("device") or "")
        if not q or item_id not in q:
            return False
        q.remove(item_id)
        _items.pop(item_id)
    drop_prerender(item_id)
    return True


def _render(item: dict) -> None:
    from . import late
    item["text"] = late.now(item["text"])  # "hasn't answered yet" may be over by now
    prerender(item)
    if managed(item["device"]):
        threading.Thread(target=_follow, args=(item,), daemon=True, name="speak-follow").start()


def said_in_room(item: dict) -> None:
    """A room speaker took the phone's answer: the phone's turn is over."""
    from . import turns
    item["outcome"], item["elsewhere"] = "said by the room speaker", True
    turns.on_speak(item["device"], item)  # if it was taken before enqueue() came to it
    turns.on_played(item["id"], time.time(), None)


def back_to_phone(item: dict) -> None:
    """The room speaker never came to it: the phone says it after all."""
    with _cv:
        item["queued_at"] = time.time()
        _items[item["id"]] = item
        _queue(item)
    _render(item)


def _was_aloud(item: dict, res: str, began: float, ended: float) -> None:
    """The room's big speakers had it. Only when it certainly wasn't sent does the phone say it."""
    from . import aloud, mode, turns
    if item.get("taken"):  # he went on: goon.py has it
        return turns.on_played(item["id"], None, None)
    if res == "not sent" and not mode.speech_allowed():
        _instead(item, "silent mode since")
        turns.on_played(item["id"], None, None)
    elif res == "not sent":
        with _cv:
            item["queued_at"], item["aloud"] = time.time(), False
            _queue(item)
        _render(item)
    elif res == "said":
        with _cv:
            item["outcome"] = "said"
        turns.on_played(item["id"], began, ended)
    elif res == "told":
        item["outcome"] = aloud.LOST
    elif res == "overtaken":
        if aloud.quick(str(item.get("source") or "").removeprefix("voice-").replace("-", "_"), item["text"]):
            item["outcome"] = aloud.OVERTAKEN
        else:
            _instead(item, aloud.OVERTAKEN)
        turns.on_played(item["id"], None, None)
    else:
        _instead(item, "sent to the room's speakers, maybe not heard")
        turns.on_played(item["id"], None, None)


def _to_room(device: str, text: str, source: str, full: str, long: bool = False) -> dict:
    """Room speaker: the line goes back to the waiting text turn (HA speaks it), never into a phone queue."""
    from . import room, turns
    item = {"id": uuid.uuid4().hex[:16], "device": device, "text": text, "full": full, "voice": "", "queued_at": time.time(),
            "source": source, "whole_sent": long and not room.is_test(device)}
    item["room"] = "taken" if room.offer(item) else "late"  # offer() strips the turn tag from item["device"]
    if item["room"] == "taken":
        with _cv:
            _items[item["id"]] = item  # spoken_since()/last_spoken()
        turns.on_speak(item["device"], item)
    if item["whole_sent"] and item.get("late_to") != "telegram" and (item["room"] == "taken" or item.get("late_to")):
        threading.Thread(target=_send_whole, args=(item, full), daemon=True, name="speak-whole").start()
    return item


# ---- Tier B: render TTS in memory as soon as a line is queued -----------------------------------
# The phone only asks /v1/speak/audio after its long-poll returns; starting Higgs at enqueue time
# overlaps that round trip with rendering. Bounded: OMI_TTS_PRERENDER_MAX live buffers and
# OMI_TTS_PRERENDER_MAX_BYTES each; a buffer is dropped once served, on expiry, or when evicted.
_pre: dict[str, "_Prerender"] = {}
_pre_lock = threading.Lock()


class _Prerender:
    def __init__(self, item: dict):
        self.item, self.buf, self.done, self.err, self.cancelled = item, bytearray(), False, None, False
        self.cv = threading.Condition()
        self.cap = int(os.environ.get("OMI_TTS_PRERENDER_MAX_BYTES", str(8 * 1024 * 1024)))

    def run(self) -> None:
        try:
            with open_tts(self.item) as r:
                while not self.cancelled:
                    b = r.read(16384)
                    if not b:
                        break
                    with self.cv:
                        if len(self.buf) + len(b) > self.cap:
                            raise ValueError("prerender buffer cap")
                        self.buf += b
                        self.cv.notify_all()
        except Exception as e:  # reader falls back to a live render if nothing was buffered
            self.err = e
        finally:
            with self.cv:
                self.done = True
                self.cv.notify_all()

    def cancel(self) -> None:
        with self.cv:
            self.cancelled = True
            self.done = True
            self.cv.notify_all()


class _PrerenderReader:
    def __init__(self, pr: _Prerender, timeout: float):
        self._p, self._pos, self._t = pr, 0, timeout

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def close(self):
        if not self._p.done:  # the listener is gone: don't render the rest for nobody
            self._p.cancel()

    @property
    def broken(self) -> bool:
        """The rendering stopped half-way, so the end of this audio is not the end of the line."""
        return self._p.err is not None or self._p.cancelled

    def read(self, n: int = 8192) -> bytes:
        p = self._p
        with p.cv:
            end = time.time() + self._t
            while self._pos >= len(p.buf) and not p.done:
                left = end - time.time()
                if left <= 0:
                    raise TimeoutError("prerender stalled")
                p.cv.wait(left)
            b = bytes(p.buf[self._pos:self._pos + n])
        self._pos += len(b)
        return b


def prerender_enabled() -> bool:
    return bool(tts_url()) and os.environ.get("OMI_TTS_PRERENDER", "1") not in ("0", "false", "no")


def prerender(item: dict) -> None:
    if not prerender_enabled():
        return
    pr = _Prerender(item)
    with _pre_lock:
        _pre[item["id"]] = pr
        while len(_pre) > int(os.environ.get("OMI_TTS_PRERENDER_MAX", "4")):
            _pre.pop(next(iter(_pre))).cancel()
    threading.Thread(target=pr.run, daemon=True, name="tts-prerender").start()


def drop_prerender(item_id: str) -> None:
    with _pre_lock:
        pr = _pre.pop(item_id, None)
    if pr:
        pr.cancel()


def take_prerender(item: dict, timeout: float = 30):
    """Reader over the in-memory render for this item, or None (not prerendered / failed early)."""
    with _pre_lock:
        pr = _pre.pop(item.get("id", ""), None)
    if pr is None or pr.cancelled:
        return None
    with pr.cv:
        while not pr.buf and not pr.done:
            pr.cv.wait(timeout)
            break
        if not pr.buf:
            if pr.done:
                return None  # failed before any audio: caller renders live
    return _PrerenderReader(pr, timeout)


# Silent mode: what happens to a line that would have been spoken, by source.
#   None  -> dropped (fast-ack digging, media/approval lines: their Telegram record is sent elsewhere)
#   True  -> routed to the output surfaces, Telegram already holds it (voice agent reply via omi__speak)
#   False -> routed to the output surfaces including Telegram
SILENT_ROUTE = {"api": True, "voice-answer": False, "followup": False, "voice-fast": False}


def _silenced(device: str, text: str, source: str) -> dict:
    from . import mode, surfaces, turns
    from . import room
    route = None if room.is_test(device) else SILENT_ROUTE.get(source)
    sent = surfaces.deliver(text, record_sent=route) if route is not None else []
    item = {"id": None, "device": device, "text": text, "source": source, "queued_at": time.time(),
            "suppressed": True, "mode": mode.current(), "routed": sent}
    _silenced_log.append(item)
    del _silenced_log[:-50]
    try:
        turns.annotate(device, {"silenced": source})
    except Exception:
        pass
    return item


_silenced_log: list[dict] = []


def spoken_since(device: str, t: float, skip=("voice-ack",)) -> bool:
    """True if anything (other than our own digging line) was queued for device at/after t."""
    with _cv:
        return any(v["device"] == device and v["queued_at"] >= t and v.get("source") not in skip
                   for v in _items.values())


def last_spoken(device: str, skip=("voice-ack",)) -> float:
    """queued_at of the newest Bob line for device (0 if none), digging lines excluded."""
    with _cv:
        return max((v["queued_at"] for v in _items.values()
                    if v["device"] == device and v.get("source") not in skip), default=0.0)


def enqueue_test(device: str) -> dict:
    return enqueue(device, random.choice(TEST_LINES), source="test")


def next_item(device: str, wait: float) -> dict | None:
    deadline = time.time() + max(0.0, min(wait, 55.0))
    with _cv:
        _polls[device] = _polls.get(device, 0) + 1
        try:
            while True:
                _expire(time.time())
                q = _queues.get(device)
                if q:
                    item = _items.get(q.popleft())
                    if item:
                        item["delivered_at"] = time.time()
                        voices.starts(device, item["id"], most=3 + len(item["text"]) / 11)  # its report says when it was really over
                        _cv.notify_all()
                        return item
                    continue
                left = deadline - time.time()
                if left <= 0:
                    return None
                _cv.wait(left)
        finally:
            _polls[device] -= 1
            _poll_end[device] = time.time()


def get(item_id: str) -> dict | None:
    with _cv:
        return _items.get(item_id)


def sampling() -> dict:
    """Higgs sampling knobs so it reads the text verbatim instead of ad-libbing.

    vLLM-Omni's /v1/audio/speech takes a top-level `seed` and passes `extra_params` through to the
    sampler. Env: OMI_TTS_TEMPERATURE, OMI_TTS_TOP_P, OMI_TTS_TOP_K (default unset = Higgs' own
    sampling) and OMI_TTS_SEED (default 1234; "" = server default).
    Measured 2026-11-30 (90 renders, Whisper WER): server sampling + fixed seed read every line
    verbatim (WER 0); temperature 0.3/top_p 0.8/top_k 30 with varying seeds ad-libbed once ("Probably."
    -> "Thank you.") and pushed peaks to full scale, so lower temperature is NOT the default.
    """
    extra, out = {}, {}
    for env, key, default, cast in (("OMI_TTS_TEMPERATURE", "temperature", "", float),
                                    ("OMI_TTS_TOP_P", "top_p", "", float),
                                    ("OMI_TTS_TOP_K", "top_k", "", int)):
        v = os.environ.get(env, default).strip()
        if v:
            try:
                extra[key] = cast(v)
            except ValueError:
                pass
    seed = os.environ.get("OMI_TTS_SEED", "1234").strip()
    if seed:
        try:
            out["seed"] = int(seed)
        except ValueError:
            pass
    if extra:
        out["extra_params"] = extra
    return out


COMMON_REPLIES = ("Paused.", "Playing.", "Skipped.", "Done.", "Okay.", "On it.", "Got it.",
                  "Turned off.", "Turned on.", "Sorry, I missed the end of that.", "Resumed.")


def _cache_dir() -> Path | None:
    d = os.environ.get("OMI_TTS_CACHE_DIR", "/tmp/omi-tts-cache")
    if not d or os.environ.get("OMI_TTS_CACHE", "1") in ("0", "false", "no"):
        return None
    p = Path(d)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _cache_key(item: dict) -> str:
    import hashlib
    k = json.dumps([os.environ.get("OMI_TTS_MODEL", ""), item.get("voice"), item["text"].strip(), sampling()],
                   sort_keys=True, default=str)
    return hashlib.sha256(k.encode()).hexdigest()[:32]


def _cacheable(text: str) -> bool:
    return len((text or "").strip()) <= int(os.environ.get("OMI_TTS_CACHE_MAX_CHARS", "40"))


class _CachedPcm:
    def __init__(self, data: bytes):
        import io
        self._b = io.BytesIO(data)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def read(self, n: int = 8192) -> bytes:
        return self._b.read(n)

    def close(self):
        pass


class _TeePcm:
    """Pass PCM through and store it in the cache once the stream completes cleanly."""

    def __init__(self, inner, path: Path):
        self._i, self._p, self._buf, self._ok = inner, path, bytearray(), False

    def __enter__(self):
        self._i.__enter__()
        return self

    def __exit__(self, *a):
        self._i.__exit__(*a)
        if self._ok and self._buf and a[0] is None:
            tmp = self._p.with_suffix(".part")
            try:
                tmp.write_bytes(bytes(self._buf))
                tmp.rename(self._p)
            except OSError:
                pass

    def read(self, n: int = 8192) -> bytes:
        b = self._i.read(n)
        if b:
            self._buf += b
        else:
            self._ok = True
        return b


def open_tts(item: dict, timeout: float = 30):
    """Open a streaming PCM response from Higgs (OpenAI /v1/audio/speech, vLLM-Omni). Short replies
    ("Paused.", "Done.") come from an on-disk PCM cache (OMI_TTS_CACHE_DIR) when already rendered."""
    cd = _cache_dir() if _cacheable(item.get("text", "")) else None
    if cd is not None:
        f = cd / (_cache_key(item) + ".pcm")
        if f.exists() and f.stat().st_size > 0:
            from . import turns
            turns.on_tts(str(item.get("id", "")))
            return _CachedPcm(f.read_bytes())
        return _TeePcm(_open_tts_live(item, timeout), f)
    from . import longspeech
    texts = longspeech.parts(item.get("text", ""), int(os.environ.get("OMI_TTS_PART_CHARS", str(longspeech.LIMIT))))
    if len(texts) > 1:
        return _InParts(item, texts, timeout)
    return _open_tts_live(item, timeout)


class _InParts:
    """One line rendered in several requests, one at a time, read as one stream. The first part starts as fast as a short line does, and a part
    renders in about 60 % of the time it plays, so the next one is there before it is needed."""

    def __init__(self, item: dict, texts: list[str], timeout: float):
        from . import longspeech
        self._item, self._texts, self._t, self._i = item, texts, timeout, 0
        self._edges, self._out, self._over = longspeech.Edges(), b"", False
        self._cur = self._open()

    def _open(self):
        return _open_tts_live({**self._item, "text": self._texts[self._i]}, self._t)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def close(self):
        if self._cur is not None:
            self._cur.__exit__(None, None, None)
            self._cur = None

    def _next(self) -> bytes:
        """The next piece of the current part, b"" at its end. A part that fails before its first sound is asked for once more."""
        try:
            if self._cur is None:
                self._cur = self._open()
            b = self._cur.read(8192)
            if b or self._edges.total:
                return b
            why = "no audio"
        except (OSError, ValueError) as e:
            if self._edges.total:
                raise
            why = type(e).__name__
        print(f"[omi-speak] {self._item.get('id')} part {self._i + 1}/{len(self._texts)}: {why}, once more", flush=True)
        self.close()
        time.sleep(0.3)
        self._cur = self._open()
        b = self._cur.read(8192)
        if not b:
            raise OSError("a part of the line has no audio")
        return b

    def read(self, n: int = 8192) -> bytes:
        from . import longspeech
        while not self._out and not self._over:
            if b := self._next():
                self._out = self._edges.feed(b)
                continue
            if (s := self._edges.total / 2 / SAMPLE_RATE) > 30:
                print(f"[omi-speak] {self._item.get('id')} part {self._i + 1}: {s:.1f} s, its end may be missing", flush=True)
            self.close()
            if self._i + 1 < len(self._texts):
                self._out = self._edges.join(longspeech.pause_ms(self._texts[self._i]))
                self._i += 1
            else:
                self._out, self._over = self._edges.end(), True
        b, self._out = self._out[:n], self._out[n:]
        return b


def prewarm(voice: str | None = None) -> int:
    """Render COMMON_REPLIES into the cache (no playback). Returns how many were rendered."""
    n = 0
    for t in COMMON_REPLIES:
        it = {"text": t, "voice": voice or os.environ.get("OMI_TTS_VOICE", "bob"), "id": ""}
        try:
            with open_tts(it) as r:
                while r.read(65536):
                    pass
            n += 1
        except Exception:
            pass
    return n


def _open_tts_live(item: dict, timeout: float = 30):
    body = json.dumps({"model": os.environ.get("OMI_TTS_MODEL", "bosonai/higgs-tts-3-4b"),
                       "input": item["text"], "voice": item["voice"],
                       "response_format": "pcm", "stream": True, **sampling()}).encode()
    req = urllib.request.Request(tts_url(), data=body, method="POST",
                                 headers={"content-type": "application/json"})
    resp = urllib.request.urlopen(req, timeout=timeout)
    from . import turns
    turns.on_tts(str(item.get("id", "")))
    return PcmStream(resp)


class PcmStream:
    """Wrap the Higgs response and yield raw PCM bytes.

    With stream=true vLLM-Omni answers text/event-stream: `speech.audio.delta`
    events whose JSON `audio` field is base64 PCM. Passing that text straight to
    the phone plays as noise. Non-SSE responses pass through unchanged.
    """

    def __init__(self, resp):
        self._r = resp
        self._sse = "event-stream" in (resp.headers.get("content-type") or "")
        self._buf = b""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self._r.close()

    def read(self, n: int = 8192) -> bytes:
        if not self._sse:
            return self._r.read1(n) if hasattr(self._r, "read1") else self._r.read(n)
        while True:
            line = self._r.readline()
            if not line:
                return b""
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            try:
                ev = json.loads(line[5:].strip())
            except ValueError:
                continue
            if ev.get("type") == "speech.audio.delta" and ev.get("audio"):
                pcm = self._buf + base64.b64decode(ev["audio"])
                cut = len(pcm) - len(pcm) % 2  # keep s16 samples aligned
                self._buf = pcm[cut:]
                if cut:
                    return pcm[:cut]
            elif ev.get("type") == "speech.audio.done":
                return b""


def public(item: dict) -> dict:
    return {k: item[k] for k in ("id", "device", "text", "voice", "queued_at", "source")} | {
        "audio": f"/v1/speak/audio?id={item['id']}", "format": "pcm_s16le", "sample_rate": SAMPLE_RATE}
