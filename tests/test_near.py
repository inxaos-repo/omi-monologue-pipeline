"""The Voice PE downstairs: the music around it goes down while it listens. Off without "near". 2026-12-25 19:56, "skip" was heard as "Cheers." with music at 70."""
import json
import threading
import time

import pytest

from omi_pipeline import duck, haact, ledger, room, volumes
from test_room import env  # noqa: F401

PE, SAT = "voice-pe", "assist_satellite.pe"
A, B, C, G = "media_player.a", "media_player.b", "media_player.c", "media_player.group"


class House:
    def __init__(self): self.v = {A: 70, B: 57, C: 29}; self.st = {A: "playing", B: "playing", C: "playing", G: "playing"}; self.muted, self.sat, self.log, self.lag, self.fail = set(), "idle", [], 0.0, set()

    def get(self, e):
        if e == SAT: return {"entity_id": e, "state": self.sat, "attributes": {}}
        if e == G: return {"entity_id": G, "state": self.st[G], "attributes": {"volume_level": max(self.v.values()) / 100, "group_members": [A, B, C]}}
        return {"entity_id": e, "state": self.st[e], "attributes": {"volume_level": self.v[e] / 100, "is_volume_muted": e in self.muted}} if e in self.v else None

    def set(self, e, n, by="bob"):
        self.v[e] = n; self.log.append((by, e, n))
        def tell():
            for x in (e, G): d = {"entity_id": x, "new_state": self.get(x)}; duck.on_level(d); volumes.on_state(d)
        threading.Timer(self.lag, tell).start() if self.lag else tell()

    def call(self, domain, svc, data, target):
        ents = target["entity_id"]; ents = [ents] if isinstance(ents, str) else ents
        for e in ents:
            if e in self.fail: raise RuntimeError("gone")
            if svc == "volume_set" and e in self.v: self.set(e, int(data["volume_level"] * 100))  # cuts off
            elif svc == "volume_set": [self.set(x, int(data["volume_level"] * 100)) for x in (A, B, C)]
        return {}

    def hears(self, new):
        old, self.sat = self.sat, new; room.on_satellite({"entity_id": SAT, "old_state": {"state": old}, "new_state": {"state": new, "context": {"id": str(time.time())}}}); time.sleep(0.15)


@pytest.fixture
def h(monkeypatch, tmp_path, env):  # noqa: F811
    x = House(); duck.reset(); room.reset(); volumes.reset(); ledger.reset()
    for k, v in {"OMI_ROOM_SPEAKERS": json.dumps({PE: {"satellite": SAT, "near": [A, B, C], "near_to": 0.4}}), "OMI_INTAKE_DIR": str(tmp_path), "OMI_TELEMETRY_DIR": str(tmp_path / "t"), "OMI_DUCK": "1", "OMI_HASS_URL": "http://ha", "OMI_HASS_TOKEN": "t", "OMI_ROOM_VOICE": "{}", "OMI_VOLUME_SETTLE_S": "0.3"}.items(): monkeypatch.setenv(k, v)
    monkeypatch.setattr(haact, "_default_call", x.call); monkeypatch.setattr(duck, "_getter", x.get); monkeypatch.setattr(duck, "LOOK_S", (0.1,) * 4); monkeypatch.setattr(duck, "RETRY_S", (0.2,) * 5)
    yield x
    time.sleep(x.lag); duck.reset(); room.reset(); volumes.reset()


OWN = {A: 70, B: 57, C: 29}


def test_each_goes_down_and_gets_its_own_level_back(h):
    h.hears("listening"); assert h.v == {A: 28, B: 23, C: 12}; h.hears("processing"); h.hears("responding"); assert h.v[A] == 28; h.hears("idle"); time.sleep(0.6); assert h.v == OWN


def test_ten_times(h):
    for _ in range(10): h.hears("listening"); h.hears("idle")
    time.sleep(0.5); assert h.v == OWN


def test_off_without_the_setting(h, monkeypatch):
    monkeypatch.setenv("OMI_ROOM_SPEAKERS", json.dumps({PE: {"satellite": SAT}})); h.hears("listening"); h.hears("idle"); assert h.log == []


@pytest.mark.parametrize("st", ["paused", "idle", "off", "unavailable"])
def test_what_does_not_play_is_left_alone(h, st):
    h.st[B] = st; h.hears("listening"); assert h.v == {A: 28, B: 57, C: 12}; h.hears("idle"); time.sleep(0.4); assert h.v == OWN and B not in [e for _, e, _ in h.log]


def test_a_muted_one_too(h):
    h.muted.add(A); h.hears("listening"); h.hears("idle"); time.sleep(0.4); assert A not in [e for _, e, _ in h.log] and h.v == OWN


def test_nothing_plays(h):
    h.st = dict.fromkeys(h.st, "paused"); h.hears("listening"); h.hears("idle"); assert h.log == []


@pytest.mark.parametrize("lag", [0.0, 0.3])
@pytest.mark.parametrize("his", [45, 90, 20])
def test_his_own_change_during_it_wins(h, lag, his):
    h.lag = lag; h.hears("listening"); time.sleep(lag); h.set(A, his, "damon"); time.sleep(lag + 0.1); h.hears("idle"); time.sleep(0.6 + 2 * lag); assert h.v == {A: his, B: 57, C: 29}


def test_he_asks_for_a_volume_during_it(h):
    h.hears("listening"); haact.call("media_player", "volume_set", {"volume_level": 0.5}, entities=[A], path="fast"); assert h.v == {A: 50, B: 57, C: 29}; h.hears("idle"); time.sleep(0.6); assert h.v == {A: 50, B: 57, C: 29}


def test_it_pauses_meanwhile(h):
    """Its level comes back, and nothing starts to play."""
    h.hears("listening"); h.st[A] = "paused"; h.hears("idle"); time.sleep(0.4); assert h.v == OWN and h.st[A] == "paused"


def test_the_group_is_never_remembered_at_the_dip(h):
    volumes._keep(G, 0.7); h.hears("listening"); time.sleep(0.6); assert volumes.last(G) == 0.7 and volumes.last(A) in (None, 0.7); h.hears("idle"); time.sleep(0.6); assert volumes.last(G) == pytest.approx(0.7)


def test_one_that_cannot_be_reached_does_not_stop_the_others(h):
    h.fail.add(B); h.hears("listening"); assert h.v == {A: 28, B: 57, C: 12}; h.fail.clear(); h.hears("idle"); time.sleep(0.8); assert h.v == OWN


def test_a_long_answer_keeps_all_of_them_down(h, monkeypatch):
    monkeypatch.setenv("OMI_DUCK_MAX_S", "0.5"); h.hears("listening"); h.hears("processing"); time.sleep(0.2); h.hears("responding"); time.sleep(1.2); assert h.v == {A: 28, B: 23, C: 12}; h.hears("idle"); time.sleep(0.5); assert h.v == OWN


def test_a_restart_while_they_are_down(h):
    h.hears("listening"); saved = duck._file().read_text(); duck.reset(); duck._file().write_text(saved); assert duck.recover() == 3; time.sleep(0.8); assert h.v == OWN
