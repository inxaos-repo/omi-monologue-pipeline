"""Entity gate for Home Assistant calls: what a call can really reach decides whether it needs approval.

`check()` returns a reason when a service call could open the garage/a gate, unlock a lock or disarm the
alarm, whatever service is used to get there: `cover.*`, `homeassistant.toggle`/`turn_on`, an integration's
own service, area/device/label/floor targets, comma lists, 'all', groups, scenes, scripts and automations
(their steps are read and checked the same way, nested ones too). Closing the garage, locking and arming
stay free.

When a risky call can't be checked (HA unreachable, templated target, unknown group/script) it is gated:
a false alarm costs one Telegram OK. Plain device services (light, media_player, climate ...) only ever
act on their own kind of entity, so they are not looked up and stay fast.

For every caller but main Bob (`voice=True`) two more rules, because speech can come from the TV: only the domains in
VOICE_DOMAINS (`homeassistant` only to switch such entities), and nothing that reaches a 3D printer, whatever the domain and
however it is named: entity, list, area, device, group, scene or script.

From Damon's own speakers and phone (`private=True`; not in guest mode, not from a shared speaker) only these need an OK: unlock,
disarm, opening a garage or gate, messages to other people, deleting or overwriting, and a printer's controls (its light is a light).
Automations are free unless their own steps would need an OK. What stays closed there too is what this can't judge: domains it
doesn't know, `mqtt`, `shell_command`, `rest_command`, and reloads. This is the only list: the MCP servers keep none.

The same holds for what is hidden one level down (`voice=True`): the steps of a script, automation or blueprint may not message anyone
else, use a domain this doesn't know, or act on a templated target. Harmless exceptions are named in OMI_FREE_STEPS and OMI_KNOWN_TEMPLATES.

Not covered: a helper (input_boolean/button) that some automation watches and then opens the garage from.
"""
from __future__ import annotations

import json
import os
import re

from . import hawire

GARAGE = re.compile(r"garage|gate|ratgdo", re.I)
# relay/button that drives a door or lock; deliberately not every "garage" thing (garage lights, plugs)
OPENER = re.compile(r"garage[ _-]?(?:door|opener)|gate[ _-]?opener|(?:front|back|side|driveway|main|yard)[ _-]gate\b"
                    r"|door[ _-]?opener|dead[ _-]?bolt|unlock|disarm", re.I)
# Doors, locks and alarms worked by a switch, button or select. Either direction may be the one that opens ("off" on a lock switch
# unlocks), so nothing but reading is free. Child and kiosk locks, door lights and alarm volumes are not meant.
_SIDE = r"(?:front|back|side|main|rear|entry|entrance|driveway|yard|door|gate|garage|smart)"
DOOR_CONTROL = re.compile(r"ratgdo|(?:toggle|trigger|open|release|buzz)[ _-](?:the[ _-])?(?:\w+[ _-])?(?:door|gate|garage)(?![a-z])|unlatch"
                          r"|(?<![a-z])(?:door|gate|garage)[ _-](?:toggle|release|strike|buzzer|latch|learn|open|switch|control)(?![a-z])"
                          r"|(?<!distance[ _-])(?<![a-z])(?:door|gate)$|(?<!garage[ _-])(?<![a-z])door[ _-]relay(?![a-z])"
                          rf"|(?<![a-z]){_SIDE}[ _-]?lock(?![a-z])|dead[ _-]?bolt|mag(?:net|netic)?[ _-]?lock|rolling[ _-]code"
                          r"|(?<!child[ _-])(?<!kiosk[ _-])(?<![a-z])lock[ _-](?:state|mode|control)(?![a-z])"
                          r"|alarm[ _-](?:control[ _-])?(?:panel[ _-])?(?:mode|state|arm\w*)(?![a-z])"
                          r"|(?:home|house|burglar|security)[ _-]alarm(?![a-z])|security[ _-](?:mode|system)", re.I)
BUYS = re.compile(r"(?<![a-z])(?:re[ _-]?order|buy|purchase|checkout|place[ _-](?:\w+[ _-])?order|order[ _-][a-z]\w*"
                  r"|add[ _-](?:\w+[ _-])?to[ _-](?:\w+[ _-])?(?:cart|basket)|(?:shopping|grocery|amazon)[ _-](?:cart|basket))(?![a-z])", re.I)
# free text handed to something we can't look into (mqtt, shell, REST, another assistant ...)
_GAP = r"[\W_]+(?:[a-z0-9]+[\W_]+){0,3}"
DOOR_TEXT = re.compile(rf"(?<![a-z])(?:open|raise|lift)[a-z]*{_GAP}(?:garage|gate)(?![a-z])"
                       rf"|(?<![a-z])(?:toggle|trigger|activate)[a-z]*{_GAP}(?:garage[\W_]+door|gate)(?![a-z])"
                       rf"|(?<![a-z])(?:garage|gate)(?:[\W_]+door)?{_GAP}(?:open|up|raise)(?![a-z])"
                       rf"|(?<![a-z])(?:garage[\W_]+door|gate){_GAP}toggle(?![a-z])|unlock|disarm", re.I)
TARGET_KEYS = ("entity_id", "device_id", "area_id", "label_id", "floor_id")
SAFE = {  # services that can't open/unlock/disarm that kind of entity
    "garage/gate": {"close_cover", "close_cover_tilt", "stop_cover", "stop_cover_tilt", "turn_off", "update_entity"},
    "lock": {"lock", "turn_off", "update_entity"},
    "alarm": {"alarm_trigger", "turn_off", "update_entity"},
    "door opener": {"turn_off", "update_entity"},
    "3D printer": {"update_entity"},
    "erases data": {"update_entity"},
    "door, lock or alarm control": {"update_entity"},
    "orders something": {"update_entity"},
}
OWN_ONLY = {  # services of these domains act only on entities of the same domain
    "light", "switch", "media_player", "climate", "fan", "humidifier", "vacuum", "water_heater", "siren", "number",
    "select", "button", "text", "date", "time", "datetime", "timer", "counter", "todo", "calendar", "remote",
    "camera", "weather", "update", "valve", "lawn_mower", "input_boolean", "input_button", "input_number",
    "input_select", "input_text", "input_datetime", "cover", "lock", "alarm_control_panel", "image", "event",
    "notify", "tts", "persistent_notification", "assist_satellite", "person", "zone", "schedule", "ai_task",
    "logbook", "logger", "system_log", "recorder", "frontend", "backup", "music_assistant", "spotify"}
RELAYS = {"switch", "button", "input_button", "input_boolean", "remote", "select", "input_select", "number"}
CONTAINERS = {"script", "automation", "scene", "group"}
RISKY = {"cover", "lock", "alarm_control_panel", "homeassistant"} | CONTAINERS
MAX_DEPTH = 6
VOICE_DOMAINS = {"light", "switch", "media_player", "climate", "fan", "humidifier", "scene", "script", "cover", "lock", "alarm_control_panel",
                 "vacuum", "timer", "remote", "input_boolean", "input_number", "input_select", "input_button", "music_assistant"}
PRIVATE_DOMAINS = VOICE_DOMAINS | {"automation", "notify", "todo", "button", "number", "select", "text", "date", "time", "datetime", "counter",
                                   "input_text", "input_datetime", "camera", "water_heater", "siren", "valve", "lawn_mower", "tts", "assist_satellite",
                                   "persistent_notification"}
ONLY = {  # of these domains, only these services
    "automation": {"turn_on", "turn_off", "toggle", "trigger"},
    "camera": {"turn_on", "turn_off", "enable_motion_detection", "disable_motion_detection", "play_stream"},  # snapshot and record write files
    "tts": {"speak", "cloud_say", "google_translate_say"},
    "assist_satellite": {"announce"},
    "todo": {"add_item", "update_item", "get_items"},
}
ERASES = re.compile(r"(?<![a-z])(?:delete|erase|factory[ _]reset|wipe|purge|reset[ _](?:total|accumulated|maintenance|history|statistics|map)"
                    r"|maintenance[ _](?:timer[ _])?reset|clear[ _](?:\w+[ _])?(?:history|data|logs?|maps?|memory|statistics)(?![a-z]))", re.I)
HA_SERVICES = {"turn_on", "turn_off", "toggle", "update_entity"}
STEP_DOMAINS = PRIVATE_DOMAINS | {"homeassistant", "system_log", "logbook"}  # what a script's or automation's own steps may use
NO_PRINTER = {"media_player", "music_assistant", "cover", "lock", "alarm_control_panel", "vacuum", "timer"}  # a printer has none: no extra lookup
# "_" separates words in entity ids. A new printer: add its name here.
PRINTER = re.compile(r"(?<![a-z0-9])(?:k2(?:[ _-]?pro)?|creality|saturn|elegoo|bambu|prusa|resin|3d[ _-]?print\w*|print(?:er|ing)?)(?![a-z0-9])", re.I)
_TEMPLATE = re.compile(r"\{\{|\{%")
_SKIP = {"trigger", "triggers", "condition", "conditions", "wait_for_trigger", "if", "while", "until", "data",
         "data_template", "target", "variables", "metadata", "fields", "response_variable"}


def listify(v) -> list[str]:
    """HA's own id parsing: str, 'a, b', or (nested) lists; lower-cased and stripped."""
    if v is None:
        return []
    if isinstance(v, str):
        return [v.strip()] if _TEMPLATE.search(v) else [x.strip().lower() for x in v.split(",") if x.strip()]
    if isinstance(v, (list, tuple, set)):
        return [y for x in v for y in listify(x)]
    return [str(v).strip().lower()]


def _query(msg: dict):
    t = float(os.environ.get("OMI_HASS_TIMEOUT_S", "5"))
    with hawire.HAWS(timeout=t) as ws:
        return ws.command(msg, timeout=t)


def needs_states(domain: str) -> bool:
    """Whether check() wants the state list for this domain (light/media/climate calls don't)."""
    d = (domain or "").strip().lower()
    return d in RISKY or d in RELAYS or d not in OWN_ONLY


def _kind(eid: str, by_id: dict) -> str | None:
    d = eid.split(".")[0]
    a = (by_id.get(eid) or {}).get("attributes") or {}
    name = str(a.get("friendly_name") or "")
    if d == "cover":
        return "garage/gate" if (a.get("device_class") in ("garage", "gate") or GARAGE.search(eid)
                                 or GARAGE.search(name)) else None
    if d == "lock":
        return "lock"
    if d == "alarm_control_panel":
        return "alarm"
    if d in RELAYS and (DOOR_CONTROL.search(eid) or DOOR_CONTROL.search(name)):  # first: "off" is not safe on these
        return "door, lock or alarm control"
    if d in RELAYS and (OPENER.search(eid) or OPENER.search(name)):
        return "door opener"
    return None


def known_template(eid: str | None, action: str) -> bool:
    """A templated step someone has looked at: OMI_KNOWN_TEMPLATES = {"automation.x": ["rest_command.x_{{ want }}"]}. It must be that
    automation and that exact text; everything else in it is still checked, and any other template still needs an OK."""
    try:
        return bool(eid) and action in (json.loads(os.environ.get("OMI_KNOWN_TEMPLATES") or "{}").get(eid) or [])
    except (ValueError, AttributeError, TypeError):
        return False


# host only: no login, port, backslash, space, template or other scheme, so a browser reads the same host as we do
_PAGE = re.compile(r"https://([a-z0-9](?:[a-z0-9.-]*[a-z0-9])?)(?:[/?#][^\s\\{}\x00-\x1f]*)?", re.I)


def free_step(name: str, data: dict) -> bool:
    """Exact services (OMI_FREE_STEPS=rest_command.screen_wake,screen.load_url@*.example.com) that a script or automation may use though
    their domain is not known. One that loads a page needs the "@host" and a fixed https address there."""
    for x in os.environ.get("OMI_FREE_STEPS", "").split(","):
        svc, _, host = x.strip().lower().partition("@")
        if svc != name:
            continue
        urls = [v for k, v in data.items() if "url" in str(k).lower()]
        if not host:
            if not urls and not svc.endswith("_url"):
                return True
            continue
        m = _PAGE.fullmatch(urls[0]) if len(urls) == 1 and isinstance(urls[0], str) and isinstance(data.get("url"), str) else None
        at = m.group(1).lower() if m else ""
        if at and ".." not in at and (at.endswith(host[1:]) if host.startswith("*.") else at == host):
            return True
    return False


def own_notify() -> set[str]:
    """Damon's own devices: notify services and entities, e.g. notify.mobile_app_x,notify.x. Empty = every message needs an OK."""
    return {x.strip().lower() for x in os.environ.get("OMI_OWN_NOTIFY", "").split(",") if x.strip()}


def _name(state: dict | None) -> str:
    return str(((state or {}).get("attributes") or {}).get("friendly_name") or "")


def is_printer(eid: str, state: dict | None = None) -> bool:
    return bool(PRINTER.search(eid) or PRINTER.search(_name(state)))


def _safe(kind: str, service: str) -> bool:
    return service in SAFE[kind] or (kind == "alarm" and service.startswith("alarm_arm"))


class _Check:
    def __init__(self, states, query, base, voice=False, private=False):
        self.voice, self.private = voice, voice and private
        self.at = None  # whose steps are being read
        self.known = states is not None
        self.by_id = {s.get("entity_id"): s for s in states or [] if isinstance(s, dict)}
        self.query, self.base, self.seen = query or _query, base, set()

    def kind(self, e: str) -> str | None:
        k = _kind(e, self.by_id)
        if k or not self.voice or self.private and e.startswith("light."):
            return k
        if e.split(".")[0] in ("button", "input_button") and ERASES.search(f"{e} | {_name(self.by_id.get(e))}"):
            return "erases data"
        if e.split(".")[0] in RELAYS and BUYS.search(f"{e} | {_name(self.by_id.get(e))}"):
            return "orders something"
        return "3D printer" if is_printer(e, self.by_id.get(e)) else None

    def _message(self, s: str, ents: list[str], data: dict, why: str | None) -> str | None:
        """A notification: to Damon's own devices only. A phone also takes commands as messages; those are not messages."""
        own = own_notify()
        to = ents if s == "send_message" else [f"notify.{s}"]
        if why or not to or any(e not in own for e in to) or s != "send_message" and data.get("target"):
            return f"notify.{s} (a message to {', '.join(to) or 'nobody named'}, not only to Damon's own devices)"
        if str(data.get("message") or "").strip().lower().startswith("command_"):
            return f"notify.{s} (a phone command)"
        return None

    def _voice_rule(self, d: str, s: str, ents: list[str], why: str | None) -> str | None:
        """What someone who only spoke may call at all."""
        allowed = PRIVATE_DOMAINS if self.private else VOICE_DOMAINS
        if d == "homeassistant":
            if s not in HA_SERVICES:
                return f"{d}.{s} (asked by voice)"
            bad = next((e for e in ents if e.split(".")[0] not in allowed | {"group"}), None)
            if bad or not ents:
                return f"{d}.{s} on {bad or 'nothing named'} (asked by voice)"
        elif d not in allowed or s == "reload" or s not in ONLY.get(d, {s}):
            return f"{d}.{s} (asked by voice)"
        return f"{d}.{s} ({why}; name the entities)" if why and d not in NO_PRINTER else None

    def _step_rule(self, d: str, s: str, data: dict, why: str | None) -> str | None:
        """What a step of a script, automation or blueprint may be when someone who only spoke starts it."""
        if self.private and (free_step(f"{d}.{s}", data) or known_template(self.at, f"{d}.{s}")):
            return None
        if d not in STEP_DOMAINS or s == "reload" or s not in (HA_SERVICES if d == "homeassistant" else ONLY.get(d, {s})):
            return f"{d}.{s} (a step this can't judge)"
        return f"{d}.{s} ({why})" if why and d not in NO_PRINTER | {"light"} else None

    # -- targets -------------------------------------------------------------------------------
    def _targets(self, entities, data) -> dict[str, list[str]]:
        out = {k: [] for k in TARGET_KEYS}
        out["entity_id"] += listify(entities)
        for src in (data, data.get("target")):
            if isinstance(src, dict):
                for k in TARGET_KEYS:
                    out[k] += listify(src.get(k))
            elif src is not None:
                out["entity_id"] += listify(src)
        return out

    def _resolve(self, d: str, tg: dict) -> tuple[list[str], str | None]:
        """-> (every entity reached, why it couldn't be fully resolved)."""
        ents, why = [], None
        for e in tg["entity_id"]:
            if e == "none":
                continue
            if _TEMPLATE.search(e):
                why = "templated target"
            elif e == "all":
                if not self.known:
                    why = "'all' with no state list"
                ents += [x for x in self.by_id if x and (d not in OWN_ONLY or x.split(".")[0] == d)]
            elif "." not in e:  # registry id
                try:
                    rows = self.query({"type": "config/entity_registry/list"}) or []
                    ents += [r["entity_id"] for r in rows if r.get("id") == e]
                    if not any(r.get("id") == e for r in rows):
                        why = f"unknown entity '{e}'"
                except Exception as x:  # noqa: BLE001
                    why = f"registry lookup failed ({type(x).__name__})"
            else:
                ents.append(e)
        far = {k: [x for x in tg[k] if x != "none"] for k in TARGET_KEYS[1:] if tg[k]}
        if any(far.values()):
            if any(_TEMPLATE.search(x) for v in far.values() for x in v):
                why = "templated target"
            else:
                try:
                    r = self.query({"type": "extract_from_target", "target": far, "expand_group": True,
                                    "primary_entities_only": False}) or {}
                    ents += [e for e in r["referenced_entities"] if d not in OWN_ONLY or e.split(".")[0] == d]
                except Exception as x:  # noqa: BLE001
                    why = f"area/device lookup failed ({type(x).__name__})"
        out, todo = [], list(dict.fromkeys(ents))
        while todo:  # groups (group.*, cover/lock/switch groups) act on their members
            e = todo.pop(0)
            if e in out:
                continue
            out.append(e)
            m = ((self.by_id.get(e) or {}).get("attributes") or {}).get("entity_id")
            if e.split(".")[0] not in ("scene", "script", "automation"):
                todo += listify(m)
            if e.startswith("group.") and e not in self.by_id:
                why = f"unknown group {e}"
        return out, why

    # -- the check -----------------------------------------------------------------------------
    def run(self, domain: str, service: str, entities, data: dict | None, depth: int = 0) -> str | None:
        d, s = str(domain or "").strip().lower(), str(service or "").strip().lower()
        data = data if isinstance(data, dict) else {}
        if depth:  # steps of a script/automation: the plain service rules apply to them as well
            r = self.base(d, s)
            if r:
                return r
        if depth > MAX_DEPTH:
            return f"{d}.{s} (nested too deep to check)"
        tg = self._targets(entities, data)
        if d == "conversation" and s == "process":
            return "conversation.process (hands a free-text command to another assistant)"
        if d == "script" and s not in ("turn_on", "turn_off", "toggle", "reload"):
            tg = {**{k: [] for k in TARGET_KEYS}, "entity_id": [f"script.{s}"]}  # script.<name>: other fields are its inputs
            s = "turn_on"
        if d not in RISKY and d not in RELAYS and d in OWN_ONLY and not (self.voice and d not in NO_PRINTER):
            named = [e for e in tg["entity_id"] if e.split(".")[0] in ("cover", "lock", "alarm_control_panel")]
            ents, why = named, None  # light.turn_on on an area only reaches lights: nothing to look up
        else:
            ents, why = self._resolve(d, tg)
        if d == "notify" and (self.private or self.voice and depth):
            return self._message(s, ents, data, why)
        if self.voice and not depth and (r := self._voice_rule(d, s, ents, why)):
            return r
        if self.voice and depth and (r := self._step_rule(d, s, data, why)):
            return r
        for e in ents:
            k = self.kind(e)
            if k and not _safe(k, s):
                return f"{d}.{s} on {e} ({k})"
            if e.startswith("cover.") and not _safe("garage/gate", s) and e not in self.by_id:
                return f"{d}.{s} on {e} (can't check what this cover is)"
        if d == "scene":  # scene.apply / scene.create carry states inline
            inline = data.get("entities")
            for e in listify(list(inline) if isinstance(inline, dict) else inline) + listify(data.get("snapshot_entities")):
                k = self.kind(e)
                if k:
                    return f"scene.{s} sets {e} ({k})"
        if why and (d in RISKY or d not in OWN_ONLY) and s not in SAFE["garage/gate"] | {"lock"}:
            return f"{d}.{s} ({why})"
        if self.voice and why and d in ("button", "number", "select"):
            return f"{d}.{s} ({why})"
        if s in ("turn_on", "toggle", "trigger", "apply") or self.private and not depth and s == "turn_off":
            for e in ents:
                if s == "turn_off" and not e.startswith("automation."):
                    continue
                r = self._container(e, s, depth)
                if r:
                    return r
        if d not in OWN_ONLY and d not in RISKY and DOOR_TEXT.search(f"{s} {json.dumps(data, default=str)}"):
            return f"{d}.{s} (mentions opening/unlocking)"
        return None

    def _container(self, e: str, s: str, depth: int) -> str | None:
        d = e.split(".")[0]
        if d not in ("scene", "script", "automation") or e in self.seen:
            return None
        self.seen.add(e)
        st = self.by_id.get(e)
        name = str(((st or {}).get("attributes") or {}).get("friendly_name") or "")
        if DOOR_TEXT.search(e.replace("_", " ")) or DOOR_TEXT.search(name):
            return f"{e} (its name says it opens/unlocks something)"
        if d == "scene":
            if st is None:
                return f"{e} (unknown scene)"
            for m in listify((st.get("attributes") or {}).get("entity_id")):
                k = self.kind(m)
                if k:
                    return f"{e} sets {m} ({k})"
            return None
        try:
            cfg = (self.query({"type": f"{d}/config", "entity_id": e}) or {}).get("config")
        except Exception as x:  # noqa: BLE001
            return f"{e} (couldn't read its steps: {type(x).__name__})"
        if not isinstance(cfg, dict) or not cfg:
            return f"{e} (couldn't read its steps)"
        if "use_blueprint" in cfg:  # steps live in the blueprint: judge by everything it is wired to
            try:
                rel = self.query({"type": "search/related", "item_type": d, "item_id": e}) or {}
            except Exception as x:  # noqa: BLE001
                return f"{e} (couldn't check its blueprint: {type(x).__name__})"
            for m in listify(rel.get("entity")):
                if self.kind(m):
                    return f"{e} uses {m}"
            if DOOR_TEXT.search(json.dumps(cfg, default=str)):
                return f"{e} (mentions opening/unlocking)"
            if not self.voice:
                return None
            bp = cfg["use_blueprint"] if isinstance(cfg["use_blueprint"], dict) else {}
            try:  # HA fills the blueprint in for us; this runs nothing
                cfg = (self.query({"type": "blueprint/substitute", "domain": d, "path": bp.get("path"), "input": bp.get("input") or {}})
                       or {}).get("substituted_config")
            except Exception as x:  # noqa: BLE001
                return f"{e} (couldn't read its blueprint: {type(x).__name__})"
            if not isinstance(cfg, dict) or not cfg:
                return f"{e} (couldn't read its blueprint)"
        before, self.at = self.at, e
        r = self._steps(cfg, depth)
        self.at = before
        return f"{e} runs {r}" if r else None

    def _steps(self, node, depth: int) -> str | None:
        if isinstance(node, list):
            return next((r for x in node if (r := self._steps(x, depth))), None)
        if not isinstance(node, dict):
            return None
        svc = next((node[k] for k in ("action", "service", "service_template") if isinstance(node.get(k), str)), None)
        if isinstance(svc, str) and _TEMPLATE.search(svc) and not (known_template(self.at, svc) and (self.private or not self.voice)):
            return "a templated action (can't check it)"
        if isinstance(svc, str) and "." in svc:
            d, s = svc.split(".", 1)
            data = {**(node.get("data") or {}), **(node.get("data_template") or {})} \
                if all(isinstance(node.get(k) or {}, dict) for k in ("data", "data_template")) else {"entity_id": "{{?}}"}
            t = node.get("target")
            r = self.run(d, s, node.get("entity_id"), {**data, **({"target": t} if t is not None else {})}, depth + 1)
            if r:
                return r
        elif isinstance(node.get("scene"), str):
            r = self.run("scene", "turn_on", node["scene"], {}, depth + 1)
            if r:
                return r
        elif node.get("device_id") and node.get("type") and node.get("domain"):  # UI "device action"
            dom, typ = str(node["domain"]), str(node["type"])
            svc = {("cover", "open"): "open_cover", ("cover", "close"): "close_cover", ("cover", "stop"): "stop_cover",
                   ("alarm_control_panel", "disarm"): "alarm_disarm"}.get((dom, typ), typ)
            if dom == "alarm_control_panel" and typ.startswith("arm"):
                svc = f"alarm_{typ}"
            t = {"entity_id": node["entity_id"]} if node.get("entity_id") else {"device_id": node["device_id"]}
            r = self.run(dom, svc, None, t, depth + 1)
            if r:
                return r
        return next((r for k, v in node.items() if k not in _SKIP and (r := self._steps(v, depth))), None)


def check(domain: str, service: str, entities, states: list[dict] | None, data: dict | None = None, *,
          query=None, base=lambda d, s: None, voice: bool = False, private: bool = False) -> str | None:
    """-> reason when the call could open the garage/a gate, unlock or disarm (or, for voice, reach a printer); else None."""
    return _Check(states, query, base, voice, private).run(domain, service, entities, data)
