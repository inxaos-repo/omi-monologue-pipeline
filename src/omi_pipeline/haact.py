"""Home Assistant actions: Bob's gated executor, fast-path voice classifier, and the action log.

Every HA call Bob makes goes through `call()`: it refuses gated services (unlock, garage open, alarm
disarm, deletes/overwrites) with an approval line, otherwise runs the call over the HA websocket so the
call's context id comes back, registers that id as Bob's, and appends one line to the action log.

Action log: $OMI_HA_LOG (default <intake>/../ha-actions.jsonl, i.e. /data/ha-actions.jsonl), JSONL, one line
per HA action:
  {ts, source, path, user, device, turn_id, transcript, domain, service, entities, data, result,
   context_id, parent_id, ha_user_id, error?}
source: bob_voice_fast | bob_voice_agent | bob_main | bob_other | ha_user | voice_satellite | ha_voice_automation
path:   fast | agent | token | ha_direct | satellite | automation   (agent: voice|main for Bob's own lines)
`halisten` writes the non-Bob lines from HA's event bus and skips context ids already logged here.

Fast path (`classify` + `fast`): direct lights/switch/climate/scene/cover-position commands resolve an
entity from the HA state list by name/area and execute in <1.5 s with a one-line spoken confirmation.
Anything ambiguous returns a fallback reason and the turn goes to the voice agent.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import threading
import time
import urllib.error
from collections import OrderedDict
from pathlib import Path

from . import env, hagate, hawire

_lock = threading.Lock()
_bob_ctx: "OrderedDict[str, dict]" = OrderedDict()   # context_id -> meta (also feeds halisten dedupe)
_logged: "OrderedDict[str, float]" = OrderedDict()   # context ids already written
_states_cache: dict = {"t": 0.0, "states": [], "live": False}
_states_idx: dict[str, int] = {}
_st_lock = threading.Lock()
_retain_q: list[dict] = []
MAX_IDS = 5000

BOB_SOURCES = ("bob_voice_fast", "bob_voice_agent", "bob_main")


def bob_source(path: str, agent: str) -> str:
    if path == "fast":
        return "bob_voice_fast"
    return "bob_main" if agent == "main" else "bob_voice_agent"


# --- gating -------------------------------------------------------------------------------------
GATED_SERVICES = {
    ("lock", "unlock"), ("lock", "open"),
    ("alarm_control_panel", "alarm_disarm"),
    ("homeassistant", "restart"), ("homeassistant", "stop"), ("recorder", "purge"),
    ("recorder", "purge_entities"),
}
DESTRUCTIVE = re.compile(r"(^|_)(delete|remove|purge|clear|reset|overwrite|wipe|erase|factory)(_|$)")
GARAGE = re.compile(r"garage|gate", re.I)
# Main Bob only acts on Damon's typed Telegram request, so HA restart/reloads are not gated for him.
# Voice (overheard speech) stays gated; homeassistant.stop stays gated for everyone.
MAIN_UNGATED = {("homeassistant", "restart")}


def _service_gate(d: str, s: str) -> str | None:
    """Gated by service alone, whatever the target."""
    if (d, s) in GATED_SERVICES or (d == "alarm_control_panel" and s.startswith("alarm_disarm")):
        return f"{d}.{s}"
    if DESTRUCTIVE.search(s):
        return f"{d}.{s} (delete/overwrite)"
    return None


def _private(device: str | None) -> bool:
    from . import room
    return bool(device) and room.is_private(device)


def gate(domain: str, service: str, entities: list[str], states: list[dict] | None = None,
         agent: str = "voice", data: dict | None = None, query=None, private: bool = False) -> str | None:
    """-> reason string when the call needs Damon's approval, else None.
    The service decides first (unlock, disarm, delete ...), then what the call can reach (hagate): the
    garage/a gate, locks and the alarm are gated for every service, target form, group, scene and script."""
    d, s = (domain or "").strip().lower(), (service or "").strip().lower()
    if agent == "main" and ((d, s) in MAIN_UNGATED or (d == "homeassistant" and s.startswith("reload"))):
        return None
    return _service_gate(d, s) or hagate.check(d, s, entities, states, data, query=query, base=_service_gate, voice=agent != "main",
                                                private=private)


# --- log ----------------------------------------------------------------------------------------
def log_path() -> Path:
    p = os.environ.get("OMI_HA_LOG")
    if p:
        return Path(p)
    intake = os.environ.get("OMI_INTAKE_DIR", "/data/intake")
    return Path(intake).parent / "ha-actions.jsonl"


def _remember(od: OrderedDict, k: str, v) -> None:
    od[k] = v
    od.move_to_end(k)
    while len(od) > MAX_IDS:
        od.popitem(last=False)


def is_bob(ctx_id: str | None) -> dict | None:
    with _lock:
        return _bob_ctx.get(ctx_id) if ctx_id else None


def already_logged(ctx_id: str | None) -> bool:
    with _lock:
        return bool(ctx_id) and ctx_id in _logged


def write(rec: dict) -> dict:
    rec = {"ts": round(rec.get("ts") or time.time(), 3), **{k: v for k, v in rec.items() if k != "ts"}}
    cid = rec.get("context_id")
    with _lock:
        if cid:
            if cid in _logged:
                return rec
            _remember(_logged, cid, rec["ts"])
        p = log_path()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a") as f:
                f.write(json.dumps(rec, separators=(",", ":")) + "\n")
        except OSError:
            pass
        _retain_q.append(rec)
    return rec


def load_seen() -> None:
    """On start: reload recent context ids so listener dedupe survives a pod restart."""
    p = log_path()
    try:
        lines = p.read_text().splitlines()[-MAX_IDS:]
    except OSError:
        return
    with _lock:
        for ln in lines:
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if r.get("context_id"):
                _remember(_logged, r["context_id"], r.get("ts", 0))
                if r.get("source") in BOB_SOURCES:
                    _remember(_bob_ctx, r["context_id"], {k: r.get(k) for k in
                                                          ("source", "path", "agent", "turn_id", "device", "session_key")})


def recent(limit: int = 50, source: str | None = None, since: float | None = None) -> list[dict]:
    try:
        lines = log_path().read_text().splitlines()
    except OSError:
        return []
    out = []
    for ln in reversed(lines):
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if since and r.get("ts", 0) < since:
            break
        if source and r.get("source") != source:
            continue
        out.append(r)
        if len(out) >= limit:
            break
    return out


def summary_line(r: dict) -> str:
    who = {"bob_voice_fast": "Voice Bob (fast path)", "bob_voice_agent": "Voice Bob (agent)",
           "bob_main": "Main Bob", "bob_other": "Bob's HA token (unattributed)",
           "ha_user": f"HA user {r.get('user') or r.get('ha_user_id')}",
           "voice_satellite": f"HA voice satellite {r.get('device') or ''}".strip(),
           "ha_voice_automation": "HA voice-triggered automation"}.get(r.get("source"), r.get("source"))
    t = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r.get("ts", 0)))
    what = f"{r.get('domain')}.{r.get('service')}" if r.get("service") else "state change"
    ents = ", ".join(r.get("entities") or []) or "-"
    said = f' after "{r["transcript"]}"' if r.get("transcript") else ""
    return f"[{t}] {who}: {what} on {ents}{said} -> {r.get('result') or r.get('error') or 'ok'}"


def flush_retain() -> int:
    """Best-effort: push queued action lines into Hindsight (bank bob) so main Bob can recall them."""
    from . import memory
    with _lock:
        items, _retain_q[:] = list(_retain_q), []
    # HA device/action events are no longer retained into Hindsight (they were 82% of bank `bob`,
    # 2026-12-09 cleanup). Opt back in with OMI_HA_RETAIN=1; the queue is drained either way.
    if os.environ.get("OMI_HA_RETAIN", "0").strip().lower() not in ("1", "true", "yes", "on"):
        return 0
    if not items or not memory.enabled() or not os.environ.get("HINDSIGHT_API_KEY"):
        return 0
    batch = [{"content": "Home Assistant action log: " + summary_line(r),
              "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r["ts"])),
              "context": "home-assistant-action", "document_id": f"ha-action-{r.get('context_id') or int(r['ts']*1000)}",
              "tags": ["source:home-assistant", f"ha-source:{r.get('source')}", f"ha-path:{r.get('path')}"]}
             for r in items]
    try:
        memory.retain(batch, timeout=10)
        return len(batch)
    except Exception:
        with _lock:
            _retain_q[:0] = items[-200:]
        return 0


# --- HA access ----------------------------------------------------------------------------------
def configured() -> bool:
    return bool(os.environ.get("OMI_HASS_URL") and os.environ.get("OMI_HASS_TOKEN"))


def _live_max() -> float:
    try:
        return float(os.environ.get("OMI_HA_STATES_LIVE_S", "900"))
    except ValueError:
        return 900.0


def states(max_age: float = 20.0) -> list[dict]:
    from . import clips
    st = _states(max_age)
    return [clips.view(s) for s in st] if clips._over_pause else st


def _states(max_age: float) -> list[dict]:
    """All HA states. While the halisten websocket mirror is live (Tier C #5) the cache is kept current
    from state_changed events, so this returns instantly (full resync every OMI_HA_STATES_LIVE_S);
    otherwise it is a plain max_age cache over GET /api/states (max_age=0 -> always fresh)."""
    age = time.time() - _states_cache["t"]
    if _states_cache["states"] and (age < max_age or (_states_cache["live"] and age < _live_max())):
        return _states_cache["states"]
    from .media import _ha
    st = _ha("GET", "/api/states") or []
    with _st_lock:
        _states_cache.update(t=time.time(), states=st)
        _states_idx.clear()
        _states_idx.update({x.get("entity_id"): i for i, x in enumerate(st) if isinstance(x, dict)})
    return st


def set_live(on: bool) -> None:
    """halisten: the state_changed subscription is (dis)connected. Going live forces one resync."""
    with _st_lock:
        if on and not _states_cache["live"]:
            _states_cache["t"] = 0.0
        _states_cache["live"] = bool(on)


def apply_state_event(data: dict) -> None:
    """Patch the cached state list from a state_changed event (no-op until a full fetch happened)."""
    eid, ns = data.get("entity_id"), data.get("new_state")
    if not eid or not _states_cache["states"]:
        return
    with _st_lock:
        st, i = _states_cache["states"], _states_idx.get(eid)
        if ns is None:
            if i is not None:
                st = [x for x in st if x.get("entity_id") != eid]
                _states_cache["states"] = st
                _states_idx.clear()
                _states_idx.update({x.get("entity_id"): j for j, x in enumerate(st)})
        elif i is not None and i < len(st):
            st[i] = ns
        else:
            _states_idx[eid] = len(st)
            st.append(ns)


def state_of(entity_id: str) -> dict | None:
    from . import clips
    return clips.view(_state_of(entity_id))


def _state_of(entity_id: str) -> dict | None:
    """One entity's state: from the live mirror when available, else GET /api/states/<id>."""
    if _states_cache["live"] and _states_cache["states"] and time.time() - _states_cache["t"] < _live_max():
        i = _states_idx.get(entity_id)
        if i is not None and i < len(_states_cache["states"]):
            return _states_cache["states"][i]
    from .media import _ha
    return _ha("GET", f"/api/states/{entity_id}") or None


_ws: dict = {"c": None, "t": 0.0}
_ws_lock = threading.Lock()


def _ws_conn(t: float):
    """Tier C #8: one persistent websocket for Bob's service calls (saves connect+auth per call).
    A socket idle > 30 s gets a 1.5 s ping first so a dead connection is replaced before the call is sent
    (never retry a sent call: a timed-out skip may already have happened)."""
    c = _ws["c"]
    if c is not None and time.time() - _ws["t"] > 25:
        try:
            _ws_ping(c)
        except (hawire.WSError, OSError):
            c.close()
            c = None
    if c is None:
        c = hawire.HAWS(timeout=t).connect()
        _ws.update(c=c, t=time.time())
        if not _ws.get("ka"):
            _ws["ka"] = True
            threading.Thread(target=_ws_keepalive, daemon=True, name="ha-ws-keepalive").start()
    return c


def _ws_keepalive() -> None:
    """Answer HA's heartbeat (it drops a client that doesn't pong within ~55 s) so the socket stays warm."""
    while True:
        time.sleep(20)
        with _ws_lock:
            c = _ws["c"]
            if c is None or time.time() - _ws["t"] < 20:
                continue
            try:
                _ws_ping(c)
                _ws["t"] = time.time()
            except (hawire.WSError, OSError):
                _ws_drop()


def _ws_ping(c) -> None:
    c._id += 1
    mid = c._id
    c.send({"id": mid, "type": "ping"})
    c.sock.settimeout(1.5)
    while True:
        m = c.recv()
        if m.get("id") == mid and m.get("type") == "pong":
            return


def _ws_drop() -> None:
    c, _ws["c"] = _ws["c"], None
    if c is not None:
        c.close()


class NotKnown(Exception):
    """Sent, and no answer: it may have been carried out. Never sent again, whatever the service: a second skip or step up is wrong as well."""


# Home Assistant answers these when they are done: a clip has been played, a script has run
_BLOCKING = {("music_assistant", "play_announcement"), ("music_assistant", "play_media"), ("music_assistant", "transfer_queue"), ("assist_satellite", "announce"),
             ("assist_satellite", "start_conversation"), ("assist_satellite", "ask_question"), ("media_player", "play_media"), ("remote", "send_command"), ("update", "install")}


def _patience(domain: str, service: str, data: dict | None = None) -> float:
    if (domain, service) == ("music_assistant", "play_announcement"):  # answers when it has been said; the clip itself is ready by then
        return env.num("OMI_HASS_SLOW_S", "42") + len(str((data or {}).get("message") or "")) / 9
    if (domain, service) in _BLOCKING or domain in ("tts", "script"):
        return env.num("OMI_HASS_SLOW_S", "42")  # the tool itself waits 50 s, the gateway 60 s
    if (domain, service) == ("media_player", "media_play"):  # the receiver took 5.3, 5.7 and 9.2 s to start from idle (12-24 to 12-26)
        return env.num("OMI_HASS_START_S", "12")
    return env.num("OMI_HASS_TIMEOUT_S", "5")


def _ws_call(domain: str, service: str, data: dict, target: dict | None) -> dict:
    t = env.num("OMI_HASS_TIMEOUT_S", "5")
    wait = _patience(domain, service, data)
    msg = {"type": "call_service", "domain": domain, "service": service, "service_data": data or {}}
    if target:
        msg["target"] = target
    if wait > t or os.environ.get("OMI_HA_WS_PERSIST", "1").strip().lower() in ("0", "false", "no", "off"):
        with hawire.HAWS(timeout=t) as ws:  # a slow one has its own socket: "pause" never waits behind an announcement
            return ws.command(msg, timeout=wait) or {}
    with _ws_lock:
        try:
            c = _ws_conn(t)
            out = c.command(msg, timeout=t) or {}
            _ws["t"] = time.time()
            return out
        except hawire.Refused:
            _ws["t"] = time.time()  # HA answered: the socket is fine
            raise
        except (hawire.WSError, OSError):
            _ws_drop()
            raise


def _rest_call(domain: str, service: str, data: dict, target: dict | None) -> dict:
    """REST fallback; the context id comes from the first changed state (None if nothing changed)."""
    from . import media
    t = dict(target or {})
    if isinstance(t.get("entity_id"), list) and len(t["entity_id"]) == 1:
        t["entity_id"] = t["entity_id"][0]
    wait = _patience(domain, service, data)
    slow = {"timeout": wait} if wait > env.num("OMI_HASS_TIMEOUT_S", "5") else {}
    try:
        out = media._ha("POST", f"/api/services/{domain}/{service}", {**data, **t}, **slow) or []
    except urllib.error.URLError:  # HA's own no (HTTPError), or it was never reached
        raise
    except (OSError, http.client.HTTPException) as e:
        raise NotKnown(f"{type(e).__name__}: {e}") from e
    ctx = next(((x.get("context") or {}) for x in out if isinstance(x, dict) and x.get("context")), {})
    return {"context": ctx, "via": "rest"}


def _default_call(domain: str, service: str, data: dict, target: dict | None) -> dict:
    try:
        return _ws_call(domain, service, data, target)
    except hawire.Refused:
        raise
    except hawire.Unanswered as e:
        raise NotKnown(str(e)) from e
    except (hawire.WSError, OSError):  # no connection, so nothing was sent
        return _rest_call(domain, service, data, target)


def _strings(v) -> list[str]:
    if isinstance(v, dict):
        return [y for k, x in v.items() for y in (str(k), *_strings(x))]
    return [y for x in v for y in _strings(x)] if isinstance(v, (list, tuple)) else [str(v)]


def call(domain: str, service: str, data: dict | None = None, *, entities: list[str] | None = None,
         path: str = "agent", agent: str = "voice", device: str | None = None, turn_id: str | None = None,
         transcript: str | None = None, session_key: str | None = None, caller=None, after: tuple[int, list[str]] | None = None, unsure: bool = False) -> dict:
    """Bob's single HA entry point. -> {ok, gated?, approval?, context_id?, result, error?}. Never raises."""
    data = dict(data or {})
    # normalise exactly like HA does, so the gate judges the ids HA will act on
    domain, service = str(domain).strip().lower(), str(service).strip().lower()
    ents = hagate.listify(entities) + hagate.listify(data.pop("entity_id", None))
    from . import room
    src = bob_source(path, agent)
    base = {"source": src, "path": path, "agent": agent, "user": "bob", "device": device, "turn_id": turn_id,
            "session_key": session_key,
            "transcript": transcript, "domain": domain, "service": service, "entities": ents, "data": data}
    try:
        st = states() if hagate.needs_states(domain) or agent != "main" and domain not in hagate.NO_PRINTER else None
    except Exception:
        st = None
    if agent != "main" or path == "fast":
        from . import offvoice
        if hits := offvoice.reached(domain, service, ents, st, data):
            write({**base, "result": "refused: off by voice", "off_voice": hits})
            return {"ok": False, "off_voice": True, "error": offvoice.refusal(hits)}
    from . import garage
    door = garage.allowed(domain, service, ents, data, agent, device, unsure)
    g = None if door else gate(domain, service, ents, st, agent=agent if path != "fast" else "voice", data=data,
                                private=_private(device))
    if not g and unsure and agent != "main" and domain == "cover" and service != "stop_cover" and garage.doors() & set(ents):
        g = "garage door, voice not recognised"  # closing it passes the gate otherwise
    mine = room.one_brain(device) and room.is_private(device)
    if not g and not door and agent != "main" and (device == "shared" or room.is_room(device) and not mine):
        g = room.ha_gate(domain, service, ents, data)
    if not g:
        from . import mode, spoken
        said = _strings(data)
        # the companion app reads a notification aloud when its message is TTS
        speaks = domain in ("tts", "assist_satellite") or domain == "notify" and any(x.strip().upper() == "TTS" for x in said)
        why = (spoken.WAKES if speaks and any(map(spoken.wakes, said)) else None) if agent == "main" else (spoken.AS_MEDIA if any(map(spoken.tts_media, said)) else
               spoken.REFUSED if (speaks or domain == "script") and any(map(spoken.secret, said)) else  # a script may say its inputs
               spoken.WAKES if (speaks or domain == "script") and any(map(spoken.wakes, said)) else
               "NOT SPOKEN: silent mode is on. Answer in text." if speaks and not mode.speech_allowed() else None)
        if why:
            write({**base, "data": {}, "result": "refused: not spoken"})
            return {"ok": False, "error": why}
    if g:
        msg = f"APPROVAL NEEDED: {g} for {', '.join(ents) or 'no entity'}. Bob does not run this without Damon's explicit OK."
        if unsure and garage.doors() & set(ents):
            msg = garage.NOT_HIS + msg
        write({**base, "result": "refused: approval needed", "gated": g, **({"unsure_voice": True} if unsure else {})})
        return {"ok": False, "gated": True, "approval": msg}
    if not configured():
        return {"ok": False, "error": "no HA config"}
    if path != "fast" and agent != "main":
        from . import media
        if why := media.agent_volume(domain, service, ents, data, device):
            write({**base, "result": "refused: volume"})
            return {"ok": False, "error": why}
    if path != "fast" and domain in ("media_player", "music_assistant"):
        from . import musicmove
        musicmove.heard(service)

    number = 0

    def send():
        if domain != "media_player":
            return _send(base, domain, service, data, ents, caller, src)
        from . import duck, maqueues, media
        duck.on_volume_call(ents, service, data, before=True, device=device)
        r = _send(base, domain, service, data, ents, caller or maqueues.instead(ents, service, state_of), src)  # his phone, when Home Assistant doesn't show it
        if r.get("ok") and service in ("media_pause", "media_stop"):
            clips.stopped(ents, number)
        if r.get("ok") or r.get("unknown"):
            duck.on_volume_call(ents, service, data, before=False)
            media.on_call(ents, service)
            duck.on_change(ents, service)
            if service == "volume_set" and path != "fast":
                from . import musicmove
                for e in ents:
                    musicmove.new_level(e, data.get("volume_level"))
        return r

    from . import clips
    if domain in ("media_player", "music_assistant"):
        if clips.is_clip(domain, service, data):
            mine = clips.begin(ents, data, after)
            if mine is None:
                write({**base, "result": "not sent: another command came after the pause"})
                return {"ok": False, "replaced": True, "error": "not sent: another command came after the pause"}
            r = {}
            try:
                r = send()
            finally:
                clips.end(mine, bool(r.get("unknown")), str(data.get("message") or ""))
            return r
        held = clips.arrive(ents, service)
        number = clips.number(ents)
        if held:
            how = clips.wait(held, None if path == "fast" else env.num("OMI_CLIP_TOOL_WAIT_S", "7"))  # a tool gives up after 10 s
            if how == "waiting":
                def later():
                    try:
                        if clips.wait(held) == "free":
                            send()
                        else:
                            write({**base, "result": "not sent: replaced by a later command"})
                    finally:
                        clips.done(held)
                threading.Thread(target=later, daemon=True, name="after-the-clip").start()
                write({**base, "result": "waits for the end of an answer"})
                return {"ok": False, "waiting": True, "error": WAITS}
            if how == "free":
                try:
                    return send()
                finally:
                    clips.done(held)
            clips.done(held)
            if how == "replaced":
                write({**base, "result": "not sent: replaced by a later command"})
                return {"ok": False, "replaced": True, "error": "NOT SENT: another command for this player came after it."}
    if door:
        r = garage.move(service, ents[0], send)
        write({**base, "result": "door: " + r["message"], "door": r.get("door")})
        return r
    return send()


def _send(base: dict, domain: str, service: str, data: dict, ents: list[str], caller, src: str) -> dict:
    path, agent, turn_id, device, session_key = (base[k] for k in ("path", "agent", "turn_id", "device", "session_key"))
    try:
        ctx = (caller or _default_call)(domain, service, data, {"entity_id": ents} if ents else None)
        c = (ctx.get("context") or {}) if isinstance(ctx, dict) else {}
        cid = c.get("id")
        if cid:
            with _lock:
                _remember(_bob_ctx, cid, {"source": src, "path": path, "agent": agent, "turn_id": turn_id,
                                          "device": device, "session_key": session_key})
        if not _states_cache["live"]:
            _states_cache["t"] = 0.0  # live mirror: state_changed events patch the cache instead
        resp = ctx.get("response") if isinstance(ctx, dict) else None
        write({**base, "result": "ok", "context_id": cid, "parent_id": c.get("parent_id"), "ha_user_id": c.get("user_id")})
        return {"ok": True, "context_id": cid, "result": "ok", **({"response": resp} if resp is not None else {})}
    except NotKnown as e:
        write({**base, "result": "sent, result unknown", "error": str(e)[:200]})
        return {"ok": False, "sent": True, "unknown": True, "error": SENT}
    except Exception as e:
        err = f"{type(e).__name__}: {e}"[:200]
        write({**base, "result": "error", "error": err})
        return {"ok": False, "error": err}


WAITS = "WAITING: Bob is still speaking on this player, and it ignores commands until he is done. It is sent right after that. Don't send it again, and don't say it is done."
SENT = "SENT, RESULT UNKNOWN: Home Assistant got it and has not answered yet, so it was probably carried out. Don't send it again and don't say it failed; look at the state first."


_meta_cache: dict = {"t": 0.0, "meta": {}}


def _fetch_meta() -> dict:
    """Entity registry aliases + area name per entity (entity area, else its device's area)."""
    t = env.num("OMI_HASS_TIMEOUT_S", "5")
    with hawire.HAWS(timeout=t) as ws:
        ents = ws.command({"type": "config/entity_registry/list"}, timeout=t) or []
        devs = {d["id"]: d for d in (ws.command({"type": "config/device_registry/list"}, timeout=t) or [])}
        areas = {a["area_id"]: a.get("name") or a["area_id"]
                 for a in (ws.command({"type": "config/area_registry/list"}, timeout=t) or [])}
        ids = [e["entity_id"] for e in ents if e.get("entity_id", "").split(".")[0] in META_DOMAINS]
        full: dict = {}
        for i in range(0, len(ids), 300):
            full.update(ws.command({"type": "config/entity_registry/get_entries", "entity_ids": ids[i:i + 300]},
                                   timeout=t) or {})
    out = {}
    for e in ents:
        eid = e.get("entity_id", "")
        f = full.get(eid) or {}
        dev = devs.get(e.get("device_id") or "") or {}
        area_id = e.get("area_id") or dev.get("area_id")
        al = [a for a in (f.get("aliases") or []) if isinstance(a, str) and a.strip()]
        out[eid] = {"aliases": al, "area": areas.get(area_id) if area_id else None, "name": e.get("name"), "model": dev.get("model")}
    return out


META_DOMAINS = ("light", "switch", "media_player", "climate", "scene", "cover", "fan", "remote")


def meta(max_age: float = 600.0) -> dict:
    """{entity_id: {aliases, area, name}}; cached; {} when HA's registry isn't reachable (never raises)."""
    if time.time() - _meta_cache["t"] < max_age and _meta_cache["meta"]:
        return _meta_cache["meta"]
    if not configured():
        return {}
    try:
        m = _fetch_meta()
    except Exception:
        _meta_cache["t"] = time.time() - max_age + 60  # retry in a minute
        return _meta_cache["meta"]
    _meta_cache.update(t=time.time(), meta=m)
    return m


def annotate(st: list[dict], m: dict | None = None) -> list[dict]:
    """States + `_aliases`/`_area` from the registry (entries that already carry them are kept)."""
    m = meta() if m is None else m
    if not m:
        return st
    out = []
    for s in st:
        x = m.get(s.get("entity_id", ""))
        if x and "_aliases" not in s:
            names = list(x.get("aliases") or []) + ([x["name"]] if x.get("name") else [])
            s = {**s, "_aliases": names, "_area": x.get("area")}
        out.append(s)
    return out


def _norm(s) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(s or "").lower().replace("'", "")))


def _names(s: dict) -> list[str]:
    """Normalised friendly name + registry aliases/name for one state."""
    return [n for n in [_norm((s.get("attributes") or {}).get("friendly_name"))] + [_norm(a) for a in s.get("_aliases") or []] if n]


def search(q: str, domain: str | None = None, limit: int = 15) -> list[dict]:
    """Alias/area-aware entity search. Best first: exact alias/name match, then available entities;
    unavailable ones sort last (and are labelled) so the agent never picks a dead duplicate."""
    words = [w for w in re.findall(r"[a-z0-9]+", (q or "").lower()) if w not in STOP or w == "room"]
    phrase = _norm(q)
    out = []
    for s in annotate(states()):
        eid = s.get("entity_id", "")
        if domain and not eid.startswith(domain + "."):
            continue
        name = (s.get("attributes") or {}).get("friendly_name", "")
        names = _names(s)
        hay = " ".join([eid.replace("_", " ").lower(), name.lower(), " ".join(names), _norm(s.get("_area"))])
        if not all(w in hay for w in words):
            continue
        score = 0
        if phrase and phrase in names:
            score += 100
        elif phrase and any(phrase in n for n in names):
            score += 30
        st = s.get("state")
        if st in ("unavailable", "unknown") or st is None:
            score -= 200
        r = {"entity_id": eid, "name": name, "state": st}
        if eid.startswith("media_player."):
            from . import duck
            from .media import shown, steps
            a, on = s.get("attributes") or {}, duck.volume_of(eid)
            if on != eid:
                r["volume_is_set_on"] = on  # the receiver it plays on
            elif (v := duck.real_level(s)) is not None:  # else the agent has no way to know it, and goes up blindly
                r.update(volume_level=v, volume_steps=steps(eid))
                if steps(eid) != 100:
                    r["volume_note"] = (f"its display says {shown(eid, v)} of {steps(eid)}. A number he names without \"percent\" is on that display: "
                                        f"40 = volume_level {40 / steps(eid):g}, by 10 = {10 / steps(eid):g}. One volume_set call, never a row of volume_up")
            if "is_volume_muted" in a:
                r["muted"] = a["is_volume_muted"]
        if s.get("_aliases"):
            r["aliases"] = s["_aliases"]
        if s.get("_area"):
            r["area"] = s["_area"]
        out.append((score, len(out), r))
    out.sort(key=lambda x: (-x[0], x[1]))
    return [r for _, _, r in out[:limit]]


ON_STATES = {"on", "open", "playing", "heat", "cool", "heat_cool", "auto"}


def state_holds(service: str, entities: list[str], states: list[dict], data: dict | None = None) -> str | None:
    """-> 'already off' style reason when every target already holds the requested state, else None."""
    if not entities:
        return None
    by = {s.get("entity_id"): s for s in states or []}
    want = {"turn_off": "off", "turn_on": "on", "close_cover": "closed", "open_cover": "open",
            "media_pause": "paused", "media_play": "playing", "media_stop": "idle"}.get(service)
    data = data or {}
    for e in entities:
        s = by.get(e)
        if not s:
            return None
        st, a = s.get("state"), s.get("attributes") or {}
        if service == "turn_on" and "brightness_pct" in data:
            b = a.get("brightness")
            if st != "on" or b is None or abs(round(b / 2.55) - int(data["brightness_pct"])) > 2:
                return None
            continue
        if service == "set_temperature":
            if a.get("temperature") != data.get("temperature"):
                return None
            continue
        if service == "set_cover_position":
            if a.get("current_position") != data.get("position"):
                return None
            continue
        if want is None or st != want:
            return None
    return {"turn_off": "already off", "turn_on": "already on", "close_cover": "already closed",
            "open_cover": "already open", "set_temperature": "already set", "set_cover_position": "already there",
            "media_pause": "already paused", "media_play": "already playing"}.get(service, "already done")


# --- fast path ----------------------------------------------------------------------------------
STOP = {"the", "a", "an", "my", "please", "bob", "hey", "in", "on", "of", "to", "light", "lights", "lamp", "lamps",
        "switch", "all", "room", "and", "turn", "set", "can", "you", "could", "would", "up", "down", "off", "it"}
FAST_DOMAINS = ("light", "switch", "climate", "scene", "cover")
_WORDNUM = {"ten": 10, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
            "eighty": 80, "ninety": 90, "hundred": 100, "half": 50}


def _num(s: str) -> int | None:
    s = s.strip().lower()
    if s.isdigit():
        return int(s)
    return _WORDNUM.get(s)


def _clean(text: str) -> str:
    t = (text or "").lower()
    t = re.sub(r"^\s*(hey|hi|ok|okay)?[\s,]*bob[\s,.!:]*", "", t)
    t = re.sub(r"[^\w\s%]", " ", t)
    t = re.sub(r"\b(please|can you|could you|would you|for me|now|thanks|thank you)\b", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    # 'go ahead and turn ...' / 'i want(ed) you to turn ...' / ASR doubling 'turn turn off' / 'turn out the light'
    t = re.sub(r"^(?:(?:go ahead and|i want(?:ed)? you to|i need you to|just) )+", "", t)
    t = re.sub(r"^(turn|switch)(?: \1)+\b", r"\1", t)
    t = re.sub(r"^turn out\b", "turn off", t)
    return t


def classify(text: str) -> dict | None:
    """Direct home-control command -> {action, target, value?}; None when it isn't one (agent handles it)."""
    t = _clean(text)
    if not t or len(t.split()) > 12 or re.search(r"\b(if|when|until|after|before|every|tomorrow|tonight|minutes?|hours?|why|what|how|is|are)\b", t):
        return None
    m = re.match(r"^(?:turn|switch|flip|put) (on|off) (?:the )?(.+)$", t) or re.match(r"^(?:turn|switch|flip|put) (?:the )?(.+?) (on|off)$", t)
    if m:
        a, b = m.groups()
        on, tgt = (a, b) if a in ("on", "off") else (b, a)
        parts = [p.strip() for p in re.split(r"\s+and\s+(?:the\s+)?|\s*,\s*", tgt) if p.strip()]
        if len(parts) > 1:
            return {"action": f"turn_{on}", "target": tgt, "targets": parts}
        return {"action": f"turn_{on}", "target": tgt}
    m = re.match(r"^(?:set|dim|brighten|put) (?:the )?(.+?) (?:to|at) (\w+) ?(?:%|percent)?$", t)
    if m and re.search(r"\b(light|lights|lamp|lamps)\b", m.group(1)) and _num(m.group(2)) is not None:
        return {"action": "brightness", "target": m.group(1), "value": _num(m.group(2))}
    m = re.match(r"^(?:set )?(?:the )?(?:thermostat|heat|heating|ac|temperature|temp)(?: (?:in|for) (?:the )?(.+?))? to (\d+)(?: degrees)?$", t) \
        or re.match(r"^set (?:the )?(.+?) (?:thermostat|temperature|temp) to (\d+)(?: degrees)?$", t)
    if m:
        return {"action": "temperature", "target": m.group(1) or "", "value": int(m.group(2))}
    m = re.match(r"^(?:activate|turn on|start|run|set) (?:the )?(.+?) scene$", t) or re.match(r"^(?:activate|run) (?:scene )?(?:the )?(.+)$", t)
    if m:
        return {"action": "scene", "target": m.group(1)}
    m = re.match(r"^(?:set|open|close|put) (?:the )?(.+?(?:blinds?|shades?|curtains?|covers?)) (?:to )?(\w+) ?(?:%|percent)?(?: open)?$", t)
    if m and _num(m.group(2)) is not None:
        return {"action": "cover_position", "target": m.group(1), "value": _num(m.group(2))}
    m = re.match(r"^(open|close) (?:the )?(.+?(?:blinds?|shades?|curtains?))$", t)
    if m:
        return {"action": "cover_position", "target": m.group(2), "value": 100 if m.group(1) == "open" else 0}
    return None


def _domains_for(cmd: dict) -> tuple[str, ...]:
    return {"brightness": ("light",), "temperature": ("climate",), "scene": ("scene",),
            "cover_position": ("cover",)}.get(cmd["action"], ("light", "switch", "media_player"))


def _fz_names(s: dict) -> list[str]:
    a = s.get("attributes") or {}
    out = [s["entity_id"].split(".", 1)[1].replace("_", " "), str(a.get("friendly_name", ""))]
    out += [str(x) for x in s.get("_aliases") or []]
    return [n for n in {" ".join(re.findall(r"[a-z0-9]+", n.lower().replace("'", ""))) for n in out} if n]


def fuzzy_resolve(phrase: str, cands: list[dict], cmd: dict) -> tuple[list[str] | None, str | None]:
    """Mis-heard names ('duck hot' -> 'duck hut'): difflib similarity of the spoken phrase against every
    candidate's names (with and without the domain word). Strong + clear winner (>= OMI_HA_FUZZY_STRONG,
    0.8, and >= 0.08 ahead of the next entity) acts; a weaker best guess (>= 0.6) falls back to the agent
    with a 'confirm' reason so Bob asks first. Never fuzzy-picks garage/gate/lock entities."""
    import difflib
    if os.environ.get("OMI_HA_FUZZY", "1") in ("0", "false", "no") or not phrase or len(phrase) < 4:
        return None, None
    strong = float(os.environ.get("OMI_HA_FUZZY_STRONG", "0.8"))
    dw = re.compile(r"\b(lights?|lamps?|switch(?:es)?|fan|thermostat|scene|blinds?|shades?)\b")
    p2 = re.sub(r"\s+", " ", dw.sub(" ", phrase)).strip() or phrase
    scored = []
    for s in cands:
        if GARAGE.search(s["entity_id"]) or s["entity_id"].startswith(("lock.", "alarm_control_panel.")):
            continue
        best = 0.0
        for n in _fz_names(s):
            n2 = re.sub(r"\s+", " ", dw.sub(" ", n)).strip() or n
            best = max(best, difflib.SequenceMatcher(None, phrase, n).ratio(),
                       difflib.SequenceMatcher(None, p2, n2).ratio())
        scored.append((best, s["entity_id"]))
    scored.sort(reverse=True)
    if not scored or scored[0][0] < 0.6:
        return None, None
    top, eid = scored[0]
    nxt = scored[1][0] if len(scored) > 1 else 0.0
    if top >= strong and top - nxt >= 0.08:
        return [eid], None
    return None, f"weak match '{phrase}' ~ {eid} ({top:.2f}); confirm with Damon before acting"


_LAMP = re.compile(r"\b(?:lights?|lamps?|lighting|lanterns?|bulbs?|led)\b")
_THING = re.compile(r"\b(?:plugs?|outlets?|sockets?|pumps?|heaters?|heat|timer|hose|fans?)\b")


def _no_lamp(s: dict) -> bool:
    names = " | ".join(_names(s)) or _norm(s["entity_id"].split(".", 1)[1].replace("_", " "))
    return not s["entity_id"].startswith("light.") and bool(_THING.search(names)) and not _LAMP.search(names)


def resolve(cmd: dict, st: list[dict]) -> tuple[list[str] | None, str | None]:
    """-> (entities, None) or (None, fallback_reason). Exact unambiguous name match only."""
    doms = _domains_for(cmd)
    raw = cmd.get("target") or ""
    words = [w for w in re.findall(r"[a-z0-9]+", raw.lower()) if w not in STOP]
    words = [w[:-1] if w.endswith("s") and len(w) > 3 and w not in ("blinds", "shades", "curtains") else w for w in words]
    cands = [s for s in st if s.get("entity_id", "").split(".")[0] in doms and s.get("state") != "unavailable"]
    if cmd["action"] == "temperature" and not words:
        return ([cands[0]["entity_id"]], None) if len(cands) == 1 else (None, f"ambiguous thermostat ({len(cands)})")
    if not words:
        return None, "no target"
    # 1) exact name match ("office lights" -> light.office_lights). Lights beat switches with the same
    #    name (HA often exposes a relay as both); an object id equal to the phrase beats "_2" copies.
    #    What he said to the letter comes first, then the same without "all" / "all the", then one more or less "s":
    #    "garden lights" is the group of that name, not the single "Garden Light".
    phrase = " ".join(w for w in re.findall(r"[a-z0-9]+", raw.lower().replace("'", "")) if w not in ("the", "my", "a"))
    less = re.sub(r"^all (?:of )?(?=\w)", "", phrase)
    if re.search(r"\b(?:lights?|lamps?)\b", phrase):  # a plug, a pump or a timer is no lamp, unless its own name says so
        cands = [s for s in cands if not _no_lamp(s)]

    def nm(s):
        return _norm((s.get("attributes") or {}).get("friendly_name"))

    def oid(s):
        return s["entity_id"].split(".", 1)[1].replace("_", " ")
    for want in ({phrase}, {less}, {less + "s", *([] if less != phrase else [re.sub(r"s$", "", phrase)])}):  # "all the driveway lights" isn't one "Driveway Light"
        # an HA entity alias / registry name equal to the phrase wins outright ("media room receiver" ->
        # the Yamaha, never an offline Onkyo copy). Only available entities are candidates.
        al = [s for s in cands if any(_norm(a) in want for a in s.get("_aliases") or [])]
        if len(al) == 1:
            return [al[0]["entity_id"]], None
        for dom in doms:
            ex = [s for s in cands if s["entity_id"].startswith(dom + ".") and (nm(s) in want or oid(s) in want)]
            if ex:
                return [next((s for s in ex if oid(s) in want), ex[0])["entity_id"]], None
    phrase = less

    def hay(s):
        n = str((s.get("attributes") or {}).get("friendly_name", "")).lower()
        extra = " ".join(_names(s)[1:] + [_norm(s.get("_area"))])
        return re.sub(r"[^a-z0-9 ]", " ", f"{s['entity_id'].split('.', 1)[1].replace('_', ' ')} {n} {extra}")
    ws = [w.rstrip("s") for w in words]
    hits = [s for s in cands if all(re.search(rf"\b{re.escape(w)}", hay(s)) for w in ws)]
    from . import offvoice
    if hits and not re.search(r"\b(?:pumps?|heaters?|emergency|aux\w*)\b", phrase):  # "the thermostat" isn't its emergency heat, though no other switch has that word
        hits = [s for s in hits if not offvoice.is_off(s["entity_id"], s)]
        if not hits:
            return None, f"no entity for '{raw}'"  # and nothing that merely sounds like it
    if not hits:
        fz, why = fuzzy_resolve(phrase, cands, cmd)
        if fz:
            return fz, None
        return None, why or f"no entity for '{raw}'"
    # an area/group phrase ("kitchen lights") may legitimately hit several lights: allow up to 6 lights
    if len(hits) == 1:
        return [hits[0]["entity_id"]], None
    lights = [s for s in hits if s["entity_id"].startswith("light.")]
    if cmd["action"] in ("turn_on", "turn_off", "brightness") and len(lights) == len(hits) <= 6:
        return [s["entity_id"] for s in lights], None
    return None, f"ambiguous '{raw}' ({len(hits)} matches)"


def _name(eid: str, st: list[dict]) -> str:
    for s in st:
        if s.get("entity_id") == eid:
            return str((s.get("attributes") or {}).get("friendly_name") or eid.split(".", 1)[1].replace("_", " "))
    return eid.split(".", 1)[1].replace("_", " ")


def plan(cmd: dict, ents: list[str], st: list[dict]) -> tuple[str, str, dict, str]:
    """-> (domain, service, data, spoken)."""
    nm = _name(ents[0], st) if len(ents) == 1 else (cmd.get("target") or "those").strip()
    a = cmd["action"]
    if a in ("turn_on", "turn_off"):
        doms = {e.split(".")[0] for e in ents}
        dom = doms.pop() if len(doms) == 1 else "homeassistant"
        return dom, a, {}, f"{nm} {a.split('_')[1]}."
    if a == "brightness":
        v = max(0, min(100, int(cmd["value"])))
        return ("light", "turn_off", {}, f"{nm} off.") if v == 0 else ("light", "turn_on", {"brightness_pct": v}, f"{nm} at {v} percent.")
    if a == "temperature":
        return "climate", "set_temperature", {"temperature": cmd["value"]}, f"{nm} set to {cmd['value']}."
    if a == "scene":
        return "scene", "turn_on", {}, f"{nm} on."
    v = max(0, min(100, int(cmd["value"])))
    return "cover", "set_cover_position", {"position": v}, f"{nm} at {v} percent." if v not in (0, 100) else f"{nm} {'open' if v else 'closed'}."


def fast(cmd: dict, *, device: str | None, turn_id: str | None, transcript: str | None, caller=None,
         st: list[dict] | None = None, source_event: dict | None = None) -> dict:
    """-> {handled: True, ok, spoken, ...} or {handled: False, fallback_reason}. Never raises."""
    if not configured() and st is None:
        return {"handled": False, "fallback_reason": "no HA config"}
    try:
        st = st if st is not None else states()
    except Exception as e:
        return {"handled": False, "fallback_reason": f"states: {type(e).__name__}"}
    from . import garage
    hidden = garage.doors()  # its answer must be the real door state, so only the tool that watches it may move it
    from . import room
    # "turn off the K2 light" from his own devices means that light; "the loft lights" are the lamps, and a printer's controls are never quick
    own = bool(device) and room.is_private(device) and any(hagate.PRINTER.search(t or "") for t in cmd.get("targets") or [cmd.get("target")])
    st = [s for s in st if (e := str(s.get("entity_id"))) not in hidden and (own and e.startswith("light.") or not hagate.is_printer(e, s))]
    st = annotate(st)
    if cmd.get("targets"):
        return _fast_multi(cmd, device=device, turn_id=turn_id, transcript=transcript, caller=caller, st=st,
                           source_event=source_event)
    from . import offvoice
    who = dict(device=device, turn_id=turn_id, transcript=transcript)
    if cmd["action"] in ("turn_on", "turn_off") and offvoice.named(cmd.get("target") or ""):
        return _off_voice(f"homeassistant.{cmd['action']}", [], who)
    ents, why = resolve(cmd, st)
    if not ents:
        return {"handled": False, "fallback_reason": why}
    dom, svc, data, spoken = plan(cmd, ents, st)
    if any(offvoice.is_off(e, s) for s in st if (e := s.get("entity_id")) in ents):  # said at once, also when it is off already
        return _off_voice(f"{dom}.{svc}", ents, who)
    if gate(dom, svc, ents, st, private=_private(device)):
        return {"handled": False, "fallback_reason": "gated"}
    from . import ledger
    done = state_holds(svc, ents, st, data)
    if done:
        ledger.already_done(source_event, f"{done}: {dom}.{svc} {','.join(ents)}")
        nm = _name(ents[0], st) if len(ents) == 1 else (cmd.get("target") or "those").strip()
        return {"handled": True, "ok": True, "already": done, "spoken": f"{nm} is {done}.",
                "service": f"{dom}.{svc}", "entities": ents, "data": data}
    r = call(dom, svc, data, entities=ents, path="fast", device=device, turn_id=turn_id,
             transcript=transcript, caller=caller)
    if not r.get("ok"):
        from . import late
        want = {"turn_on": "on", "turn_off": "off"}.get(svc)
        there = lambda: bool(want) and all((state_of(e) or {}).get("state") == want for e in ents)  # noqa: E731
        return {"handled": True, "ok": False, "error": r.get("error"),
                "spoken": late.line("I sent that, but Home Assistant hasn't answered yet.", there, spoken) if r.get("unknown") else "Couldn't reach Home Assistant.",
                "service": f"{dom}.{svc}", "entities": ents}
    return {"handled": True, "ok": True, "spoken": spoken, "service": f"{dom}.{svc}", "entities": ents,
            "data": data, "context_id": r.get("context_id")}


def _off_voice(service: str, ents: list[str], who: dict) -> dict:
    from . import offvoice
    domain, svc = service.split(".")
    write({"source": "bob_voice_fast", "path": "fast", "agent": "voice", "user": "bob", **who, "domain": domain, "service": svc, "entities": ents,
           "data": {}, "result": "refused: off by voice", "off_voice": ents})
    return {"handled": True, "ok": False, "off_voice": True, "error": "off by voice", "spoken": offvoice.LINE, "service": service, "entities": ents}


def _areas(st: list[dict]) -> list[str]:
    return sorted({_norm(s.get("_area")) for s in st if s.get("_area")} | {"media room", "loft"}, key=len, reverse=True)


def split_targets(cmd: dict, st: list[dict]) -> list[str]:
    """'the media room tv and the receiver' -> ['media room tv', 'media room receiver']: a later part
    without a room inherits the room named by an earlier part."""
    areas, cur, out = _areas(st), None, []
    for p in cmd.get("targets") or [cmd.get("target") or ""]:
        n = _norm(re.sub(r"^(the|my)\s+", "", p.strip()))
        a = next((x for x in areas if re.search(rf"\b{re.escape(x)}\b", n)), None)
        if a:
            cur = a
        elif cur:
            n = f"{cur} {n}"
        out.append(n)
    return out


def resolve_all(cmd: dict, st: list[dict]) -> tuple[list[tuple[str, list[str]]] | None, str | None]:
    res = []
    for t in split_targets(cmd, st):
        ents, why = resolve({**cmd, "target": t, "targets": None}, st)
        if not ents:
            return None, why
        res.append((t, ents))
    return res, None


def _fast_multi(cmd: dict, *, device, turn_id, transcript, caller, st, source_event) -> dict:
    res, why = resolve_all(cmd, st)
    if not res:
        return {"handled": False, "fallback_reason": why}
    ents = [e for _, es in res for e in es]
    from . import offvoice
    off = [e for e in ents if offvoice.is_off(e, next((s for s in st if s.get("entity_id") == e), None))]
    if off:  # "the aquarium lights and the pump": the lights, and one line about the pump
        no = _off_voice(f"homeassistant.{cmd['action']}", off, dict(device=device, turn_id=turn_id, transcript=transcript))
        rest = [t for t, es in res if not set(es) & set(off)]
        if not rest:
            return no
        r = _fast_multi({**cmd, "targets": rest}, device=device, turn_id=turn_id, transcript=transcript, caller=caller, st=st, source_event=source_event)
        return {**r, "spoken": f"{r['spoken']} The other one is off by voice. It works in the app."} if r.get("handled") else r
    for e in ents:
        if gate(e.split(".")[0], cmd["action"], [e], st, private=_private(device)):
            return {"handled": False, "fallback_reason": "gated"}
    svc = cmd["action"]
    todo = [e for e in ents if not state_holds(svc, [e], st)]
    word = svc.split("_")[1]
    names = " and ".join(_name(es[0], st) if len(es) == 1 else t for t, es in res)
    if not todo:
        return {"handled": True, "ok": True, "already": f"already {word}", "spoken": f"{names} already {word}.",
                "service": f"homeassistant.{svc}", "entities": ents}
    by_dom: dict = {}
    for e in todo:
        by_dom.setdefault(e.split(".")[0], []).append(e)
    ok, ctx = True, None
    for dom, es in by_dom.items():
        r = call(dom, svc, {}, entities=es, path="fast", device=device, turn_id=turn_id, transcript=transcript,
                 caller=caller)
        ok = ok and bool(r.get("ok"))
        ctx = ctx or r.get("context_id")
    if not ok:
        return {"handled": True, "ok": False, "spoken": "Couldn't reach Home Assistant.",
                "service": f"homeassistant.{svc}", "entities": ents}
    return {"handled": True, "ok": True, "spoken": f"{names} {word}.", "service": f"homeassistant.{svc}",
            "entities": ents, "context_id": ctx}


def dry_run(text: str, st: list[dict] | None = None) -> dict:
    """Resolve-only: what a voice command would do, without calling HA services."""
    from . import musicmove
    mm = musicmove.classify(text)
    if mm:
        return {"kind": "music_move", "cmd": mm, "plan": musicmove.plan(mm, dry=True)}
    cmd = classify(text)
    if not cmd:
        return {"kind": None}
    st = annotate(st if st is not None else states())
    if cmd.get("targets"):
        res, why = resolve_all(cmd, st)
        return {"kind": "ha", "cmd": cmd, "resolved": [{"target": t, "entities": e} for t, e in res or []],
                "fallback_reason": why}
    ents, why = resolve(cmd, st)
    return {"kind": "ha", "cmd": cmd, "entities": ents, "fallback_reason": why,
            "plan": list(plan(cmd, ents, st)) if ents else None}


def reset() -> None:  # tests
    with _lock:
        _bob_ctx.clear()
        _logged.clear()
        _retain_q.clear()
    _ws_drop()
    _states_cache.update(t=0.0, states=[], live=False)
    _states_idx.clear()
    _meta_cache.update(t=0.0, meta={})


def enabled() -> bool:
    return os.environ.get("OMI_HA_FASTPATH", "1").lower() in ("1", "true", "yes", "on")
