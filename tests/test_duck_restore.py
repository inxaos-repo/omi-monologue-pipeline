"""The music always comes back: a player that reports its volume late, errors, several devices, a restart."""
import json
import threading
import time
from datetime import datetime, timezone

import pytest

from omi_pipeline import duck, haact, media, musicmove, responder, turns

SP, RX = "media_player.spotify_damon", "media_player.receiver"


class Late:
    """HA whose Spotify state shows a new volume only `lag` seconds after the player took it."""

    def __init__(self, vol=0.69, lag=0.0):
        self.real, self.shown, self.lag, self.state = vol, vol, lag, "playing"
        self.calls, self.fail, self.updated, self.touch = [], 0, time.time() - 60, False

    def get(self, e):
        up = time.time() if self.touch else self.updated  # touch: something else (position, track) refreshes the state
        return {"entity_id": e, "state": self.state, "attributes": {"volume_level": self.shown}, "last_updated": datetime.fromtimestamp(up, timezone.utc).isoformat()}

    def call(self, domain, service, data, target):
        e = target["entity_id"]
        self.calls.append((e[0] if isinstance(e, list) else e, service, data.get("volume_level")))
        if self.fail:
            self.fail -= 1
            raise OSError("down")
        if service == "volume_set":
            self.real = v = data["volume_level"]
            def show(): self.shown, self.updated = v, time.time()  # noqa: E704
            threading.Timer(self.lag, show).start() if self.lag else show()
        return {"context": {"id": "c"}}


@pytest.fixture
def ha(monkeypatch, tmp_path):
    for k, v in {"OMI_DUCK": "1", "OMI_TELEMETRY_DIR": str(tmp_path), "OMI_INTAKE_DIR": str(tmp_path), "OMI_HASS_URL": "http://ha", "OMI_HASS_TOKEN": "t"}.items():
        monkeypatch.setenv(k, v)
    duck.reset(); haact.reset()
    h = Late()
    h.file = tmp_path / "ducks.json"
    monkeypatch.setattr(haact, "_default_call", h.call); monkeypatch.setattr(haact, "state_of", h.get); monkeypatch.setattr(haact, "meta", lambda *a, **k: {"media_player.whole_house": {}})
    duck._getter, duck._caller = h.get, h.call
    monkeypatch.setattr(duck, "RETRY_S", (0.05, 0.05, 0.05)); monkeypatch.setattr(duck, "RETRY_LATE_S", 0.05); monkeypatch.setattr(duck, "LOOK_S", (0.1, 0.1, 0.1))
    yield h
    duck.reset()


def until(f, s=2.0):
    end = time.time() + s
    while time.time() < end and not f():
        time.sleep(0.01)
    return f()


def dip(d="omi-phone", n=1):
    duck.on_wake(d, n).join(2)


@pytest.mark.parametrize("touch", [False, True])
def test_the_1020_turn_restores_though_ha_still_shows_the_old_level(ha, touch, monkeypatch):
    monkeypatch.setenv("OMI_DUCK_AUDIBLE_S", "0")  # the wait for the new song has its own tests: test_new_song.py
    ha.lag, ha.touch = 1.0, touch
    dip()
    assert ha.real == 0.14 and ha.shown == 0.69
    haact.call("media_player", "media_next_track", {}, entities=[SP], device="omi-phone")
    assert duck.restore("omi-phone") and ha.real == 0.69


def test_a_dip_right_after_a_restore_does_not_take_the_dip_for_normal(ha):
    ha.lag = 0.3
    dip(); time.sleep(0.35); duck.restore("omi-phone")
    assert ha.shown == 0.14 and ha.real == 0.69
    dip(n=2)
    assert duck.ducked("omi-phone")["orig"] == 0.69
    duck.restore("omi-phone")
    assert ha.real == 0.69


def test_a_level_someone_else_set_is_left_alone(ha):
    for v in (0.4, 0.9):
        ha.real = ha.shown = 0.69; ha.updated = time.time() - 60; duck.reset(); duck._getter, duck._caller = ha.get, ha.call
        dip(n=int(v * 10))
        ha.real = ha.shown = v; ha.updated = time.time() + 1
        assert not duck.restore("omi-phone") and ha.real == v


def test_failed_restore_is_tried_again_and_kept_on_disk(ha):
    dip()
    ha.fail = 2
    assert not duck.restore("omi-phone") and json.loads(ha.file.read_text())[SP]["orig"] == 0.69
    assert until(lambda: ha.real == 0.69) and until(lambda: not ha.file.exists())


def test_dip_that_answers_with_an_error_is_undone(ha):
    def lost(domain, service, data, target):  # it arrived, but the answer didn't
        ha.call(domain, service, data, target)
        if data.get("volume_level") == 0.14:
            raise TimeoutError
        return {}
    duck._caller = lost
    dip()
    assert ha.real == 0.69 and duck.ducked("omi-phone") is None


def test_turn_that_ends_during_the_dip(ha):
    gate = threading.Event()
    def slow(domain, service, data, target):
        if data.get("volume_level") == 0.14:
            gate.wait(2)
        return ha.call(domain, service, data, target)
    duck._caller = slow
    th = duck.on_wake("omi-phone", 1)
    assert until(lambda: duck.ducked("omi-phone"))
    duck.on_turn_end("omi-phone"); gate.set(); th.join(2)
    assert until(lambda: [c[2] for c in ha.calls] == [0.14, 0.69])


def test_two_devices_restore_once_after_the_last(ha):
    dip("omi-phone"); dip("omi-watch")
    assert len(ha.calls) == 1
    duck.restore("omi-phone"); assert ha.real == 0.14
    assert duck.restore("omi-watch") and ha.real == 0.69


def test_restart_in_the_middle_of_a_turn(ha):
    dip()
    duck._dips.clear(); duck._known.clear()
    assert duck.recover() == 1 and ha.real == 0.69 and not ha.file.exists() and duck.recover() == 0
    ha.file.write_text(json.dumps({SP: {"orig": 0.9, "level": 0.18, "t": time.time() - 7200}}))
    assert duck.recover() == 0 and ha.real == 0.69
    ha.file.write_text("{broken"); assert duck.recover() == 0


def test_repeated_wakes_cannot_hold_it_down(ha, monkeypatch):
    dip()
    duck._dips[SP]["t"] -= 59.9
    dip(n=2)
    assert until(lambda: ha.real == 0.69)


@pytest.mark.parametrize("ent,service,data", [(SP, "volume_set", {"volume_level": 0.3}), ("media_player.whole_house", "volume_set", {"volume_level": 0.3}), (SP, "volume_up", {}), (SP, "select_source", {"source": "Loft"})])
def test_a_volume_asked_for_in_the_turn_is_not_undone(ha, ent, service, data):
    dip()
    haact.call("media_player", service, data, entities=[ent], agent="voice", device="omi-phone")
    assert ha.calls[1:] == [(SP, "volume_set", 0.69), (ent, service, data.get("volume_level"))]
    assert not duck.restore("omi-phone") and len(ha.calls) == 3


def test_louder_starts_from_the_real_level(ha, monkeypatch):
    ha.lag = 0.3
    dip(); time.sleep(0.35)  # HA shows the dip now, and still does right after the restore
    monkeypatch.setattr(haact, "states", lambda **k: [ha.get(SP)])
    r = media.execute({"cmd": "volume_up"}, device="omi-phone")
    assert r["ok"] and ha.real == pytest.approx(0.74)


def test_room_change_restores_the_old_room_first(ha, monkeypatch):
    dip()
    ha.state = "idle"
    musicmove.execute({"action": "music_move", **musicmove.target("loft")}, device="omi-phone", get_state=lambda e: ha.get(e), caller=lambda *a, **k: {}, sleep=lambda s: None)
    assert ha.calls[1] == (SP, "volume_set", 0.69)


@pytest.mark.parametrize("how", ["error", "nothing to say", "silent mode"])
def test_every_end_without_speech_restores(ha, monkeypatch, how):
    dip()
    def end(*a):
        if how == "error":
            raise RuntimeError("boom")
        return {"kind": "delegated" if how == "silent mode" else "suppressed"}
    monkeypatch.setattr(responder, "_handle", end)
    monkeypatch.setattr(responder.mode, "speech_allowed", lambda: how != "silent mode")
    try:
        responder.handle("omi-phone", {})
    except RuntimeError:
        pass
    assert until(lambda: ha.real == 0.69)


def test_an_answer_still_to_come_keeps_the_music_low(ha, monkeypatch):
    dip()
    monkeypatch.setattr(responder, "_handle", lambda *a: {"kind": "delegated"})
    monkeypatch.setattr(responder.mode, "speech_allowed", lambda: True)
    responder.handle("omi-phone", {}); time.sleep(0.1)
    assert ha.real == 0.14
    turns.start("omi-phone", {"detected_at": time.time(), "chunk": "c"}, time.time()); turns.end("omi-phone", "played")
    assert until(lambda: ha.real == 0.69)


def sets(ha): return [c[2] for c in ha.calls]  # noqa: E704


def test_a_player_that_ignores_the_restore_gets_it_once_more(ha, capsys):
    dip()
    real, n = ha.call, []
    def deaf(domain, service, data, target):  # HA says yes, the player does nothing the first time
        n.append(1)
        return {} if len(n) == 1 else real(domain, service, data, target)
    duck._caller = deaf
    assert duck.restore("omi-phone") and ha.real == 0.14
    assert until(lambda: ha.real == 0.69) and not time.sleep(0.3) and "is back at 0.69" in capsys.readouterr().out
    assert len(n) == 2


def test_a_player_that_never_comes_back_is_reported_not_hammered(ha, capsys):
    dip()
    n = []
    duck._caller = lambda *a: n.append(1) or {}
    duck.restore("omi-phone"); time.sleep(1.2)
    assert len(n) == 2 and "NOT confirmed back" in capsys.readouterr().out


def test_slow_ha_is_not_told_twice(ha):
    ha.lag = 0.2
    dip(); time.sleep(0.25); duck.restore("omi-phone"); time.sleep(0.8)
    assert sets(ha) == [0.14, 0.69]


@pytest.mark.parametrize("by_hand", [0.16, 0.12, 0.3])
def test_a_small_change_by_hand_during_the_dip_stays(ha, by_hand):
    dip()
    ha.real = ha.shown = by_hand; ha.updated = time.time() + 1
    assert not duck.restore("omi-phone") and ha.real == by_hand


def test_down_by_hand_to_the_dip_level_after_a_restore_stays_down(ha):
    dip(); duck.restore("omi-phone")
    assert until(lambda: duck._known[SP]["seen"])
    ha.real = ha.shown = 0.14; ha.updated = time.time() + 1
    time.sleep(0.4)
    assert ha.real == 0.14
    duck._known[SP]["at"] -= 16  # sooner than that it can't be told from a stale reading
    dip(n=2)
    assert duck.ducked("omi-phone")["orig"] == 0.14
    duck.restore("omi-phone")
    assert ha.real == 0.14


def test_volume_command_right_after_a_restore_is_not_touched_by_the_check(ha):
    dip(); duck.restore("omi-phone")
    haact.call("media_player", "volume_set", {"volume_level": 0.14}, entities=[SP], agent="voice", device="omi-phone")
    time.sleep(0.5)
    assert sets(ha) == [0.14, 0.69, 0.14]


def test_ha_down_for_long_keeps_the_dip(ha):
    dip()
    ha.fail = 12  # far more than RETRY_S
    duck.restore("omi-phone"); time.sleep(0.35)
    assert SP in json.loads(ha.file.read_text())
    assert until(lambda: ha.real == 0.69, 3) and until(lambda: not ha.file.exists())


def test_player_missing_after_ha_came_back_is_waited_for(ha):
    dip(); ha.state = "unavailable"
    assert not duck.restore("omi-phone") and SP in json.loads(ha.file.read_text())
    ha.state = "playing"
    assert until(lambda: ha.real == 0.69)


def test_an_old_dip_is_given_up(ha):
    dip(); duck._dips[SP]["t"] -= 3700; ha.fail = 99
    duck.restore("omi-phone"); time.sleep(0.2)
    assert not ha.file.exists() and len(ha.calls) == 2


def test_a_brief_return_to_the_dip_level_is_not_taken_for_normal(ha):
    dip(); duck.restore("omi-phone")
    assert until(lambda: duck._known[SP]["seen"])
    ha.shown = 0.14; ha.updated = time.time() + 1  # the player is at 0.69; HA shows the old level once more
    dip(n=2)
    assert duck.ducked("omi-phone")["orig"] == 0.69
    ha.shown = ha.real
    duck.restore("omi-phone")
    assert ha.real == 0.69
