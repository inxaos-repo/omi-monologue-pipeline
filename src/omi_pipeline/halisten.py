"""HA event-bus listener for the action log (non-Bob actions + safety net for Bob's own).

Subscribes over the HA websocket to call_service, automation_triggered and assist_satellite state
changes, and writes one haact action-log line per user-visible service call:
  - context id registered by haact.call            -> skipped (Bob already logged it as bob_voice_fast/bob_voice_agent/bob_main)
  - context user_id == Bob's token user           -> source=bob_other (something else used Bob's token)
  - context user_id == another HA user            -> source=ha_user, path=ha_direct (UI, app, Assist in app)
  - no user, parent is a sentence/conversation-triggered automation -> source=ha_voice_automation
  - no user, an assist_satellite was active in the last OMI_HA_SAT_WINDOW_S -> source=voice_satellite
  - anything else (automations, scripts, integrations) -> not logged
Off with OMI_HA_LISTEN=0. Reconnects with backoff; never raises into the process.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from collections import OrderedDict

from . import duck, haact, hawire, ledger, media, room

IGNORE_DOMAINS = {"system_log", "logbook", "persistent_notification", "recorder", "frontend", "browser_mod"}
_status = {"connected": False, "events": 0, "logged": 0, "errors": 0, "last_error": None, "token_user": None}


def log(m: str) -> None:
    print(f"[halisten] {m}", file=sys.stderr, flush=True)


def enabled() -> bool:
    return os.environ.get("OMI_HA_LISTEN", "1").lower() in ("1", "true", "yes", "on") and haact.configured()


def status() -> dict:
    return dict(_status)


def on_state(data: dict) -> None:
    for f in (haact.apply_state_event, media.on_state, room.on_satellite, duck.on_level):
        try:
            f(data)
        except Exception as e:  # noqa: BLE001 - never stop listening
            log(f"{f.__name__}: {type(e).__name__}: {e}")


class Classifier:
    def __init__(self, token_user: str | None = None, users: dict | None = None, window: float | None = None):
        self.token_user = token_user
        self.users = users or {}
        self.window = float(os.environ.get("OMI_HA_SAT_WINDOW_S", "10")) if window is None else window
        self.voice_auto: "OrderedDict[str, float]" = OrderedDict()
        self.other_auto: "OrderedDict[str, float]" = OrderedDict()  # runs of automations that nobody asked for by voice
        self.sat_active: dict[str, float] = {}

    def on_event(self, ev: dict, now: float | None = None) -> dict | None:
        now = time.time() if now is None else now
        et, data, ctx = ev.get("event_type"), ev.get("data") or {}, ev.get("context") or {}
        if et == "automation_triggered":
            src = str(data.get("source") or "").lower()
            if "sentence" in src or "conversation" in src or "assist" in src:
                for k in (ctx.get("id"), ctx.get("parent_id")):
                    if k:
                        self.voice_auto[k] = now
                while len(self.voice_auto) > 500:
                    self.voice_auto.popitem(last=False)
            elif ctx.get("id"):
                self.other_auto[ctx["id"]] = now
                while len(self.other_auto) > 500:
                    self.other_auto.popitem(last=False)
            return None
        if et == "state_changed":
            eid = data.get("entity_id", "")
            if eid.startswith("assist_satellite."):
                ns = (data.get("new_state") or {}).get("state")
                if ns in ("listening", "processing", "responding"):
                    self.sat_active[eid] = now
            return None
        if et != "call_service":
            return None
        dom, svc = data.get("domain"), data.get("service")
        if dom in IGNORE_DOMAINS:
            return None
        cid, uid, pid = ctx.get("id"), ctx.get("user_id"), ctx.get("parent_id")
        if haact.already_logged(cid):
            return None
        sd = dict(data.get("service_data") or {})
        tgt = data.get("target") if isinstance(data.get("target"), dict) else {}
        e = sd.pop("entity_id", None) or tgt.get("entity_id")
        ents = [e] if isinstance(e, str) else list(e or [])
        base = {"ts": now, "domain": dom, "service": svc, "entities": ents, "data": sd, "result": "ok",
                "context_id": cid, "parent_id": pid, "ha_user_id": uid, "transcript": None, "turn_id": None}
        bob = haact.is_bob(cid)
        if bob is not None:
            return {**base, "user": "bob", **bob}
        if uid and uid == self.token_user:
            return {**base, "source": "bob_other", "path": "token", "user": "bob-token", "device": None}
        if uid:
            return {**base, "source": "ha_user", "path": "ha_direct", "user": self.users.get(uid, uid), "device": None}
        if (cid and cid in self.voice_auto) or (pid and pid in self.voice_auto):
            return {**base, "source": "ha_voice_automation", "path": "automation", "user": None, "device": None}
        if (cid and cid in self.other_auto) or (pid and pid in self.other_auto):
            return None  # the motion light went on while he talked to a speaker: nobody's voice did that
        sats = [k for k, t in self.sat_active.items() if now - t <= self.window]
        if sats:
            sat = max(sats, key=lambda k: self.sat_active[k])
            return {**base, "source": "voice_satellite", "path": "satellite", "user": None, "device": sat}
        return None


def _session(cl: Classifier) -> None:
    with hawire.HAWS(timeout=10) as ws:
        try:
            me = ws.command({"type": "auth/current_user"}) or {}
            cl.token_user = me.get("id")
            _status["token_user"] = me.get("name")
        except Exception:
            pass
        try:
            cl.users = {u["id"]: u.get("name") or u.get("username") for u in ws.command({"type": "config/auth/list"}) or []}
        except Exception:
            pass
        for et in ("call_service", "automation_triggered", "state_changed"):
            ws.subscribe(et)
        _status["connected"] = True
        haact.set_live(True)
        log(f"subscribed (HA {ws.ha_version}, token user {_status['token_user']})")
        ws.sock.settimeout(None)
        while True:
            m = ws.recv()
            if m.get("type") != "event":
                continue
            _status["events"] += 1
            ev = m.get("event") or {}
            if ev.get("event_type") == "state_changed":
                on_state(ev.get("data") or {})
            rec = cl.on_event(ev)
            if rec and rec.get("context_id") and not ledger.admit(
                    "ha-event", rec.get("device"), f"{rec.get('domain')}.{rec.get('service')}",
                    key=f"ha:{rec['context_id']}", intent=f"{rec.get('domain')}.{rec.get('service')}")["act"]:
                continue  # another pod (rolling update overlap) already logged this HA context
            if rec:
                haact.write(rec)
                _status["logged"] += 1


def _run() -> None:
    cl, back = Classifier(), 2.0
    while True:
        t = time.time()
        try:
            _session(cl)
        except Exception as e:
            haact.set_live(False)
            _status.update(connected=False, last_error=f"{type(e).__name__}: {e}"[:200])
            _status["errors"] += 1
            log(f"disconnected: {_status['last_error']}")
        back = 2.0 if time.time() - t > 60 else min(back * 2, 120)
        time.sleep(back)


def _retainer() -> None:
    while True:
        time.sleep(float(os.environ.get("OMI_HA_RETAIN_S", "60")))
        try:
            haact.flush_retain()
        except Exception:
            pass


def start() -> bool:
    haact.load_seen()
    threading.Thread(target=_retainer, daemon=True, name="ha-retain").start()
    if not enabled():
        log("off (OMI_HA_LISTEN=0 or no HA config)")
        return False
    threading.Thread(target=_run, daemon=True, name="ha-listen").start()
    return True
