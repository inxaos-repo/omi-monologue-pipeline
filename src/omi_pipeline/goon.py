"""He goes on speaking after Bob has started on the first part: "Tell me about the plan. ... And what it costs."

Only his own phone or pendant (a room speaker listens on by itself, bob_voice 1.3). Every question there has a tag; the agent speaks to "omi-phone-t<tag>", so a line
is known to belong to the first part or to the whole.

- The first answer isn't out yet: it is held back, the whole question goes to the agent, and that answer is said. If none comes within OMI_HELD_S (15 s) the held one
  is said: never silence. A restart in between says it too (held.json).
- The first answer is playing or was said: it stays, and the agent is told what was said.
- What was done for the first part isn't done again: the whole goes to the agent, not to the quick commands, with what was done.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

_lock = threading.RLock()
_asked: dict[str, dict] = {}  # tag -> {device, tag, q, at, lines, talking, next, held, held_at, released}
_local = threading.local()    # the tag of the turn whose prompt is being made

# what follows belongs to the sentence before; anything else ("Did you feed the dog?") is another matter
_GOES_ON = re.compile(r"^\W*(?:and|or|but|also|plus|then|for|in|on|at|with|without|because|to|about|from|until|till|when|while|if|that|which|who|where|except|only|instead|"
                      r"especially|including|like|so|of|by|after|before|between|as|than|i mean|or rather|actually|no|not)\b", re.I)
# said while the agent is still at it: no answer yet
_MOMENT = re.compile(r"^\W*(?:okay|ok|sure|alright)?\W*(?:(?:just )?(?:one|a|give me a) (?:moment|second|sec|minute)|hang on|hold on|let me (?:check|look|see)|(?:i'm |i am |still )?(?:checking|looking|working on it)|on it)"
                     r"(?:\W+\w+){0,6}\W*$", re.I)


def _f(k: str, d: str) -> float:
    return float(os.environ.get(k, d))


def _file() -> Path:
    return Path(os.environ.get("OMI_INTAKE_DIR", "/data/intake")) / "held.json"


def _norm(t: str) -> list[str]:
    return re.findall(r"[\w']+", (t or "").lower())


def rest(first: str, whole: str, was_half: bool) -> str | None:
    """What he said after the first part, if it goes on with it. The same words can be transcribed a little differently the second time."""
    a, b = _norm(first), _norm(whole)
    if not a or len(b) <= len(a):
        return None
    if b[:len(a)] != a:
        import difflib
        if difflib.SequenceMatcher(None, a, b[:len(a)]).ratio() < 0.75:
            return None
    spans = list(re.finditer(r"[\w']+", whole))
    tail = whole[spans[len(a)].start():].strip()
    return tail if was_half or _GOES_ON.match(tail) else None


def ask(device: str, q: str) -> str:
    """A question goes to the agent. -> its tag"""
    tag = uuid.uuid4().hex[:8]
    with _lock:
        for t in [t for t, x in _asked.items() if time.time() - x["at"] > 600]:
            _asked.pop(t)
        _asked[tag] = {"device": device, "tag": tag, "q": q, "at": time.time(), "lines": []}
    return tag


def address(device: str) -> str:
    tag = getattr(_local, "tag", None)
    return f"{device}-t{tag}" if tag else device


def using(tag: str | None):
    """Prompts made in this thread carry this tag."""
    _local.tag = tag


# --- what was done since: told to the agent, and a step isn't done twice for one sentence ----------
_done: list[dict] = []  # the last actions of Bob's: {t, device, what, ents, level}
_STEPS = {"media_player.media_next_track", "media_player.media_previous_track", "media_player.volume_up", "media_player.volume_down", "media_player.media_play_pause"}
_MORE = re.compile(r"\b(?:again|twice|another|once more|one more|two|three|four|five|times|both|the next|further|more|too)\b", re.I)
_LOUD = re.compile(r"\b(?:loud\w*|quiet\w*|soft\w*|volume|up|down|higher|lower|more|less|percent|bit|\d+)\b", re.I)


def did(device: str | None, domain: str, service: str, ents: list[str], data: dict) -> None:
    """haact.call has carried this out, or sent it and got no answer."""
    v = data.get("volume_level")
    with _lock:
        _done.append({"t": time.time(), "device": device, "what": f"{domain}.{service}", "ents": sorted(ents), "level": v if isinstance(v, (int, float)) else None})
        del _done[:-60]


def _since(device: str | None, t: float) -> list[dict]:  # under _lock
    return [a for a in _done if a["t"] >= t and a["device"] in (device, None)]


def _told(acts: list[dict]) -> str:
    out = dict.fromkeys(f"{a['what']} on {', '.join(a['ents'][:4]) or 'the house'}" + (f" (volume {round(a['level'] * 100)}%)" if a["level"] is not None else "") for a in acts)
    return "; ".join(list(out)[:8])


def again(device: str | None, domain: str, service: str, ents: list[str]) -> str | None:
    """The voice agent wants a step that was done already for an earlier part of the same sentence: why not. Told once: if it calls again, he did ask for more.
    A new question with a wake word is never affected."""
    what = f"{domain}.{service}"
    if what not in _STEPS and service != "toggle" and what != "media_player.volume_set":
        return None
    now = time.time()
    with _lock:
        x = next((x for x in reversed(_asked.values()) if x.get("next") and x["device"] == (device or x["device"]) and x["next"] in _asked
                  and 0 <= now - _asked[x["next"]]["at"] <= _f("OMI_SAME_S", "20")), None)
        if not x:
            return None
        new = _asked[x["next"]]
        tail = rest(x["q"], new["q"], True) or ""
        if (_LOUD if what == "media_player.volume_set" else _MORE).search(tail) or any(y["device"] == new["device"] and y["at"] > new["at"] for y in _asked.values()):
            return None
        old = next((a for a in reversed(_since(x["device"], x["began"])) if a["t"] <= new["at"] and a["what"] == what and a["ents"] == sorted(ents)), None)
        key = (what, *sorted(ents))
        if not old or key in new.setdefault("refused", []):
            return None
        new["refused"].append(key)
    return (f"NOT SENT: {what} was done {max(1, round(now - old['t']))} s ago for the first part of what he said. Don't do it again; say that it is done. "
            "Only if he really asked for it once more, call it again.")


def went_on(tag: str, q: str, did: str = "", busy: bool = False, began: float | None = None) -> tuple[str, str]:
    """The whole question replaces this one. -> (its tag, what the agent has to know about the first part)"""
    from . import speak
    with _lock:
        old = _asked[tag]
        old["began"] = min(began or old["at"], old["at"])
        new = ask(old["device"], q)
        acts = _told(_since(old["device"], old["began"]))
        old["next"] = new
        for x in _asked.values():  # a third part: what the first was to say belongs to the second now
            if x.get("next") == tag and not x.get("released"):
                x["released"] = "merged"
                if x.get("held") and not old.get("held"):
                    old["held"] = [{**h, "before": True} for h in x.pop("held")]
        for item in list(old["lines"]):
            if speak.take_back(item["id"]):  # it was waiting to be fetched: not said yet
                old["lines"].remove(item)
                old.setdefault("held", []).append({"text": item.get("full") or item["text"], "voice": item.get("voice")})
        said = " ".join(x["text"] for x in old["lines"])
        held = " ".join(x["text"] for x in old.get("held", []))
        if old.get("held"):
            old["held_at"] = time.time()
        _save()
    _later(tag)
    note = f"They went on speaking after a pause. What you were asked a moment ago (\"{old['q']}\") was only the first part; below is the whole request."
    if said:
        note += f" You have already said aloud: \"{said}\". Don't say that again; say only what is new or different."
    elif held:
        note += f" Your answer to the first part (\"{held}\") was NOT said aloud: answer the whole."
    else:
        note += " Answer the whole; an answer to the first part alone isn't said aloud any more."
    if busy:
        note += " The system is still busy doing the first part: it is being done, so don't do it, and say that it is still under way."
    if did:
        note += f" The system has already done this for the first part: {did}"
    if acts:
        note += f" Carried out in Home Assistant since they began: {acts}."
    return new, note + " Anything you or the system already did for the first part is done: never do it a second time, change it only if the whole request asks for something else, and say what was done."


def hold(tag: str | None) -> None:
    """He is speaking again and it isn't all here yet: an answer that comes now waits."""
    with _lock:
        if tag in _asked:
            _asked[tag]["talking"] = time.time()


def line(device: str, tag: str | None, item: dict) -> bool:
    """The agent speaks. True = say it now; False = not now, or not at all."""
    with _lock:
        x = _asked.get(tag or "")
        while x and x.get("released") == "merged":
            x = _asked.get(x["next"])
        if not x:  # no address: a reminder, a finished download. It answers nothing
            return True
        if x.get("released") == "answered":
            print(f"[goon] {device}: the whole question has its answer, not said: {item['text'][:80]!r}", flush=True)
            return False
        if not x.get("released") and (x.get("next") or time.time() - x.get("talking", 0) < 5):
            x["held"] = [h for h in x.get("held", []) if not h.get("before")] + [{"text": item["full"], "voice": item.get("voice")}]
            x["held_at"] = time.time()
            _save()
            _later(x["tag"])
            print(f"[goon] {device}: he went on, held back: {item['text'][:80]!r}", flush=True)
            return False
        x["lines"].append(item)
        if not _MOMENT.match(item["text"]):
            answered(x["tag"])
    return True


def answered(tag: str | None) -> None:
    """The whole question has its answer: what is held back for its first parts isn't needed any more."""
    with _lock:
        done, todo = False, [tag]
        while todo:
            t = todo.pop()
            for x in _asked.values():
                if x.get("next") == t and not x.get("released"):
                    x["released"], done = "answered", True
                    x.pop("held", None)
                    todo.append(x["tag"])
        if done:
            _save()


def _later(tag: str) -> None:
    t = threading.Timer(_f("OMI_HELD_S", "15"), _give_up_waiting, (tag,))
    t.daemon = True
    t.start()


def _give_up_waiting(tag: str) -> None:
    """No answer to the whole in time. The clock starts with the last thing that happened; so an older timer finds less time gone and leaves it to the newer."""
    with _lock:
        x = _asked.get(tag)
        if not x or x.get("released") or not x.get("held"):
            return  # nothing held: if its line comes now, it starts a clock of its own
        last = x.get("held_at", 0)
        if time.time() - last < _f("OMI_HELD_S", "15") - 0.05:
            return
        if not _still_held(tag):  # two processes during a deploy: the whole question got its answer in the other one
            x["released"] = "elsewhere"
            return
        lines, x["released"] = x.pop("held"), "waited"
        _save()
    _say_held(x["device"], tag, lines)


def _still_held(tag: str) -> bool:
    try:
        return tag in json.loads(_file().read_text())
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True  # can't tell: rather said twice than never


def failed(tag: str | None) -> bool:
    """The agent has no answer to the whole question: what was held back for the first part is said now. False = there is nothing."""
    with _lock:
        old = next((x for x in _asked.values() if tag and x.get("next") == tag and not x.get("released") and x.get("held")), None)
        if not old:
            return False
        lines, old["released"] = old.pop("held"), "failed"
        _save()
    _say_held(old["device"], old["tag"], lines)
    return True


def _say_held(device: str, tag: str, lines: list[dict]) -> None:
    from . import ledger, speak
    if not ledger.claim(f"held:{tag}"):
        return  # the other pod has said it
    print(f"[goon] {device}: no answer to the whole question in time, saying the one held back", flush=True)
    for x in lines:
        speak.enqueue(device, x["text"], x.get("voice"), source="held")


def _save() -> None:  # under _lock
    now = time.time()
    keep = {t: {k: x[k] for k in ("device", "tag", "q", "at", "next", "held", "held_at") if k in x}
            for t, x in _asked.items() if (x.get("next") or x.get("held")) and not x.get("released") and now - x["at"] < 600}
    f = _file()
    try:
        if not keep:
            f.unlink(missing_ok=True)
            return
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f".held-{uuid.uuid4().hex[:6]}")
        tmp.write_text(json.dumps(keep))
        os.replace(tmp, f)
    except OSError as e:
        print(f"[goon] {e}", flush=True)


def recover() -> int:
    """After a restart. The old process may still live for a moment and say it itself: whoever claims it first."""
    try:
        d = json.loads(_file().read_text())
    except (OSError, ValueError):
        return 0
    n = 0
    with _lock:
        for t, x in d.items():
            if time.time() - x["at"] > 300 or t in _asked:
                continue
            _asked[t] = {"lines": [], **x}
            if x.get("next"):
                _asked.setdefault(x["next"], {"device": x["device"], "tag": x["next"], "q": "", "at": x["at"], "lines": []})
            n += bool(x.get("held"))
            left = max(1.0, x.get("held_at", 0) + _f("OMI_HELD_S", "15") - time.time())
            tm = threading.Timer(left, _give_up_waiting, (t,))
            tm.daemon = True
            tm.start()
    return n


def reset() -> None:
    with _lock:
        _asked.clear()
        _done.clear()
    using(None)
