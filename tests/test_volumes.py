"""Each player keeps its own last volume (Damon, 2026-12-25): 60 on the Loft receiver, 75 downstairs. Only levels he really used are remembered."""
import json
import threading
import time

import pytest

from omi_pipeline import duck, musicmove, volumes
from test_music_move import RX, SP, go, house  # noqa: F401
from test_one_queue import DOWN, LOFT  # noqa: F401
from test_room import env  # noqa: F401


@pytest.fixture(autouse=True)
def mem(monkeypatch, tmp_path):
    monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path)); monkeypatch.setenv("OMI_VOLUME_SETTLE_S", "0.05"); volumes.reset(); NOW.clear(); duck._known.clear()
    monkeypatch.setattr(duck, "_getter", NOW.get); yield tmp_path / "volumes.json"; volumes.reset(); NOW.clear()


NOW = {}  # what Home Assistant shows at this moment


def see(v, e=RX, state="on"):
    NOW[e] = {"entity_id": e, "state": state, "attributes": {"volume_level": v}}
    volumes.on_state({"entity_id": e, "new_state": {"state": state, "attributes": {"volume_level": v}}})


def until(f, s=2):
    end = time.time() + s
    while not f() and time.time() < end:
        time.sleep(0.01)
    return f()


def test_what_he_sets_is_remembered_and_survives_a_restart(mem):
    see(0.75); see(0.6, DOWN); assert until(lambda: volumes.last(RX) == 0.75 and volumes.last(DOWN) == 0.6)
    volumes.reset(); assert volumes.last(RX) == 0.75 and set(json.loads(mem.read_text())) == {RX, DOWN}


def test_only_what_stays(mem):
    for v in (0.5, 0.55, 0.6):  # turning the knob
        see(v)
    assert until(lambda: volumes.last(RX) == 0.6); see(0.8); see(0.6); time.sleep(0.15); assert volumes.last(RX) == 0.6  # an announcement over it


def test_a_dip_and_an_announcement_are_not_his(monkeypatch):
    see(0.7); assert until(lambda: volumes.last(RX) == 0.7); monkeypatch.setitem(duck._dips, RX, {"entity": RX, "orig": 0.7, "level": 0.14, "holders": {"pinevoice"}})
    see(0.14); time.sleep(0.15); see(0.8); time.sleep(0.15); assert volumes.last(RX) == 0.7
    duck._dips.pop(RX); see(0.7); time.sleep(0.15); assert volumes.last(RX) == 0.7


@pytest.mark.parametrize("off", ["off", "standby", "unavailable"])
def test_switched_off_during_a_dip(monkeypatch, off):
    """The reviewer's case: 0.75 became 0.15."""
    see(0.75); assert until(lambda: volumes.last(RX) == 0.75); monkeypatch.setitem(duck._dips, RX, {"entity": RX}); see(0.15); time.sleep(0.12)
    see(0.15, state=off); duck._dips.pop(RX); assert until(lambda: RX not in volumes._seen); assert volumes.last(RX) == 0.75
    see(0.75); time.sleep(0.12); see(0.6); assert until(lambda: volumes.last(RX) == 0.6)  # and it goes on learning


def test_a_dip_whose_end_was_missed():
    see(0.75); assert until(lambda: volumes.last(RX) == 0.75); see(0.15); NOW[RX]["attributes"]["volume_level"] = 0.75; time.sleep(0.15); assert volumes.last(RX) == 0.75 and RX not in volumes._seen


def test_when_home_assistant_does_not_answer():
    see(0.5); NOW.clear(); time.sleep(0.15); assert volumes.last(RX) is None and not volumes._seen


def test_the_careful_start_is_not_his_level(mem):
    volumes._keep(RX, 0.9); volumes.given(RX, 0.75); see(0.75); time.sleep(0.15); assert volumes.last(RX) == 0.9
    volumes.reset(); see(0.76); time.sleep(0.15); assert volumes.last(RX) == 0.9  # also after a restart
    see(0.8); assert until(lambda: volumes.last(RX) == 0.8); see(0.75); assert until(lambda: volumes.last(RX) == 0.75)  # his own 75 counts


def test_a_careful_start_with_nothing_remembered(mem):
    volumes.given(RX, 0.75); see(0.75); time.sleep(0.15); assert volumes.last(RX) is None; volumes.reset(); assert volumes.last(RX) is None and json.loads(mem.read_text())[RX]["given"] == 0.75


def test_what_he_sets_during_a_dip_counts_afterwards(monkeypatch):
    monkeypatch.setitem(duck._dips, RX, {"entity": RX}); see(0.5); time.sleep(0.12); assert volumes.last(RX) is None
    duck._dips.pop(RX); assert until(lambda: volumes.last(RX) == 0.5)


@pytest.mark.parametrize("where", ["moving", "watching"])
def test_a_move_is_not_his(monkeypatch, where):
    lv = type("L", (), {"before": {RX: 0.6}})(); w = threading.Event()
    monkeypatch.setattr(musicmove, "_moving", [lv] if where == "moving" else []); monkeypatch.setattr(musicmove, "_watching", (w, lv) if where == "watching" else None)
    see(0.9); time.sleep(0.12); assert volumes.last(RX) is None


@pytest.mark.parametrize("state,v", [("off", 0.4), ("unavailable", 0.4), ("on", None), ("on", True)])
def test_no_level(state, v):
    see(v, state=state); time.sleep(0.1); assert volumes.last(RX) is None


@pytest.mark.parametrize("junk", ["", "[]", '{"a": 1}', '{"media_player.x": {"level": 7, "t": 1}}'])
def test_a_broken_file(mem, junk):
    mem.write_text(junk); assert volumes.last("media_player.x") is None; see(0.3); assert until(lambda: volumes.last(RX) == 0.3)


# --- moves
@pytest.mark.parametrize("his,after,end", [(0.75, 0.9, 0.75), (0.75, 0.3, 0.75), (0.9, 0.95, 0.75), (None, 0.9, 0.7125), (None, 0.3, 0.3)])
def test_the_loft_receiver_that_was_off(house, his, after, end):  # noqa: F811
    if his is not None:
        volumes._keep(RX, his)
    house.s[RX]["attributes"]["volume_level"] = None; house.loud = {RX: after}; assert house.run("move the music to the loft")["ok"] and house.s[RX]["attributes"]["volume_level"] == end
    assert volumes.last(RX) == his  # over 80 it starts at 75, and his own level isn't forgotten


def test_what_is_on_counts_not_what_is_remembered(house):  # noqa: F811
    volumes._keep(RX, 0.5); house.s[RX]["attributes"]["volume_level"] = 0.79; house.loud = {RX: 0.3}; assert house.run("move the music to the loft")["ok"] and house.s[RX]["attributes"]["volume_level"] == 0.79
