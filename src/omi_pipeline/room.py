"""Room speaker turns (Home Assistant Voice PE): text in, one spoken reply out.

HA does the microphone, speech-to-text and speaker; its `bob_voice` conversation agent posts the words to
POST /v1/voice/text-turn. The turn runs through the same `responder.handle()` as a pendant turn. What
differs is the listener: whoever is in the room, not verified as Damon.

- Bob's lines for a room device never enter the phone's speak queue. `speak.enqueue()` hands them to
  `offer()`, which gives them to the waiting turn. A line that comes too late is never played: the agent's
  full reply is already on its way to Telegram, and locally made answers are sent there.
- The agent answers to a per-turn address (`voice-pe-t1a2b3c4d`), so a slow answer can't land in the next turn.
- `ha_gate()`: from the room only lights, climate, media, scenes and similar run; the rest needs an OK.
- `<device>-test` is a silent dry channel: no Telegram, no ledger entry, no mode change, its own session.

Env: OMI_ROOM_ENABLED (1), OMI_ROOM_DEVICES (voice-pe), OMI_ROOM_WAIT_S (20), OMI_ROOM_SESSION_KEY
(hook:voice:room), OMI_ROOM_NAME (living room), OMI_ONE_BRAIN (off), OMI_ROOM_SATELLITE (unset),
OMI_ROOM_SPEAKERS (more speakers, see speakers()),
OMI_PRIVATE_DEVICES (omi-phone,voice-pe), OMI_PERSONAL_DEVICES (omi-phone), OMI_ROOM_AGENT (voice-room).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid

TEST = "-test"
UNKNOWN = "satellite-"
_TAG = re.compile(r"^(.+)-t([0-9a-f]{8})$")
_cv = threading.Condition()
_turns: dict[str, dict] = {}    # device -> newest turn
_asked: dict[str, dict] = {}    # device -> last reply that asked something (follow-up context)
_last: dict[str, dict] = {}     # device -> last question and answer ("how many people live there?")
_NO = re.compile(r"^\W*no(?:pe|,? thanks?(?: you)?|,? thank you)?\W*$", re.I)
LATE = "That's taking a while. The answer will be in Telegram."
LATE_ONE = "Still working on it. I'll tell you when it's done."  # said here or sent to Telegram, see late()
HA_DOMAINS = {"light", "switch", "climate", "fan", "humidifier", "media_player", "scene", "cover", "vacuum", "timer"}


def _f(name: str, default: str) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


def enabled() -> bool:
    return os.environ.get("OMI_ROOM_ENABLED", "1").strip().lower() in ("1", "true", "yes", "on")


def _first() -> list[str]:
    return [x.strip() for x in os.environ.get("OMI_ROOM_DEVICES", "voice-pe").split(",") if x.strip()]


def speakers() -> dict[str, dict]:
    """Room speakers: device -> {satellite, name, music}. OMI_ROOM_SPEAKERS is JSON:
    {"loft-speaker": {"satellite": "assist_satellite.x", "name": "Loft", "music": "loft", "player": "media_player.y", "screen": "ecaz"}}.
    screen = the screen in that room, meant when no screen is named.
    music = a musicmove target that is meant when no room is named; player = the room's own player, turned down while it listens. The ones in OMI_ROOM_DEVICES share OMI_ROOM_NAME and OMI_ROOM_SATELLITE."""
    out = {d: {"name": os.environ.get("OMI_ROOM_NAME", "living room"), "satellite": os.environ.get("OMI_ROOM_SATELLITE", "")} for d in _first()}
    try:
        more = json.loads(os.environ.get("OMI_ROOM_SPEAKERS") or "{}")
        out.update({str(d): {**out.get(d, {}), **c} for d, c in more.items() if isinstance(c, dict)})
    except (ValueError, AttributeError):
        print("[room] OMI_ROOM_SPEAKERS is not a JSON object: ignored", flush=True)
    return out


def _conf(device: str | None) -> dict:
    return speakers().get(split(device)[0].removesuffix(TEST), {})


def name(device: str | None = None) -> str:
    base = split(device)[0].removesuffix(TEST)
    return _conf(device).get("name") or (base.removeprefix(UNKNOWN).replace("-", " ") if base.startswith(UNKNOWN) else os.environ.get("OMI_ROOM_NAME", "living room"))


def music(device: str | None) -> str | None:
    return _conf(device).get("music")


def screen(device: str | None) -> str | None:
    return _conf(device).get("screen")


def player(device: str | None) -> str | None:
    return _conf(device).get("player")


def ends_dip(device: str | None) -> bool:
    """This speaker's own state says when Bob has finished talking. The turn is over earlier: when Home Assistant has the text."""
    return bool(_conf(device).get("satellite") and player(device)) and not is_test(device)


_woke: dict[str, float] = {}  # speaker -> when it began to listen


def woke(device: str, now: float) -> float | None:
    """When he said the wake word there: Home Assistant shows the speaker listening from that moment. Used once."""
    t = _woke.pop(device, None)
    return t if t and 0 <= now - t <= 30 else None


_sat: dict[str, tuple[str, float]] = {}  # speaker -> its state, since


def hearing() -> list[str]:
    """Speakers that listen, or whose words are being worked out. 30 s at most: an event may be missed."""
    return [d for d, (s, t) in list(_sat.items()) if s in ("listening", "processing") and time.time() - t < 30]


def on_satellite(data: dict) -> None:
    """A state_changed event from HA: turn the room's own player down while its speaker listens and answers."""
    eid, new = str(data.get("entity_id") or ""), (data.get("new_state") or {}).get("state")
    if not eid.startswith("assist_satellite."):
        return
    dev = next((d for d, c in speakers().items() if c.get("satellite") == eid), None)
    if dev:
        _sat[dev] = (str(new), time.time())
    if dev and new == "listening" and (data.get("old_state") or {}).get("state") != "listening":
        _woke[dev] = time.time()
        from . import where
        where.note(dev, "wake", t=_woke[dev])
    if dev and new != "listening":
        _speaking.pop(dev, None)
    if not dev or not player(dev):
        return
    from . import duck, ledger
    now = time.time()
    if new == "listening" and not duck.ducked(dev) and ledger.claim(f"dip:{eid}:{(data['new_state'].get('context') or {}).get('id') or int(now)}", now):
        duck.on_wake(dev, int(now * 1000), player(dev))  # claimed: in a rollout both pods see this event
    elif new in ("listening", "processing", "responding"):
        if duck.ducked(dev):
            duck.on_wake(dev, int(now * 1000), player(dev))  # still busy: keep it down
    else:
        duck.on_turn_end(dev)


def listening_elsewhere() -> str | None:
    """A room speaker that is hearing or working on something right now. Its question is known only when he has finished."""
    from . import haact
    if not haact._states_cache["live"]:
        return None
    on = {s.get("entity_id") for s in haact._states_cache["states"] or [] if s.get("state") in ("listening", "processing")}
    return next((d for d, c in speakers().items() if c.get("satellite") in on and not is_test(d)), None)


_speaking: dict[str, float] = {}  # speaker -> when it said that he goes on after a pause


def on_hearing(satellite: str, speaking: bool, now: float | None = None) -> None:
    """bob_voice: he paused in the middle of a sentence and goes on, or it is over."""
    dev = next((d for d, c in speakers().items() if c.get("satellite") and c["satellite"] == satellite), None)
    if dev and speaking:
        _speaking[dev] = now or time.time()
    elif dev:
        _speaking.pop(dev, None)


def speaking(now: float | None = None) -> str | None:
    """A room speaker that he is talking to right now, by its own word. At most 15 s: a message can get lost."""
    now = now or time.time()
    return next((d for d, t in _speaking.items() if 0 <= now - t <= 15), None)


def from_satellite(device: str, satellite: str | None) -> str:
    """Which speaker is this? HA's bob_voice names one fixed device for all of them, plus the satellite it came from. Without
    that name (bob_voice before 1.1) it is the one satellite that HA shows as listening right now. A satellite that isn't
    listed, named or seen listening, becomes a speaker of its own, which counts as shared."""
    by = {c["satellite"]: d for d, c in speakers().items() if c.get("satellite")}
    unknown = lambda e: UNKNOWN + re.sub(r"[^a-z0-9]+", "-", e.split(".")[-1].lower()).strip("-")[:40]  # noqa: E731
    if is_test(device) or not by:
        return device
    if satellite:
        return by.get(satellite) or unknown(satellite)
    from . import haact
    if not haact._states_cache["live"]:
        return device
    on = [s["entity_id"] for s in haact._states_cache["states"] or [] if str(s.get("entity_id")).startswith("assist_satellite.")
          and s.get("state") in ("listening", "processing")]
    if other := next((e for e in on if e not in by), None):
        return unknown(other)
    return by[on[0]] if len(on) == 1 else device


def split(device: str | None) -> tuple[str, str | None]:
    """'voice-pe-t1a2b3c4d' -> ('voice-pe', '1a2b3c4d')."""
    m = _TAG.match(device or "")
    return (m.group(1), m.group(2)) if m else (device or "", None)


def plain(device: str | None) -> str | None:
    """'omi-phone-t1a2b3c4d' -> 'omi-phone': the tag only matters for what is said. A room speaker keeps its own."""
    return split(device)[0] if device and is_personal(device) else device


def is_test(device: str | None) -> bool:
    return split(device)[0].endswith(TEST)


def is_room(device: str | None) -> bool:
    d = split(device)[0].removesuffix(TEST)
    return bool(d) and (d in speakers() or d.startswith(UNKNOWN))


def _named(device: str | None, var: str, default: str) -> bool:
    return split(device)[0].removesuffix("-test") in {x.strip() for x in os.environ.get(var, default).split(",") if x.strip()}


def is_personal(device: str | None) -> bool:
    """On Damon himself (phone, pendant): private also in guest mode."""
    return _named(device, "OMI_PERSONAL_DEVICES", "omi-phone")


def is_private(device: str | None) -> bool:
    """Only Damon hears it: his own devices, and the house speakers on the list unless guest mode is on. Unlisted ones are shared."""
    from . import guests
    return is_personal(device) or (_named(device, "OMI_PRIVATE_DEVICES", "omi-phone,voice-pe") and not guests.on())


def agent(device: str | None) -> str:
    """The agent for this speaker. The shared one has no memory tools and loads none of Damon's files."""
    return os.environ.get("OMI_OPENCLAW_AGENT", "voice") if is_private(device) else os.environ.get("OMI_ROOM_AGENT", "voice-room")


def session_key(device: str) -> str:
    if not is_test(device) and split(device)[0] not in _first():
        return "hook:voice:room-" + re.sub(r"[^a-z0-9-]", "-", split(device)[0].lower())[:40]
    return "hook:voice:roomtest" if is_test(device) else os.environ.get("OMI_ROOM_SESSION_KEY", "hook:voice:room")


def reply_device(device: str) -> str:
    """The address the agent must speak to for the turn now running."""
    with _cv:
        t = _turns.get(split(device)[0])
        return f"{t['device']}-t{t['id']}" if t else device


def offer(item: dict) -> bool:
    """A line Bob wants said in the room. True if a waiting turn took it; False = too late, not played."""
    dev, tag = split(item["device"])
    item["device"] = dev
    with _cv:
        t = _turns.get(dev)
        ok = bool(t and t["open"] and tag in (None, t["id"]))
        if ok:
            t["lines"].append(item)
            _cv.notify_all()
    if not ok and one_brain(dev) and not is_test(dev) and item.get("source") == "api":
        item["late_to"] = late(dev, item.get("full") or item["text"], say=item["text"])
    elif not ok and not is_test(dev) and item.get("source") not in ("api", "voice-ack"):
        from . import voiceguard  # made here, not by the agent: Telegram doesn't have it yet
        voiceguard.telegram_send(f"🎙️ ({name(dev)} speaker, too late to say aloud) {item.get('full') or item['text']}")
    return ok


def one_brain(device: str | None) -> bool:
    """Is this speaker on the shared prompt and helpers? OMI_ONE_BRAIN: device names, or * for every speaker."""
    on = {x.strip() for x in os.environ.get("OMI_ONE_BRAIN", "").split(",") if x.strip()}
    return "*" in on or split(device)[0] in on


def _announce(sat: str, text: str) -> bool | None:
    """Asked once: Home Assistant answers when it has been said, which can take half a minute. None = asked, but how it ended is unknown."""
    import urllib.error
    from . import musicmove
    try:
        musicmove._slow_call("assist_satellite", "announce", {"message": text}, {"entity_id": sat})
        return True
    except (urllib.error.URLError, KeyError):  # refused by HA, or never reached it
        return False
    except Exception as e:  # noqa: BLE001 - no answer in time, or the connection broke
        print(f"[omi-room] announcement on {sat}: no answer ({type(e).__name__})", flush=True)
        return None


def late(device: str, text: str, wait: float = 7, say: str | None = None, big: bool = True) -> str:
    """A result that comes after the turn closed: said on the speaker that asked, else Telegram, never both.
    -> speaker | speaking (after `wait` s still at it; Telegram follows by itself if it fails) | unknown | telegram | lost.
    Needs the speaker's assist_satellite entity (none = Telegram only).
    `say` = what is said when that differs from the text for Telegram.
    Not said on a shared speaker: the job may have started before guest mode, with Damon's notes."""
    from . import mode, outreach, spoken, voiceguard
    instead = lambda: "telegram" if voiceguard.telegram_send(f"🎙️ ({name(device)} speaker) {text}") else "lost"  # noqa: E731
    sat = _conf(device).get("satellite")
    with _cv:
        busy = bool((_turns.get(split(device)[0]) or {}).get("open"))  # don't talk over the next question
    if sat and is_private(device) and not busy and mode.speech_allowed() and not outreach.quiet_hours():
        box: list[str] = []

        def tell():
            from . import aloud, duck, where
            dev, t0 = split(device)[0], time.time()
            if big and (loud := aloud.target(where.room_of(dev), spoken.reword(say or text))):
                res: list[str] = []
                aloud.start(loud, spoken.reword(say or text), lambda r, *_: res.append(r)).join()
                if res == ["told"]:
                    box.append("telegram")
                    return
                if res == ["overtaken"]:
                    box.append("telegram" if voiceguard.telegram_send(f"🔇 ({aloud.OVERTAKEN}) {text}") else "lost")
                    return
                if res != ["not sent"]:
                    box.append("speaker" if res == ["said"] else instead())
                    return
                if not is_private(device) or not mode.speech_allowed():  # guests or silent mode since it began to wait
                    box.append(instead())
                    return
            th = duck.on_wake(dev, f"late:{time.time()}", player(dev)) if player(dev) else None  # beside the announcement: it never waits for this
            try:
                ok = _announce(sat, spoken.reword(say or text))
            finally:
                if th:
                    th.join(5)
                if not duck.woke_since(dev, t0):  # else his next question holds it
                    duck.on_turn_end(dev)
            box.append("speaker" if ok else "unknown" if ok is None else instead())
        th = threading.Thread(target=tell, daemon=True, name="room-late")
        th.start()
        th.join(wait)
        return box[0] if box else "speaking"
    return instead()


def misdirected(device: str) -> str | None:
    """The agent answered a room question but named the phone: -> the room address. Only while a room turn
    waits for the agent and no other device has a turn open, so pendant answers are never touched. Never to a speaker that others can hear:
    a later line of the phone's own answer looks just the same, its turn is over once the first line has played."""
    if is_room(device):
        return None
    from . import turns
    with _cv:
        ts = [t for t in _turns.values() if t["open"] and t.get("agent") and not _text(t["lines"])]
        t = ts[0] if len(ts) == 1 else None  # two speakers waiting: don't guess which
    if not t or turns.others_open(t["device"]) or not is_private(t["device"]):
        return None
    return f"{t['device']}-t{t['id']}"


def agent_running(device: str) -> None:
    with _cv:
        t = _turns.get(split(device)[0])
        if t:
            t["agent"] = True


def recent(within: float = 120) -> str | None:
    """Room device whose agent turn started in the last `within` s (agent calls that name no device)."""
    with _cv:
        ts = [t for t in _turns.values() if t.get("agent") and time.time() - t["at"] <= within]
        return max(ts, key=lambda t: t["at"])["device"] if ts else None


def ha_gate(domain: str, service: str, entities: list[str], data: dict | None = None) -> str | None:
    """-> reason when an unverified speaker may not run this HA call without Damon's OK."""
    d = domain
    if d == "homeassistant" and service in ("turn_on", "turn_off", "toggle", "update_entity") and entities:
        bad = [e for e in entities if e.split(".")[0] not in HA_DOMAINS]
        return f"{d}.{service} on {bad[0]} (asked at the room speaker)" if bad else None
    return None if d in HA_DOMAINS else f"{d}.{service} (asked at the room speaker)"


def _close(t: dict) -> None:
    with _cv:
        t["open"] = False
        _cv.notify_all()


def _text(lines: list[dict]) -> str:
    said = [x for x in lines if x.get("source") != "voice-ack"]
    if said and str(said[-1].get("source")).endswith("-correction"):
        said = said[-1:]  # "Paused." that turned out wrong: say only what really happened
    from . import spoken
    return spoken.reword(" ".join(x["text"] for x in said))  # two lines can make a wake phrase together


_mine = threading.local()  # the turn this thread works for


def here_tag(device: str) -> str:
    """The device with its turn, for lines that must not land in a newer turn. Unchanged outside a room turn."""
    t = getattr(_mine, "turn", None)
    return f"{device}-t{t['id']}" if t and t["device"] == device else device


def acknowledged(device: str, kind: str) -> bool:
    """What was said so far is the answer; the work goes on after it. True if this is a room turn: its speaker is free from now on."""
    t = getattr(_mine, "turn", None)
    if not t or t["device"] != device:
        return False
    with _cv:
        t["acked"] = kind
        _cv.notify_all()
    return True


def is_acknowledged(device: str) -> bool:
    t = getattr(_mine, "turn", None)
    return bool(t and t["device"] == device and t.get("acked"))


def after(device: str, text: str) -> str:
    """How acknowledged work ended, if he has to know: aloud once the speaker is quiet, else in Telegram."""
    if is_test(device):
        return "test"
    from . import haact, voiceguard
    sat, end = _conf(device).get("satellite"), time.monotonic() + _f("OMI_AFTER_WAIT_S", "10")
    while sat and time.monotonic() < end:  # an announcement would cut off the acknowledgement, or his next question
        try:
            if (haact.state_of(sat) or {}).get("state") == "idle":
                return late(device, text, wait=60)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.25)
    return "telegram" if voiceguard.telegram_send(f"🎙️ ({name(device)} speaker) {text}") else "lost"


# done or asked aloud in the room anyway: nothing in it that guests may not hear
_HARMLESS = {"media", "music_move", "ha", "ha_done", "fast", "status", "mode", "confirmation"}


def _guests_now(device: str, t: dict, kind: str | None) -> str | None:
    """Guest mode came on while Bob worked on a question that was asked in private: the answer goes to Damon's Telegram. -> what is said instead."""
    if not t["private"] or kind in _HARMLESS or is_private(device):
        return None
    from . import mode, voiceguard
    full = " ".join(i.get("full") or i["text"] for i in t["lines"] if i.get("source") != "voice-ack")
    ok = not full or is_test(device) or voiceguard.telegram_send(f"🎙️ ({name(device)} speaker, guest mode is on) {full}")
    print(f"[omi-room] {device}: guest mode came on before the answer: to Telegram, ok={ok}", flush=True)
    if not mode.speech_allowed():
        return ""
    return "I've put that in Telegram." if ok else "I can't say that aloud now, and Telegram didn't take it."


def run(device: str, text: str, conversation_id: str | None = None, be=None, wait: float | None = None) -> dict:
    """One room turn. -> {text, continue, kind, turn_id, late}. Empty text = say nothing."""
    from . import followup, ledger, mode, responder, turns
    text = " ".join((text or "").split())
    if not text:
        raise ValueError("empty text")
    if len(text) > 500:
        raise ValueError("text > 500 chars")
    now, test = time.time(), is_test(device)
    from . import aloud, where
    began = woke(device, now)
    if not test:
        from . import ownwords
        his = "" if aloud.own_words(where.room_of(device), text, began, now) else ownwords.heard(device, text, began or now - 15, now)
        if his != text and not ownwords.enough(his):
            ownwords.note(device, text, "", began or now - 15, now, "what was left asks for nothing" if his else "Bob was saying it")
            print(f"[omi-room] {device}: heard Bob himself: {text!r}" + (f", and only {his!r} of his" if his else ""), flush=True)
            return {"text": "", "continue": False, "kind": "duplicate", "turn_id": None, "late": False}
        text = his
    _speaking.pop(device, None)
    if not test and responder.half(text):
        # half a sentence here: whoever hears more of it answers, and nobody talks over him
        other = ledger.taken(device, began or now - 3) or responder.still_hearing()
        if other:
            print(f"[omi-room] {device}: {text!r} left to {other}", flush=True)
            responder._log({"ts": now, "device": device, "question": text, "kind": "dropped", "reason": f"half a sentence, {other} hears the rest",
                            **({} if is_private(device) else {"shared": True})})
            return {"text": "", "continue": False, "kind": "left", "turn_id": None, "late": False}
    t = {"id": uuid.uuid4().hex[:8], "device": device, "at": now, "open": True, "lines": [], "rec": None, "done": False, "private": is_private(device)}
    out = {"text": "", "continue": False, "kind": None, "turn_id": t["id"], "late": False}
    who = agent(device)  # changes with guest mode: nothing said to Damon alone may reach the shared agent
    for memory in (_asked, _last):
        if (memory.get(device) or {}).get("agent", who) != who:
            memory.pop(device)
    asked = _asked.pop(device, None)
    if asked and (now > asked["until"] or (conversation_id and asked["conv"] and asked["conv"] != conversation_id)):
        asked = None
    if asked and (followup.END_RE.match(text) or _NO.match(text)):  # "no thanks" / "never mind"
        return {**out, "kind": "ended"}
    wake = {"question": text, "chunk": None, "detected_at": now, "context": "", "endpoint_reason": "eou"}
    if not test:
        ev = ledger.admit("omi-wake-pe", device, text, key=f"{device}:{t['id']}", ts=now, woke=began)
        if not ev["act"]:
            print(f"[omi-room] {device}: no answer to {text!r}: {ev['reason']} of {ev.get('ref')}", flush=True)
            responder._log({"ts": now, "device": device, "question": text, "kind": "dropped", "reason": f"{ev['reason']} of {ev.get('ref')}",
                            **({} if is_private(device) else {"shared": True})})  # perhaps a guest's words
            return {**out, "kind": "duplicate"}
        wake["ledger"] = {"event_id": ev["event_id"], "reason": ev["reason"]}
    prev = _last.get(device)
    if not asked and prev and now - prev["at"] < 180:
        wake["context"] = (f"[Just before, at this speaker they asked: \"{prev['q']}\" and you said: \"{prev['a']}\". "
                           f"Words like 'it', 'there' or 'that one' most likely refer to this.]")
    if asked:
        wake.update(context=asked["text"], expects_reply=True,
                    followup={"parent_turn_id": asked["turn"], "conversation_id": asked["turn"], "depth": 1})
    with _cv:
        old = _turns.get(device)
        if old:
            old["open"] = False
        _turns[device] = t
        _cv.notify_all()

    def work():
        _mine.turn = t
        try:
            t["rec"] = responder.handle(device, wake, be)
        except Exception as e:  # noqa: BLE001
            t["rec"] = {"kind": "error", "error": f"{type(e).__name__}: {e}"[:200]}
        with _cv:
            t["done"] = True
            _cv.notify_all()
    threading.Thread(target=work, daemon=True, name=f"room-{device}").start()

    end = time.monotonic() + (_f("OMI_ROOM_WAIT_S", "20") if wait is None else wait)
    with _cv:
        while t["open"]:
            if t.get("acked"):
                break
            kind = (t["rec"] or {}).get("kind")
            if t["done"] and (kind != "delegated" or _text(t["lines"])):
                break
            if t["done"] and not mode.speech_allowed():
                break  # silent mode: the agent answers in Telegram only
            left = end - time.monotonic()
            if left <= 0:
                out["late"] = not _text(t["lines"])
                break
            _cv.wait(left)
        replaced = not t["open"]
        t["open"] = False
    kind = out["kind"] = (t["rec"] or {}).get("kind") or t.get("acked")
    if replaced:
        return {**out, "kind": "superseded"}
    out["text"] = _text(t["lines"])
    if out["late"]:
        out["text"] = (LATE_ONE if one_brain(device) else LATE) if mode.speech_allowed() else ""
    elif kind == "error" and not out["text"]:
        out["text"] = "Sorry, something went wrong." if mode.speech_allowed() else ""
    elif kind == "mode" and not out["text"] and mode.speech_allowed():
        out["text"] = (t["rec"] or {}).get("mode_refused") or "Okay."
    moved = _guests_now(device, t, kind) if out["text"] and not out["late"] and t["lines"] else None  # as late as possible: right before it is said
    if moved is not None:
        out["text"] = moved
    if not out["late"]:
        turns.end(device, "room-answered")
    if out["text"] and not out["late"] and kind != "confirmation" and moved is None:
        _last[device] = {"q": text, "a": out["text"], "at": time.time(), "agent": who}
    if out["text"].endswith("?") and kind not in ("confirmation", "media") and mode.followup_allowed():
        out["continue"] = True  # and it stays at this speaker, which listens for the reply
        _asked[device] = {"text": out["text"], "turn": t["id"], "conv": conversation_id, "until": time.time() + 90, "agent": who}
    elif out["text"] and not test and not out["late"] and moved is None and (big := aloud.target(where.room_of(device), out["text"], kind)):
        line, out["text"] = out["text"], ""  # Home Assistant gets nothing to say: one answer, from one speaker

        def after(res, *_):
            if res == "not sent":
                late(device, line, big=False)
            elif res == "unknown":
                from . import voiceguard
                voiceguard.telegram_send(f"🔇 (sent to the {where.room_of(device)} speakers, maybe not heard) {line}")
            elif res == "overtaken" and kind not in aloud.QUICK:
                from . import voiceguard
                voiceguard.telegram_send(f"🔇 ({aloud.OVERTAKEN}) {line}")
        aloud.start(big, line, after)
    return out


def reset() -> None:  # tests
    _sat.clear()
    with _cv:
        _turns.clear()
        _asked.clear()
        _last.clear()
        _speaking.clear()
