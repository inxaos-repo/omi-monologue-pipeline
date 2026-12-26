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

from . import guests, voices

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
    from . import env
    return env.num(name, default)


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


def around(device: str | None) -> bool:
    return bool(_conf(device).get("near"))


def _near(dev: str, new: str, old: str, eid: str, data: dict) -> None:
    """The music on the speakers around this one: near.py."""
    from . import duck, ledger, near
    if not duck.enabled():
        return
    if new == "listening" and old != new:
        if ledger.claim(f"near:{eid}:{(data['new_state'].get('context') or {}).get('id') or int(time.time())}", time.time()):  # in a rollout both pods see this event
            near.listening(dev)
    elif new in ("listening", "processing", "responding"):
        near.busy(dev)
    else:
        near.idle(dev)


def ends_dip(device: str | None) -> bool:
    """This speaker's own state says when Bob has finished talking. The turn is over earlier: when Home Assistant has the text."""
    return bool(_conf(device).get("satellite") and player(device)) and not is_test(device)


_woke: dict[str, float] = {}  # speaker -> when it began to listen


def woke(device: str, now: float) -> float | None:
    """When he said the wake word there: Home Assistant shows the speaker listening from that moment. Used once."""
    t = _woke.pop(device, None)
    return t if t and 0 <= now - t <= 40 else None  # it listens for 30 s at most, then come the words


_sat: dict[str, tuple[str, float]] = {}  # speaker -> its state, since


_answered: dict[str, float] = {}  # speaker -> when it finished talking
_reopened: dict[str, bool] = {}   # speaker -> it listens without "Hey Bob"


def busy() -> str | None:
    """A room speaker that hears him, works on something or answers, or the big speakers talking: who takes the next words belongs to that one."""
    from . import aloud
    now = time.time()
    for d, (s, t) in list(_sat.items()):
        if not is_test(d) and now - t < {"listening": EAR_MAX, "processing": 30, "responding": voices.MOST_S}.get(s, 0):
            return d
    if any(x["end"] is None and now - x["t0"] < voices.MOST_S for x in list(aloud.said)):
        return "the big speakers"
    with _cv:
        return next((d for d, t in _turns.items() if t["open"] and not is_test(d)), None)


def hearing(asked: float | None = None) -> list[str]:
    """Speakers that listen, or whose words are being worked out. For no longer than they can: an event may be missed, or a speaker hangs.
    asked = when his last request was complete: a speaker that woke before it and still listens 5 s later has nothing to add to it."""
    now, out = time.time(), []
    for d, (s, t) in list(_sat.items()):
        if s == "processing" and now - t < 30 or s == "listening" and now - t < EAR_MAX and not (asked and t <= asked and now - asked >= _f("OMI_ROOM_TAKES_S", "5")):
            out.append(d)
    return out


# --- one sentence, several microphones: the one he wears says WHAT, the room speaker he stands at answers
# Work starts with whoever has the words first. A room speaker's turn can't be cut short (a PineVoice that is interrupted while it listens keeps streaming and
# hears no wake word any more), so when the phone was first, the room's own turn takes over the phone's answer as soon as it ends.
_ear: dict[str, dict] = {}    # speaker -> {t: listening since, end: when it had the sound, None = still listening}; the last one stays, with over = True
_worn: dict[str, float] = {}  # phone or pendant -> its last wake, by our clock
_aloud: list[dict] = []       # what Bob said on room speakers {device, text, at}
_offered: dict[str, dict] = {}  # speaker -> the phone's answer, waiting for this speaker's turn to take it
_hushed: dict[str, threading.Event] = {}
_silenced: dict[str, float] = {}  # phone -> until when nothing it says for its last request is heard: a room speaker had the real one
_void: list[str] = []         # turns whose words were corrected: what still comes for them is not said
EAR_MAX = 16.5  # Home Assistant listens 15 s at most, then come the words
SAME_S = 1.5    # two wakes of one "Hey Bob", by one clock
NOTHING = "(nothing)"  # what the agent says when nothing was asked


def worn_wake(device: str, wake_s: float | None) -> None:
    """A phone reports its wake within about 0.1 s, long before the words."""
    from . import clock
    if wake_s and is_personal(device):
        _worn[device] = clock.ours(device, wake_s)


def near(device: str) -> list[str]:
    """The private room speakers that woke for the phone's open request."""
    from . import turns
    at = turns.wake_or_recording(device)
    if not at or is_room(device):
        return []
    return [d for d, e in list(_ear.items()) if d != device and at[0] <= e["t"] <= at[1] and not is_test(d) and is_private(d)]


def beside(device: str) -> str | None:
    """The one of them. None = none, or several and nothing that tells which."""
    ds = near(device)
    return ds[0] if len(ds) == 1 else None


def quiet_ear(speakers: list[str]) -> str | None:
    """OMI_PHONE_QUIET = "Loft": the rooms where the phone leaves the short line to a room speaker that heard him too. -> that speaker, if it can say one right now
    ("filler" is set there and music plays, aloud.own_line). In all other cases the phone says it, so a room always has one of the two. Unset = always the phone."""
    from . import aloud, where
    rooms = {where.key(r) for r in os.environ.get("OMI_PHONE_QUIET", "").split(",") if r.strip()}
    return next((d for d in speakers if where.key(where.room_of(d)) in rooms and aloud.own_line(where.room_of(d))), None) if rooms else None


def said_own(dev: str, since: float) -> bool:
    return any(x["device"] == dev and x["at"] >= since for x in list(_aloud))


def heard_too(device: str, wake: dict) -> bool:
    """The same before the phone's turn is open: did a private room speaker wake at the same moment? Its early "Hmm, let me see." went out here, beside the room's
    turn, and the phone heard no "Hey Bob" while it played (2026-12-25 21:10:02)."""
    from . import clock
    at = clock.ours(device, float(wake["wake_ms"]) / 1000) if wake.get("wake_ms") else float(wake.get("detected_at") or 0)
    return bool(quiet_ear([d for d, e in list(_ear.items()) if abs(e["t"] - at) <= 3 and not is_test(d) and is_private(d)]))


def ear(dev: str) -> dict | None:
    """The latest "Hey Bob" at this speaker."""
    return _ear.get(dev)


def still_hears(dev: str) -> bool:
    e = _ear.get(dev)
    return bool(e and not e["end"] and not e.get("over") and time.time() - e["t"] < EAR_MAX)


def taken_over(phone: str) -> bool:
    """A room speaker has the real request, or completes it. Only looks."""
    return _silenced.get(phone, 0) > time.time() or phone in _hushed


def answers_for(item: dict) -> bool:
    """The phone's answer is ready: is a room speaker there to say it? Decided now, not when he asked. True = that one says it, or the phone does after all when
    the speaker's turn doesn't end in time."""
    from . import turns
    dev = beside(item["device"])
    if not dev:
        return False
    e, now = _ear[dev], time.time()
    with _cv:
        t = _turns.get(dev)
        there = bool(t and t["open"] and t.get("adopts") == item["device"])
        listens, takes = not there and not e["end"], _f("OMI_ROOM_TAKES_S", "5")
        until = now + takes  # it still listens, or its words are on their way
        if listens and not (dev in _speaking and speaking()):
            until = min(until, (turns.asked_at(item["device"]) or now) + takes)  # from the end of his request on: a slow answer has waited already
        if not there and (e.get("over") or until <= now or not (now - e["end"] < 3 if e["end"] else now - e["t"] < EAR_MAX or dev in _speaking and speaking())):
            return False
        _offered[dev] = item
        _cv.notify_all()

    def wait():
        from . import speak
        with _cv:
            while _offered.get(dev) is item and time.time() < (max(until, e["end"] + 3) if listens and e["end"] else until) and not (e.get("over") and not there):
                _cv.wait(0.2)
            left = _offered.get(dev) is item
            if left:
                _offered.pop(dev)
        if left:
            speak.back_to_phone(item)
    threading.Thread(target=wait, daemon=True, name="room-takes").start()
    return True


def hush(phone: str, wait: float = 6.0) -> None:
    """The phone carried out a piece of the sentence and this speaker completes it: the phone's own line isn't needed, but its command must be over first."""
    from . import turns
    if phone not in turns.waiting():
        return
    done = _hushed[phone] = threading.Event()
    done.wait(wait)
    _hushed.pop(phone, None)


def silence(phone: str) -> None:
    """The phone took a scrap for the request. It did nothing, so nobody waits for it, and what it still wants to say isn't said."""
    _silenced[phone] = time.time() + 60


def heard_again(phone: str) -> None:
    """A new request on the phone: its answers count again."""
    _silenced.pop(phone, None)


def hushed(phone: str) -> bool:
    if _silenced.get(phone, 0) > time.time():
        return True
    e = _hushed.get(phone)
    if e:
        e.set()
    return bool(e)


def correct(device: str, event_id: str, text: str) -> str:
    """The Omi understood something else than this speaker, for the same request. -> swapped: the speaker goes on with these words |
    done: too late, it was carried out or answered already."""
    with _cv:
        t = _turns.get(device)
        if not t or t.get("event") != event_id or not t["open"] or t["acting"] or _text(t["lines"]) or t.get("swap"):
            return "done"
        t["swap"] = text
        _cv.notify_all()
        return "swapped"


def agree(device: str, event_id: str) -> None:
    """The Omi understood the same: nothing to wait for."""
    with _cv:
        t = _turns.get(device)
        if t and t.get("event") == event_id:
            t["agreed"] = True
            _cv.notify_all()


def already(device: str, event_id: str, did: str, heard: str) -> None:
    """The other version was carried out before the Omi's words came. Say so, once; nothing is reversed."""
    line = f"I heard that two ways. I went with \"{did.strip().rstrip('.')}\", not \"{heard.strip().rstrip('.')}\"."
    with _cv:
        t = _turns.get(device)
        if t and t.get("event") == event_id and t["open"]:
            t["also"] = line
            return
    if is_room(device):
        threading.Thread(target=after, args=(device, line), daemon=True, name="two-ways").start()


def _waits_for_worn(device: str, text: str, began: float | None) -> bool:
    """A command, and the phone woke for it as well: its words are on their way (0.2 to 1.5 s later in five of six cases on 2026-12-25).
    A question starts at once: nothing is done by it, and it can still be corrected. "Pause" and "skip" don't wait either."""
    from . import ledger, versions
    return bool(began) and ledger.worn_wins() and is_private(device) and not _asks(text) and not versions.complete(text) and any(abs(w - began) <= SAME_S for w in _worn.values())


_ACTION = re.compile(r"\b(?:turn|switch|set|start|stop|paus|skip|play|resum|open|clos|lock|unlock|dim|mov|put|send|call|text|add|remind|cancel|delet|remov|order|buy|arm|disarm|restart|reboot|mut|print|book)"
                     r"(?:e|ing|ting|ping|ning)?\b", re.I)


def _asks(text: str) -> bool:
    """A question that nothing is done for. With an action word in it, it is a command: "How about turning on the fan?" """
    state = re.match(r"^\W*(?:hey bob\W*)?(?:is|are|was|were)\b", text, re.I) and not re.search(r"\b(?:and|then)\b", text, re.I)  # "Is the garage open?"
    acts = _ACTION.search(re.sub(r"(?:'s|\bis|\bare|\bwas)((?: \w+){0,3}) playing\b", r"\1", text, flags=re.I))  # "What's playing?"
    return (state or not acts) and bool(re.match(r"^\W*(?:hey bob\W*)?(?:what|who|when|where|why|how|which|is|are|was|were|do|does|did)\b", text, re.I))


_DO = re.compile(r"^\W*(?:please\W+)?(?:re)?(?:start|stop|call|text|message|send|tell|remind|add|remove|delete|set|show|open|close|lock|unlock|turn|play|pause|move|make|find|search|look|check|read|write|print|"
                 r"cancel|clear|update|run|launch|order|buy|book|help|go|give|get|put|take|say|repeat|dim|activate|enable|disable|arm|disarm|heat|cool|warm|wake|note|remember|forget|yes|no)\b", re.I)


def doubtful(text: str) -> bool:
    """A few words that ask for nothing we know: "That was it." The agent may say that nothing was asked."""
    from . import haact, media, musicmove, trivia
    from . import status as qstatus
    if _asks(text) or _DO.match(text) or len(text.split()) > 4:
        return False
    return not (media.classify(text) or musicmove.classify(text) or haact.classify(text) or qstatus.classify(text) or trivia.answer(text) or musicmove.looks_like_move(text))


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _bobs(said: str, answer: str) -> bool:
    import difflib
    a, b = _plain(said), _plain(answer)
    from . import ledger
    if len(a) < 4 or not b or ledger._QUESTION.search(said):  # "Is the office light on?" is not "The office light is on."
        return False
    if difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.9:
        return True
    return len(a) >= 12 and a in b and not answer.rstrip().endswith("?")  # part of a long answer; the words of a question may be his reply


def without_bob(device: str, text: str, since: float | None, now: float) -> str:
    """The words without what Bob said elsewhere while this one listened. "" = nothing else was heard. When in doubt they are his.
    What the big speakers say is ownwords.py's: there the end is known."""
    if since is None:
        return text
    from . import speak
    with speak._cv:
        lines = [(i["device"], i["text"], i.get("delivered_at") or i["queued_at"]) for i in speak._items.values() if not i.get("elsewhere")]
    lines += [(x["device"], x["text"], x["at"]) for x in _aloud]
    ws = text.split()
    for dev, line, at in lines:
        if dev == device or at > now or at < since - 0.5:
            continue
        if _bobs(text, line):
            return ""
        for i in range(2, len(ws)):  # his question first, then Bob's answer to it
            if ws[i - 1][-1] in ".?!" and _bobs(" ".join(ws[i:]), line):
                return " ".join(ws[:i])
    return text


AGAIN = "Sorry, what was that?"
_again: dict[str, float] = {}  # device -> when it asked him to repeat


def _once_more(device: str, began: float) -> str:
    """He called this speaker, and it understood nothing of what he said. It asks, once a minute at most; but not if the phone or another speaker has his request."""
    from . import mode, where
    until = time.monotonic() + (_f("OMI_STRAY_WAIT_S", "3") if any(abs(w - began) <= SAME_S for w in _worn.values()) else 0.3)
    while time.monotonic() < until and not where.newer_elsewhere(device, began):
        time.sleep(0.05)
    if where.newer_elsewhere(device, began) or time.time() - _again.get(device, 0) < 60 or not mode.speech_allowed():
        return ""
    _again[device] = time.time()
    return AGAIN


def on_satellite(data: dict) -> None:
    """A state_changed event from HA: turn the room's own player down while its speaker listens and answers."""
    eid, new = str(data.get("entity_id") or ""), (data.get("new_state") or {}).get("state")
    if not eid.startswith("assist_satellite."):
        return
    dev = next((d for d, c in speakers().items() if c.get("satellite") == eid), None)
    if dev:
        old = _sat.get(dev, ("", 0.0))[0] if data.get("old_state") is None else data["old_state"].get("state")
        _sat[dev] = (str(new), time.time())
        if new == "responding" and old != new:
            voices.starts(dev)
        elif old == "responding" and old != new:
            voices.ends(dev)
            _answered[dev] = time.time()
        if new == "listening" and old != new:
            # Bob asked something: the microphone opened by itself, nobody said "Hey Bob". Straight from "responding" is a "Hey Bob" over his answer.
            _reopened[dev] = old != "responding" and (dev in _asked or time.time() - _again.get(dev, 0) < 15) and time.time() - _answered.get(dev, 0) < 0.6
    if dev and new == "listening" and (data.get("old_state") or {}).get("state") != "listening":
        _woke[dev] = time.time()
        from . import where
        where.note(dev, "wake", t=_woke[dev])
        with _cv:
            _ear[dev] = {"t": _woke[dev], "end": None}
    elif dev and dev in _ear and new != "listening":
        with _cv:
            if new == "processing":
                _ear[dev]["end"] = _ear[dev]["end"] or time.time()
            else:
                _ear[dev]["over"] = True
            _cv.notify_all()
    if dev and new != "listening":
        _speaking.pop(dev, None)
    if dev and around(dev):
        _near(dev, new, old, eid, data)
    if not dev or not player(dev):
        return
    from . import aloud, duck, ledger
    now, th = time.time(), None
    if new == "listening" and not duck.ducked(dev) and ledger.claim(f"dip:{eid}:{(data['new_state'].get('context') or {}).get('id') or int(now)}", now):
        th = duck.on_wake(dev, int(now * 1000), player(dev))  # claimed: in a rollout both pods see this event
    elif new in ("listening", "processing", "responding"):
        if duck.ducked(dev):
            duck.on_wake(dev, int(now * 1000), player(dev))  # still busy: keep it down
    else:
        duck.on_turn_end(dev)
    if new == "listening" and (data.get("old_state") or {}).get("state") != "listening":
        from . import where
        aloud.stop(where.room_of(dev), _woke[dev], th)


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


def is_nothing(text: str) -> bool:
    return text.strip().lower().strip(".") == NOTHING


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
        elif tag in _void:
            item["late_to"] = "not said: another version of the question was answered"
            return False
    if not ok and is_nothing(item.get("full") or item["text"]):
        item["late_to"] = "not said: nothing was asked"  # after "Still working on it": the turn is over, and there is nothing to tell
        if not (t and t["open"]):  # never a newer turn
            from . import turns
            turns.end(dev, "nothing-asked")
        return False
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


def late(device: str, text: str, wait: float = 7, say: str | None = None, big: bool = True, asked: bool = False) -> str:
    """A result that comes after the turn closed: said on the speaker that asked, else Telegram, never both.
    -> speaker | speaking (after `wait` s still at it; Telegram follows by itself if it fails) | unknown | telegram | lost.
    Needs the speaker's assist_satellite entity (none = Telegram only).
    asked = he asked a moment ago and waits for it: also in the quiet hours, like any answer.
    `say` = what is said when that differs from the text for Telegram.
    Not said on a shared speaker: the job may have started before guest mode, with Damon's notes."""
    from . import mode, outreach, spoken, voiceguard
    instead = lambda: "telegram" if voiceguard.telegram_send(f"🎙️ ({name(device)} speaker) {text}") else "lost"  # noqa: E731
    sat = _conf(device).get("satellite")
    with _cv:
        busy = bool((_turns.get(split(device)[0]) or {}).get("open"))  # don't talk over the next question
    if sat and is_private(device) and not busy and mode.speech_allowed() and (asked or not outreach.quiet_hours()):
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
            _aloud.append({"device": dev, "text": spoken.reword(say or text), "at": time.time()})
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
    return IN_TELEGRAM if ok else "I can't say that aloud now, and Telegram didn't take it."


IN_TELEGRAM = "I've put that in Telegram."
# Always the same few: Home Assistant keeps their sound. At least four words: a shorter line isn't recognised as Bob's when the phone hears it (ownwords.py).
LOOKING, DOING = ("Let me check that for you.", "Give me a moment."), ("Give me a moment.", "One moment, I'm on it.")
_said_fillers = [0]


def _still_at_it(device: str, since: float) -> dict | None:
    """The open turn that has nothing to say yet. The agent's own "On it." in a room turn is never said, so it doesn't count as something."""
    with _cv:
        t = _turns.get(split(device)[0])
        if not t or not t["open"] or t["at"] < since or _text(t["lines"]) or t.get("acked") or not (t.get("asked") or t.get("adopts")):
            return None
        return None if t["done"] and (t["rec"] or {}).get("kind") != "delegated" else t


def run(device: str, text: str, conversation_id: str | None = None, be=None, wait: float | None = None) -> dict:
    """One room turn. -> {text, continue, kind, turn_id, late}. Empty text = say nothing.

    Where the answers come from the big speakers and that room has "filler" (seconds), the small speaker says a short line when the answer takes longer. The line is all
    Home Assistant gets for this turn, so it can't hold up the answer: that goes on being made and comes from the big speakers. In other rooms there is no such
    line: there the answer itself has to come back in this turn."""
    from . import aloud, mode, where
    after = aloud.own_line(where.room_of(device))
    if not after or is_test(device):
        return _run(device, text, conversation_id, be, wait)
    box, over, gate, t0 = {}, threading.Event(), threading.Lock(), time.time()

    def work():
        try:
            box["r"] = _run(device, text, conversation_id, be, wait)
        except Exception as e:  # noqa: BLE001 - raised again below, or said
            box["e"] = e
        with gate:
            over.set()
            gone = box.get("gone")
        if not gone:
            return
        r = box.get("r") or {"text": "Sorry, something went wrong."}
        if r["text"] and not r.get("late") and r["text"] != IN_TELEGRAM:  # a question back to him, or the music has stopped: not from the big speakers
            late(device, r["text"], asked=True)
    threading.Thread(target=work, daemon=True, name=f"turn-{device}").start()
    if not over.wait(after):
        t = _still_at_it(device, t0)
        with gate:
            if t and not over.is_set() and aloud.own_line(where.room_of(device)) and not doubtful(text) and mode.speech_allowed() and is_private(device):
                box["gone"] = True
                _said_fillers[0] += 1
                line = (LOOKING if _asks(text) else DOING)[_said_fillers[0] % 2]
                _aloud.append({"device": device, "text": line, "at": time.time()})
                print(f"[omi-room] {device}: still at it after {after:g} s, says a short line", flush=True)
                return {"text": line, "continue": False, "kind": "filler", "turn_id": t["id"], "late": False}
    over.wait()
    if "e" in box:
        raise box["e"]
    return box["r"]


def _run(device: str, text: str, conversation_id: str | None = None, be=None, wait: float | None = None) -> dict:
    from . import followup, ledger, mode, responder, turns, versions
    text = " ".join((text or "").split())
    if not text:
        raise ValueError("empty text")
    if len(text) > 500:
        raise ValueError("text > 500 chars")
    now, test = time.time(), is_test(device)
    from . import aloud, recent as rec_, where
    began = woke(device, now)
    if not test:
        from . import ownwords
        frm = began or now - 15
        if _reopened.get(device) and began and voices.over(device, began, (_ear.get(device) or {}).get("end") or now) >= 0.3:
            # Bob had asked something here, so it listens without "Hey Bob"; and just then the phone or another speaker was talking
            ownwords.note(device, text, "", frm, now, why := 'another speaker was talking, and no "Hey Bob"')
            print(f"[omi-room] {device}: {why}: {guests.words(text)}", flush=True)
            responder._log({"ts": now, "device": device, "question": "", "kind": "dropped", "reason": why})
            return {"text": "", "continue": False, "kind": "duplicate", "turn_id": None, "late": False}
        why = "heard Bob himself" if aloud.own_words(where.room_of(device), text, began, now) else None
        kept = "" if why else without_bob(device, text, began, now)
        if not why and rec_.other_script(text):
            why, kept = "another script", ""
        if not why and kept and began and not _reopened.get(device):
            kept, before = ownwords.own_line(device, kept, began, now), kept
            if kept != before:
                why = "heard its own line"  # he called it while it talked; another speaker's voice more likely woke it by mistake
        if not why and kept:
            his = ownwords.heard(device, kept, frm, now)
            kept = his if his == kept or ownwords.enough(his) else ""
        if not why and kept != text:
            why = "heard Bob as well" if kept else "heard Bob himself"
        if why:
            ownwords.note(device, text, kept, frm, now, why)
        if not why and device not in _asked and ledger.noise(text):
            why, kept = "noise", ""
        if why:
            print(f"[omi-room] {device}: {why}: {guests.words(text)}{', asked: ' + guests.words(kept) if kept else ''}", flush=True)
        if not kept and why:
            responder._log({"ts": now, "device": device, "question": "", "kind": "dropped", "reason": why})
            if began and not _reopened.get(device) and why in ("another script", "heard its own line") and (say := _once_more(device, began)):
                _aloud.append({"device": device, "text": say, "at": time.time()})
                return {"text": say, "continue": mode.followup_allowed(), "kind": "repeat", "turn_id": None, "late": False}
            return _phones_answer(device, now, began, conversation_id) or {"text": "", "continue": False, "kind": "duplicate", "turn_id": None, "late": False}
        text = kept or text
    _speaking.pop(device, None)
    if not test and responder.half(text) and not (_asked.get(device) and responder.whole_reply(text)):
        # half a sentence here: whoever hears more of it answers, and nobody talks over him
        other = ledger.taken(device, began or now - 3) or responder.still_hearing()
        if other:
            print(f"[omi-room] {device}: {guests.words(text)} left to {other}", flush=True)
            responder._log({"ts": now, "device": device, "question": text, "kind": "dropped", "reason": f"half a sentence, {other} hears the rest",
                            **({} if is_private(device) else {"shared": True})})
            return _phones_answer(device, now, began, conversation_id) or {"text": "", "continue": False, "kind": "left", "turn_id": None, "late": False}
    t = {"id": uuid.uuid4().hex[:8], "device": device, "at": now, "open": True, "lines": [], "rec": None, "done": False, "private": is_private(device), "acting": False}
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
    went, lead = None, ""  # other words than this speaker understood, and how that is said
    if not test:
        ev = ledger.admit("omi-wake-pe", device, text, key=f"{device}:{t['id']}", ts=now, woke=began)
        first = ev.get("first") or {}
        if ev["reason"] == "instead":  # the phone was first, with "That was it." or "Set a timer"
            print(f"[omi-room] {device}: {first['device']} had only {guests.words(first['text'])}, nothing was done for it; this one counts", flush=True)
            silence(first["device"])
            t["agreed"] = True  # its words are known: nothing to wait for
        elif not ev["act"]:
            print(f"[omi-room] {device}: no answer to {guests.words(text)}: {ev['reason']} of {ev.get('ref')}", flush=True)
            responder._log({"ts": now, "device": device, "question": text, "kind": "dropped", "reason": f"{ev['reason']} of {ev.get('ref')}",
                            **({} if is_private(device) else {"shared": True})})  # perhaps a guest's words
            full = versions.whole(first.get("text") or "", text) if is_personal(first.get("device")) and is_private(device) else None
            if not full:
                return _phones_answer(device, now, began, conversation_id) or {**out, "kind": "duplicate"}
            print(f"[omi-room] {device}: {first['device']} had only {guests.words(first['text'])}; completed to {guests.words(full)}", flush=True)
            hush(first["device"])
            text = went = wake["question"] = full
            lead = f"At first I only heard \"{first['text'].strip().rstrip('.!')}\"."
        elif ev.get("rest"):  # the other device has done the first half
            text = wake["question"] = ev["rest"]
        t["event"] = ev["event_id"]
        wake["ledger"] = {"event_id": ev["event_id"], "reason": ev["reason"]}
    prev = _last.get(device)
    if not asked and prev and now - prev["at"] < 180:
        wake["context"] = (f"[Just before, at this speaker they asked: \"{prev['q']}\" and you said: \"{prev['a']}\". "
                           f"Words like 'it', 'there' or 'that one' most likely refer to this.]")
    if asked:
        wake.update(context=asked["text"], expects_reply=True,
                    followup={"parent_turn_id": asked["turn"], "conversation_id": asked["turn"], "depth": 1})
    from . import goon
    doubt = bool(_reopened.get(device)) or bool(asked) and not began  # not when he said "Hey Bob" after all
    goon.heard(device, t["id"], doubt, t["lines"])
    with _cv:
        old = _turns.get(device)
        if old:
            old["open"] = False
        _turns[device] = t
        _cv.notify_all()

    def start(t, wake):
        t["asked"] = True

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

    if not went and _waits_for_worn(device, text, began):
        # "Cheers." is hardly what he wanted: the phone's "Skip." came 1.7 s after it (2026-12-25 19:56)
        until = time.monotonic() + (_f("OMI_STRAY_WAIT_S", "3") if versions.did_nothing(text) else _f("OMI_WORN_WAIT_S", "1.5"))
        with _cv:
            while t["open"] and not t.get("swap") and not t.get("agreed") and (left := until - time.monotonic()) > 0:
                _cv.wait(left)
    with _cv:
        if t.get("swap"):
            went = t.pop("swap")
            lead = f"I went with \"{went.strip().rstrip('.?!')}\"."
        t["acting"] = went is not None or not (_asks(text) or versions.did_nothing(text))  # from here on it can't be corrected
    if went and went != text:
        text = went
        wake["question"] = went
    if t["open"]:
        start(t, wake)

    limit = _f("OMI_ROOM_WAIT_S", "20") if wait is None else wait
    unsure = not test and not asked and doubtful(text)
    end = time.monotonic() + (min(limit, _f("OMI_ROOM_DOUBT_S", "8")) if unsure else limit)
    with _cv:
        while t["open"]:
            if t.get("swap"):  # a question that the Omi understood better: the first one is not answered any more
                new = {**t, "id": uuid.uuid4().hex[:8], "lines": [], "rec": None, "done": False, "acting": True, "swap": None, "agent": False}
                _void.append(t["id"])
                del _void[:-20]
                text, t["open"] = t["swap"], False
                t = _turns[device] = new
                goon.heard(device, t["id"], doubt, t["lines"])
                out["turn_id"], unsure = t["id"], False
                end = time.monotonic() + limit
                start(t, {**wake, "question": text})
                continue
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
    if is_nothing(out["text"]) or out["late"] and unsure:  # nothing was asked, and nothing runs
        print(f"[omi-room] {device}: nothing asked in {guests.words(text)}", flush=True)
        turns.end(device, "nothing-asked")  # if the agent says something after all, late() says it
        return {**out, "text": "", "kind": "nothing", "late": False}
    if out["text"] and lead and kind != "confirmation":
        out["text"] = f"{lead} {out['text']}"
    if out["text"] and t.get("also"):
        out["text"] += " " + t["also"]
    if out["late"]:
        # Not if he has asked something elsewhere meanwhile: it would talk over that. The answer itself still comes when it is there.
        out["text"] = (LATE_ONE if one_brain(device) else LATE) if mode.speech_allowed() and not where.newer_elsewhere(device, t["at"]) else ""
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
    if out["text"] and not test:
        _aloud.append({"device": device, "text": out["text"], "at": time.time()})
        del _aloud[:-20]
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
            elif res == "overtaken" and not aloud.quick(kind, line):
                from . import voiceguard
                voiceguard.telegram_send(f"🔇 ({aloud.OVERTAKEN}) {line}")
        aloud.start(big, line, after)
    return out


def _phones_answer(device: str, now: float, began: float | None, conversation_id: str | None) -> dict | None:
    """This speaker heard the same request later than the phone, which is working on it: the answer is said here, where he stands."""
    from . import mode, turns
    with _cv:
        ready = _offered.get(device)
    phone = ready["device"] if ready else next((d for d in turns.waiting() if is_personal(d) and beside(d) == device), None) if began else None
    if not phone:
        return None
    t = {"id": uuid.uuid4().hex[:8], "device": device, "at": now, "open": True, "lines": [], "rec": None, "done": False, "private": is_private(device), "acting": True, "adopts": phone}
    end = time.monotonic() + _f("OMI_ROOM_WAIT_S", "20")
    with _cv:
        _turns[device] = t
        _cv.notify_all()
        gone = 0
        while t["open"] and device not in _offered and (left := end - time.monotonic()) > 0:
            _cv.wait(min(left, 0.25))
            gone = 0 if phone in turns.waiting() else gone + 1
            if not mode.speech_allowed():
                break  # silent mode: the phone's side sends it to Telegram
            if gone > 2 and device not in _offered:
                break  # said elsewhere, or there is nothing to say
        got = _offered.pop(device, None) if t["open"] else None
        t["open"] = False
        _cv.notify_all()
    if not got:
        return None
    from . import speak
    speak.said_in_room(got)
    t["lines"] = lines = [got]
    said = " ".join(x["text"] for x in lines)
    if (moved := _guests_now(device, {**t, "lines": lines}, None)) is not None:
        said = moved
    if not mode.speech_allowed():  # silent mode came on while he waited
        if said and got.get("source") != "api":  # the agent's own answers are in Telegram already
            from . import voiceguard
            voiceguard.telegram_send(f"🔇 {said}")
        return {"text": "", "continue": False, "kind": "answer", "turn_id": t["id"], "late": False}
    _aloud.append({"device": device, "text": said, "at": time.time()})
    again = said.endswith("?") and mode.followup_allowed()
    if again:
        _asked[device] = {"text": said, "turn": t["id"], "conv": conversation_id, "until": time.time() + 90, "agent": agent(device)}
    print(f"[omi-room] {device}: says the answer to what {phone} heard", flush=True)
    return {"text": said, "continue": again, "kind": "answer", "turn_id": t["id"], "late": False}


def reset() -> None:  # tests
    _sat.clear(), _answered.clear(), _reopened.clear(), voices.reset()


    _ear.clear(), _aloud.clear(), _woke.clear(), _worn.clear(), _void.clear(), _offered.clear(), _hushed.clear(), _silenced.clear(), _again.clear()
    with _cv:
        _turns.clear()
        _asked.clear()
        _last.clear()
        _speaking.clear()
