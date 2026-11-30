"""Output surfaces: where Bob's text replies go when he is not speaking (silent mode).

A *surface* is one adapter object with this interface (see wiki page 1088)::

    class Surface:
        kind: str          # registry key: "telegram", "discord", "display", later "glasses"
        max_chars: int     # longest text it shows well; longer text -> short form here + full text to Telegram
        def available(self, target: str) -> bool   # configured? (missing token/URL -> skipped, never an error)
        def send(self, target: str, text: str) -> bool

Targets are strings ``kind`` or ``kind:name`` (``display:loft``). Each mode lists its targets in
``mode.MODES[m]["surfaces"]`` (env override ``OMI_SURFACES_<MODE>=telegram,glasses``). Adding glasses later
= one ``register(GlassesSurface())`` + adding "glasses" to the silent list; nothing else changes.

Per-surface on/off toggles are independent of the mode and live in the same persisted, synced
``mode.json`` (``surfaces_off``): "Bob, no glasses", "glasses back on", ``/surface glasses off|on``.
A toggled-off surface is skipped; Telegram stays the record of last resort whatever the toggles say.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request

from . import mode as _mode

REGISTRY: dict[str, "Surface"] = {}
KNOWN = ("telegram", "discord", "display", "glasses")  # toggle-able names (glasses: adapter comes later)


class Surface:
    kind = ""
    max_chars = 4000

    def available(self, target: str) -> bool:
        return True

    def send(self, target: str, text: str) -> bool:  # pragma: no cover - interface
        raise NotImplementedError


def register(s: Surface) -> None:
    REGISTRY[s.kind] = s


class TelegramSurface(Surface):
    kind, max_chars = "telegram", 4000

    def available(self, target):
        return bool(os.environ.get("OMI_TELEGRAM_BOT_TOKEN"))

    def send(self, target, text):
        from . import voiceguard
        return voiceguard.telegram_send(text)


class DiscordSurface(Surface):
    """Discord via webhook URL in OMI_DISCORD_WEBHOOK (unset -> unavailable)."""
    kind, max_chars = "discord", 1900

    def available(self, target):
        return bool(os.environ.get("OMI_DISCORD_WEBHOOK"))

    def send(self, target, text):
        req = urllib.request.Request(os.environ["OMI_DISCORD_WEBHOOK"], json.dumps({"content": text}).encode(),
                                     {"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                return r.status < 300
        except Exception:
            return False


class DisplaySurface(Surface):
    """display:<name> -> POST {"text"} to OMI_DISPLAY_<NAME>_URL (e.g. an HA webhook). Unset -> unavailable."""
    kind, max_chars = "display", 200

    def _url(self, target):
        name = target.split(":", 1)[1] if ":" in target else "default"
        return os.environ.get(f"OMI_DISPLAY_{re.sub(r'[^A-Z0-9]', '_', name.upper())}_URL", "")

    def available(self, target):
        return bool(self._url(target))

    def send(self, target, text):
        req = urllib.request.Request(self._url(target), json.dumps({"text": text}).encode(),
                                     {"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status < 300
        except Exception:
            return False


for _s in (TelegramSurface(), DiscordSurface(), DisplaySurface()):
    register(_s)


def targets(mode_name: str | None = None) -> list[str]:
    m = mode_name or _mode.current()
    env = os.environ.get(f"OMI_SURFACES_{m.upper()}")
    if env is not None:
        return [t.strip() for t in env.split(",") if t.strip()]
    return list(_mode.MODES[m].get("surfaces", ["telegram"]))


def _kind(target: str) -> str:
    return target.split(":", 1)[0]


def enabled(target: str) -> bool:
    off = set(_mode.state().get("surfaces_off") or [])
    return target not in off and _kind(target) not in off


def shorten(text: str, n: int) -> str:
    text = " ".join(text.split())
    if len(text) <= n:
        return text
    cut = text[: max(1, n - 1)]
    m = re.search(r"^(.*[.!?])\s", cut)
    return (m.group(1) if m and len(m.group(1)) > n // 3 else cut.rstrip()) + "…"


def deliver(text: str, mode_name: str | None = None, *, record_sent: bool = False) -> list[dict]:
    """Send ``text`` to every enabled, available surface for the mode. Long text: short form on small
    surfaces, full text to Telegram. ``record_sent``: Telegram already has the full text (e.g. the voice
    agent's own reply) -> don't send it there twice."""
    out, need_full = [], False
    tg_targets = []
    for t in targets(mode_name):
        s = REGISTRY.get(_kind(t))
        if not enabled(t):
            out.append({"target": t, "sent": False, "why": "toggled-off"})
            continue
        if s is None or not s.available(t):
            out.append({"target": t, "sent": False, "why": "no-adapter" if s is None else "unavailable"})
            continue
        if s.kind == "telegram":
            tg_targets.append(t)
            continue
        short = shorten(text, s.max_chars)
        need_full |= short != text
        out.append({"target": t, "sent": bool(s.send(t, short)), "short": short != text})
    sent_any = any(o.get("sent") for o in out)
    if not record_sent and (tg_targets or need_full or not sent_any):
        tg = REGISTRY["telegram"]
        ok = tg.available("telegram") and tg.send("telegram", text)
        out.append({"target": "telegram", "sent": bool(ok),
                    "why": None if tg_targets else ("long-text-fallback" if need_full else "fallback")})
    return out


# ------------------------------------------------------------------ toggles
def set_enabled(name: str, on: bool, source: str = "api") -> dict:
    name = (name or "").strip().lower()
    if _kind(name) not in KNOWN and _kind(name) not in REGISTRY:
        raise ValueError(f"unknown surface {name!r}; one of {', '.join(KNOWN)}")
    with _mode._lock:
        d = _mode._read()
        off = set(d.get("surfaces_off") or [])
        was = name not in off
        (off.discard if on else off.add)(name)
        d["surfaces_off"] = sorted(off)
        d["version"] = int(d.get("version", 0)) + 1
        if was != on:
            _mode._write(d)
            ev = {**d, "mode": d["mode"]}
            _mode._log_change(ev, d["mode"], f"surface:{name}:{'on' if on else 'off'}:{source}")
    _mode._notify(f"{'🟢' if on else '⚫'} {name} {'on' if on else 'off'}"
                  f"{'' if was != on else ' (already)'} (set via {source}).")
    return {"surface": name, "on": on, "changed": was != on, **_mode.state()}


_SURF = "|".join(KNOWN) + r"|display:[a-z0-9_-]+"


def parse(text: str) -> dict | None:
    """'/surface glasses off', 'Bob, no glasses', 'glasses back on', 'glasses off' -> {surface, on}."""
    t = _mode._norm(text)
    m = re.fullmatch(rf"/surface ({_SURF}) (on|off)", t)
    if m:
        return {"surface": m.group(1), "on": m.group(2) == "on"}
    body = _mode._PREFIX.sub("", t).strip(" ,.")
    body = re.sub(r"\b(?:please|now|thanks)\b", "", body).strip()
    body = " ".join(body.split())
    m = re.fullmatch(rf"(?:no|stop using|turn off(?: the)?) ({_SURF})", body)
    if m:
        return {"surface": m.group(1), "on": False}
    m = re.fullmatch(rf"(?:the )?({_SURF}) (?:back )?(on|off)|(?:turn on|use)(?: the)? ({_SURF})(?: again)?", body)
    if m:
        if m.group(3):
            return {"surface": m.group(3), "on": True}
        return {"surface": m.group(1), "on": m.group(2) == "on"}
    return None


def handle_command(text: str, source: str) -> dict | None:
    c = parse(text)
    return set_enabled(c["surface"], c["on"], source) if c else None
