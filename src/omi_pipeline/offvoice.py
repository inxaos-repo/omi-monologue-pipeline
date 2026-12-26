"""What nobody switches by voice, on or off (Damon, 2026-12-26): the aquarium's pump and heater, and the main thermostat's emergency heat.

Not Home Assistant's own voice list: that hides lamps and players which do work by voice here, and this has to hold when Home Assistant can't be
read. So the names are here, and OMI_OFF_VOICE adds entity ids. Each of them exists more than once (local, cloud, by socket number): all of them count.

`reached()` looks through lists, areas, devices, groups, scenes, scripts and automations. A refusal, not a request for an OK: no card, no way round.
Main Bob (`agent="main"`), whom Damon writes to in Telegram, isn't affected.

Not covered: a template light or a helper whose own steps switch one of them. Home Assistant doesn't tell what those do; there is none today.
"""
from __future__ import annotations

import json
import os
import re

from . import hagate

LINE = "That one is off by voice. It works in the app."
ACTS = {"switch", "light", "fan", "climate", "input_boolean", "group", "water_heater", "button", "input_button", "valve", "humidifier"}
_ID = re.compile(r"fish_?tank_(?:outlet|power_strip_(?:socket|switch))_[12](?!\d)|(?:aquarium|fish_?tank)\w*_(?:pump|heater)(?![a-z])|emergency_heat|aux(?:iliary)?_heat")
_NAME = re.compile(r"\b(?:aquarium|fish ?tank)\b.*\b(?:pump|heater)\b|\b(?:emergency|aux(?:iliary)?) heat\b", re.I)
_ANY_ID = re.compile(r"[a-z_]+\.[a-z0-9_]+")


def more() -> set[str]:
    return set(hagate.listify(os.environ.get("OMI_OFF_VOICE")))


def is_off(eid: str, state: dict | None = None) -> bool:
    d, _, name = eid.partition(".")
    if eid in more():
        return True
    called = [str(((state or {}).get("attributes") or {}).get("friendly_name") or ""), *map(str, (state or {}).get("_aliases") or [])]
    return d in ACTS and bool(_ID.search(name) or any(map(_NAME.search, called)))


def named(phrase: str) -> bool:
    """He says one of them by name himself, whatever Home Assistant knows about it."""
    return bool(_NAME.search(phrase or ""))


class _Look(hagate._Check):
    """The same walk as the gate, only collecting. What can't be read is the gate's business: it asks for an OK there."""

    def __init__(self, states, query):
        super().__init__(states, query, lambda d, s: None, True, True)
        self.hits: list[str] = []

    def _hit(self, ents) -> None:
        self.hits += [e for e in ents if e not in self.hits and is_off(e, self.by_id.get(e))]

    def run(self, domain, service, entities, data, depth=0):
        d, s = str(domain or "").strip().lower(), str(service or "").strip().lower()
        data = data if isinstance(data, dict) else {}
        if s in ("set_aux_heat", "set_emergency_heat"):
            self.hits.append(f"{d}.{s}")
        tg = self._targets(entities, data)
        if d == "script" and s not in ("turn_on", "turn_off", "toggle", "reload"):
            tg = {**{k: [] for k in hagate.TARGET_KEYS}, "entity_id": [f"script.{s}"]}
        if d in hagate.OWN_ONLY and d not in ACTS and d not in hagate.CONTAINERS:
            ents = [e for e in tg["entity_id"] if e != "all"]  # can't reach them through an area: nothing to look up
        elif d in ("light", "climate", "fan"):  # the same, but one could be a light by name or by OMI_OFF_VOICE
            ents = self._resolve(d, tg)[0] if more() or not any(tg[k] for k in hagate.TARGET_KEYS[1:]) else tg["entity_id"]
        else:
            ents = self._resolve(d, tg)[0]
        self._hit(ents)
        if d == "scene":
            inline = data.get("entities")
            self._hit(hagate.listify(list(inline) if isinstance(inline, dict) else inline))
        if depth <= hagate.MAX_DEPTH:
            for e in ents:
                self._container(e, s, depth)
        return None

    def _container(self, e, s, depth):
        d = e.split(".")[0]
        if d not in ("scene", "script", "automation") or e in self.seen:
            return None
        self.seen.add(e)
        if d == "scene":
            self._hit(self._resolve("homeassistant", {**{k: [] for k in hagate.TARGET_KEYS}, "entity_id": hagate.listify(
                ((self.by_id.get(e) or {}).get("attributes") or {}).get("entity_id"))})[0])
            return None
        try:
            cfg = (self.query({"type": f"{d}/config", "entity_id": e}) or {}).get("config")
            if isinstance(cfg, dict) and isinstance(bp := cfg.get("use_blueprint"), dict):
                cfg = (self.query({"type": "blueprint/substitute", "domain": d, "path": bp.get("path"), "input": bp.get("input") or {}}) or {}).get("substituted_config")
        except Exception:  # noqa: BLE001
            return None
        if isinstance(cfg, dict):
            does = {k: v for k, v in cfg.items() if k not in hagate._SKIP}
            self._hit(_ANY_ID.findall(json.dumps(does, default=str).lower()))  # also in a template or a variable
            self._steps(does, depth)
        return None


def reached(domain: str, service: str, entities, states: list[dict] | None, data: dict | None = None, *, query=None) -> list[str]:
    """-> those of the forbidden ones that this call would switch, whatever way."""
    if str(service).strip().lower() == "update_entity":
        return []
    look = _Look(states, query)
    look.run(domain, service, entities, data)
    return list(dict.fromkeys(look.hits))


def refusal(hits: list[str]) -> str:
    return (f"OFF BY VOICE: {', '.join(hits)}. Not switched, and nothing else in this call was done. No OK changes that: send no card, and don't try another way. "
            f'If he asked for more than this, do the rest without it and name those entities. About this one say only: "{LINE}"')
