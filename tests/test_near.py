"""The music around the Voice PE goes down while he talks to Bob, always in small steps, and comes back. Off without "near". 2026-12-25 19:56: "skip" was heard as
"Cheers." with music at 70. A fake house; no real speaker."""
import json
import threading
import time

import pytest
from test_room import env  # noqa: F401

from omi_pipeline import duck, haact, ledger, media, near, room, volumes

PE, SAT = "voice-pe", "assist_satellite.pe"
A, B, C, G = "media_player.a", "media_player.b", "media_player.c", "media_player.group"
HIS = {A: 70, B: 57, C: 29}


class House:
    def __init__(self): self.v = dict(HIS); self.st = dict.fromkeys((A, B, C, G), "playing"); self.muted, self.sat, self.log, self.lag, self.down, self.n = set(), "idle", [], 0.0, False, 0

    def get(self, e):
        if e == SAT: return {"entity_id": e, "state": self.sat, "attributes": {}}
        if e == G: return {"entity_id": G, "state": self.st[G], "attributes": {"volume_level": max(self.v.values()) / 100, "group_members": [A, B, C]}}
        return {"entity_id": e, "state": self.st[e], "attributes": {"volume_level": self.v[e] / 100, "is_volume_muted": e in self.muted}} if e in self.v else None

    def set(self, e, n, by="bob"):
        self.v[e] = n; self.log.append((by, e, n)); s = [{"entity_id": x, "new_state": self.get(x)} for x in (e, G)]
        tell = lambda: [media.on_state(d) for d in s]  # noqa: E731
        threading.Timer(self.lag, tell).start() if self.lag else tell()

    def call(self, domain, svc, data, target):
        if self.down: raise OSError("gone")
        ents = target["entity_id"]
        if svc == "volume_set": [self.set(e, int(data["volume_level"] * 100)) for x in ents for e in ((A, B, C) if x == G else (x,))]  # cuts off
        return {}

    def hears(self, new, wait=0.35):
        old, self.sat = self.sat, new; self.n += 1; room.on_satellite({"entity_id": SAT, "old_state": {"state": old}, "new_state": {"state": new, "context": {"id": f"c{self.n}"}}}); time.sleep(wait)

    def steps(self, e): return [n for by, x, n in self.log if x == e and by == "bob"]


@pytest.fixture
def h(monkeypatch, tmp_path, env):  # noqa: F811
    x = House(); near.reset(); duck.reset(); room.reset(); volumes.reset(); ledger.reset()
    for k, v in {"OMI_ROOM_SPEAKERS": json.dumps({PE: {"satellite": SAT, "near": [A, B, C], "near_to": 0.4, "near_ms": 50}}), "OMI_INTAKE_DIR": str(tmp_path), "OMI_TELEMETRY_DIR": str(tmp_path / "t"), "OMI_DUCK": "1", "OMI_HASS_URL": "http://ha", "OMI_HASS_TOKEN": "t", "OMI_ROOM_VOICE": "{}"}.items(): monkeypatch.setenv(k, v)
    monkeypatch.setattr(haact, "_default_call", x.call); monkeypatch.setattr(duck, "_getter", x.get); monkeypatch.setattr(near, "HOLD_S", 0.2); monkeypatch.setattr(near, "RETRY_S", (0.2,)); x.tmp = tmp_path
    yield x
    near.reset(); duck.reset(); room.reset()


def at(h, v, s=4):
    end = time.time() + s
    while h.v != v and time.time() < end: time.sleep(0.02)
    time.sleep(0.15); return h.v == v


def low(h): return at(h, {A: 28, B: 23, C: 12})


@pytest.mark.parametrize("lag", [0, 0.3])
def test_down_and_each_back_to_its_own(h, lag):
    h.lag = lag; h.hears("listening", 0.6); assert low(h); h.hears("processing", 0.1); h.hears("responding", 0.1); assert low(h); h.hears("idle", 1.2 + lag); assert at(h, HIS) and not near._low and not (h.tmp / "near.json").exists()


def test_never_one_big_jump(h):
    h.hears("listening", 0.6); h.hears("idle", 1.2)
    for e in (A, B, C):
        w = [HIS[e], *h.steps(e)]; assert len(w) > 4 and max(abs(a - b) for a, b in zip(w, w[1:])) <= 9, w


def test_he_says_nothing(h): h.hears("listening", 0.5); h.hears("idle", 1.2); assert at(h, HIS)


def test_a_short_word_is_over_before_it_is_down(h): h.hears("listening", 0.08); h.hears("idle", 1.3); assert at(h, HIS)


def test_bob_listens_on_after_his_answer(h):
    h.hears("listening", 0.5); h.hears("idle", 0.05); h.hears("listening", 0.5); assert low(h) and h.steps(A).count(28) == 1; h.hears("idle", 1.2); assert at(h, HIS)


def test_called_again_while_it_comes_up(h):
    h.hears("listening", 0.5); h.hears("idle", 0.3); h.hears("listening", 0.6); assert low(h); h.hears("idle", 1.3); assert at(h, HIS)


def test_the_speaker_never_says_it_is_done(h, monkeypatch): monkeypatch.setattr(near, "MOST_S", 0.8); h.hears("listening", 2.2); assert at(h, HIS)


@pytest.mark.parametrize("lag", [0, 0.2])
@pytest.mark.parametrize("when", [0.06, 0.12, 0.6])
@pytest.mark.parametrize("to", [15, 45, 90])
def test_his_hand_wins(h, when, to, lag):
    h.lag = lag; h.hears("listening", when); h.set(A, to, "damon"); time.sleep(1.1); h.hears("idle", 1.4); assert at(h, {**HIS, A: to}), h.log


def test_his_hand_while_it_comes_up(h): h.hears("listening", 0.5); h.hears("idle", 0.32); h.set(A, 90, "damon"); time.sleep(1.5); assert at(h, {**HIS, A: 90})


def test_the_whole_group_by_hand(h):
    h.hears("listening", 0.1); assert low(h); [h.set(e, n, "damon") for e, n in ((A, 50), (B, 40), (C, 20))]; h.hears("idle", 1.2); assert at(h, {A: 50, B: 40, C: 20})


def test_his_level_is_one_we_have_just_passed(h):
    """70, 63, 56, 49, ...: he sets 49 when it is at 28."""
    h.hears("listening", 0.1); assert low(h); h.set(A, 49, "damon"); time.sleep(0.8); h.hears("idle", 1.2); assert at(h, {**HIS, A: 49})


def test_an_old_report_is_not_his_hand(h):
    h.hears("listening", 0.1); assert low(h); media.on_state({"entity_id": A, "new_state": {"entity_id": A, "state": "playing", "attributes": {"volume_level": 0.49}}}); time.sleep(0.8); h.hears("idle", 1.2); assert at(h, HIS)


def test_the_way_back_fails_and_is_tried_again(h): h.hears("listening", 0.1); assert low(h); h.down = True; h.hears("idle", 0.9); assert low(h); h.down = False; time.sleep(1.5); assert at(h, HIS)


def test_the_way_down_fails(h):
    o = h.call; k = [0]
    def call(*a):
        k[0] += 1
        if 4 < k[0] < 9: raise OSError("gone")
        return o(*a)
    haact._default_call = call; h.hears("listening", 1.8); h.hears("idle", 1.2); assert at(h, HIS)


def test_only_what_plays_and_is_not_muted(h):
    h.st[B] = "paused"; h.muted.add(C); h.hears("listening", 0.5); assert at(h, {A: 28, B: 57, C: 29}); h.hears("idle", 1.2); assert at(h, HIS)


def test_paused_meanwhile(h): h.hears("listening", 0.1); assert low(h); h.st.update({A: "paused", B: "paused", C: "paused"}); h.hears("idle", 0.8); assert at(h, HIS)


def test_muted_meanwhile_it_comes_back_with_the_sound(h):
    h.hears("listening", 0.1); assert low(h); h.muted.add(A); h.hears("idle", 1.2); assert at(h, {**HIS, A: 28}); h.muted.clear(); time.sleep(1.2); assert at(h, HIS)


@pytest.mark.parametrize("e,to,want", [(A, 0.9, {**HIS, A: 90}), (G, 0.2, dict.fromkeys(HIS, 20))])
def test_a_volume_he_asks_for(h, e, to, want):
    h.hears("listening", 0.1); assert low(h); haact.call("media_player", "volume_set", {"volume_level": to + 0.002}, entities=[e], path="fast", device=PE); h.hears("idle", 1.2); assert at(h, want)


def test_louder_counts_from_his_level(h):
    h.hears("listening", 0.1); assert low(h); near.release(); assert at(h, HIS); time.sleep(0.8); assert at(h, HIS)


def test_a_restart_in_the_middle(h):
    h.hears("listening", 0.12); o = json.loads((h.tmp / "near.json").read_text()); near.reset(); time.sleep(0.2); (h.tmp / "near.json").write_text(json.dumps(o)); assert h.v != HIS and near.recover() == 3; time.sleep(1.2); assert at(h, HIS) and not (h.tmp / "near.json").exists()


def test_a_restart_and_he_changed_it_since(h):
    h.hears("listening", 0.5); o = (h.tmp / "near.json").read_text(); near.reset(); h.v[A] = 90; (h.tmp / "near.json").write_text(o); near.recover(); time.sleep(1.2); assert at(h, {**HIS, A: 90})


def test_the_low_level_is_never_remembered_as_his(h): h.hears("listening", 0.1); assert low(h); assert duck.leftover(A, 0.28) and duck.leftover(G, 0.28) and duck._playing.__name__; h.hears("idle", 1.2); assert not near.low(A)


def test_the_phone_does_not_turn_it_down_twice(h, monkeypatch):
    monkeypatch.setattr(duck, "_playing", lambda p=None: h.get(A)); h.hears("listening", 0.5); duck.on_wake("omi-phone", 5).join(); assert low(h) and not duck._dips; duck.on_turn_end("omi-phone"); h.hears("idle", 1.2); assert at(h, HIS)


def test_the_phones_dip_comes_first(h, monkeypatch):
    monkeypatch.setattr(duck, "_playing", lambda p=None: h.get(A)); duck.on_wake("omi-phone", 5).join(); mine = h.v[A]; h.hears("listening", 0.5); assert at(h, {A: mine, B: 23, C: 12}); h.hears("idle", 1.2); duck.restore("omi-phone"); assert at(h, HIS)


@pytest.mark.parametrize("how", ["no near", "no duck", "test"])
def test_off(h, monkeypatch, how):
    if how == "no near": monkeypatch.setenv("OMI_ROOM_SPEAKERS", json.dumps({PE: {"satellite": SAT}}))
    if how == "no duck": monkeypatch.setenv("OMI_DUCK", "0")
    if how == "test": near.listening(PE + "-test")
    else: h.hears("listening", 0.4)
    assert at(h, HIS) and h.log == []


def test_its_steps_leave_the_receivers_dip_alone(h, monkeypatch):
    """The phone has turned down something else: our own steps aren't a volume command by him."""
    h.v["media_player.rx"] = 60; h.st["media_player.rx"] = "playing"; monkeypatch.setattr(duck, "_playing", lambda p=None: h.get("media_player.rx")); duck.on_wake("omi-phone", 5).join(); down = h.v["media_player.rx"]; assert down < 60
    h.hears("listening", 0.8); assert h.v["media_player.rx"] == down; h.hears("idle", 1.5); assert h.v["media_player.rx"] == down
