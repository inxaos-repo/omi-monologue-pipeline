"""Rooms with one speaker, "patio" alone, and the media room's receiver under Music Assistant's own name. Names as Home Assistant shows them; fakes only."""
import pytest

from omi_pipeline import musicmove
from test_music_move import go
from test_one_queue import DOWN, LOFT, SP, house, ma  # noqa: F401
from test_room import env  # noqa: F401

NAMES = {"media_player.kitchen_ma": "Kitchen display", "media_player.office_ma": "Office speaker", "media_player.garage_ma": "Garage Mini", "media_player.patio_ma": "Patio Speakers", "media_player.hall_down_ma": "Downstairs Hallway speaker",
         "media_player.hall_up_ma": "Upstairs Hallway speaker", "media_player.master_ma": "Master Bedroom speaker", "media_player.bath_ma": "Master Bathroom Mini", "media_player.mr_mini_ma": "Media Room Mini",
         "media_player.mr_ma": "Media Room Receiver Media Room Receiver (Music Assistant)", "media_player.hp_ma": "House and Patio", "media_player.bed_ma": "Bedroom Speakers", "media_player.whole_ma": "Whole House"}


@pytest.fixture
def rooms(house):  # noqa: F811
    for i, (e, n) in enumerate(NAMES.items()):
        house.s[e] = ma("idle", f"r{i}", n, 0.3)
    return house


@pytest.mark.parametrize("said,to", [
    ("the kitchen", "kitchen"), ("the office", "office"), ("the garage", "garage"), ("the patio", "patio"), ("the patio speakers", "patio"), ("the downstairs hallway", "hall_down"), ("the upstairs hall", "hall_up"), ("the master bedroom", "master"),
    ("the bathroom", "bath"), ("the media room mini", "mr_mini"), ("the media room", "mr"), ("the house and patio", "hp"), ("the bedroom", "bed"), ("the whole house", "whole"), ("everywhere", "whole")])
def test_the_queue_goes_to_the_player_he_named(rooms, said, to):
    r = musicmove.execute(go(f"Move my music to {said}."), device="omi-phone", get_state=rooms.get, sleep=lambda s: None)
    assert r["ok"] and rooms.moved() == [(f"media_player.{to}_ma", "transfer_queue", {"source_player": DOWN, "auto_play": True})]


@pytest.mark.parametrize("q,name", [("Move my music to the loft.", "the loft"), ("Move my music downstairs.", None), ("Put my music on downstairs", "downstairs"), ("Move the music upstairs", None), ("Play my music in the kitchen", "the kitchen")])
def test_the_old_places_mean_what_they_did(q, name):
    assert (musicmove.classify(q) or {}).get("name") == name


@pytest.mark.parametrize("q", ["Put it in the kitchen.", "Take this to the garage.", "Send it to the office.", "Move my music to the living room.", "Move my music to the hallway.", "Move my music to the kitch", "Play in the garage"])
def test_not_guessed(q):
    assert musicmove.classify(q) is None


def test_two_players_with_one_name_are_not_guessed(rooms):
    rooms.s["media_player.kitchen_two"] = ma("idle", "x", "Kitchen display", 0.3)
    r = musicmove.execute(go("Move my music to the kitchen."), device="omi-phone", get_state=rooms.get, sleep=lambda s: None)
    assert not r["ok"] and rooms.moved() == [] and "can't reach the kitchen" in r["spoken"]


def test_a_room_comes_on_no_louder_than_it_was(rooms):
    rooms.loud = {"media_player.kitchen_ma": 0.9}
    r = musicmove.execute(go("Move my music to the kitchen."), device="omi-phone", get_state=rooms.get, sleep=lambda s: None)
    assert r["ok"] and rooms.s["media_player.kitchen_ma"]["attributes"]["volume_level"] <= 0.3


def test_spotify_itself_goes_through_music_assistant_there(rooms, monkeypatch):
    rooms.group("idle"); rooms.s[SP]["attributes"].update(source="Pixel", media_title="Forever"); monkeypatch.setattr(musicmove, "playlist_uri", lambda n: None)
    r = musicmove.execute(go("Move my music to the kitchen."), device="omi-phone", get_state=rooms.get, sleep=lambda s: None)
    assert r["ok"] and [c[:2] for c in rooms.calls if c[1] == "play_media"] == [("media_player.kitchen_ma", "play_media")]


# --- review: the media room could start loud
MR, OFF = "media_player.mr_ma", "I can't see how loud"


def run(rooms, q, dev="omi-phone"):
    return musicmove.execute(go(q), device=dev, get_state=rooms.get, sleep=lambda s: None)


def spotify_on_the_phone(rooms, monkeypatch):
    rooms.group("idle"); rooms.s[SP]["attributes"].update(source="Pixel", source_list=["Pixel"], media_title="Forever"); monkeypatch.setattr(musicmove, "playlist_uri", lambda n: None)


@pytest.mark.parametrize("route", ["queue", "spotify"])
def test_an_unknown_level_that_cannot_be_switched_on_is_refused(rooms, monkeypatch, route):
    rooms.s[MR]["state"] = "off"; rooms.s[MR]["attributes"]["volume_level"] = None; rooms.loud = {MR: 0.9}
    if route == "spotify":
        spotify_on_the_phone(rooms, monkeypatch)
    r = run(rooms, "Move my music to the media room.")
    assert not r["ok"] and r["spoken"].startswith(OFF) and "Turn it on first" in r["spoken"]
    assert [c for c in rooms.calls if c[1] not in ("volume_set",)] == []  # nothing stopped, started or switched on; a receiver that can: test_carry_on.py


@pytest.mark.parametrize("missing,state,ok", [(None, "idle", True), ("one", "off", False), ("one", "unavailable", True)])
def test_a_group_with_a_speaker_that_shows_no_level(rooms, missing, state, ok):
    """Whole House itself is off and has no level; its members do."""
    w = rooms.s["media_player.whole_ma"]; w["state"] = "off"; w["attributes"].update(volume_level=None, group_members=["media_player.kitchen_ma", "media_player.office_ma"])
    if missing:
        rooms.s["media_player.office_ma"]["state"] = state; rooms.s["media_player.office_ma"]["attributes"]["volume_level"] = None
    r = run(rooms, "Move my music to the whole house.")
    assert r["ok"] == ok and (ok or r["spoken"].startswith(OFF) and rooms.moved() == [])


def test_the_loft_has_a_usual_level_and_goes_as_before(rooms):
    from test_one_queue import RX
    rooms.s[RX]["attributes"]["volume_level"] = None
    assert run(rooms, "Move my music to the loft.")["ok"]


# --- small ones after #140
def test_on_the_patio_and_the_media_rooms_name(rooms):
    from omi_pipeline import media, status
    rooms.s["media_player.tv"]["state"] = "off"
    ask = lambda: status.playing("omi-phone", [s for s in rooms.all() if s["entity_id"] not in off])  # noqa: E731
    from test_one_queue import TV
    off = {TV}; rooms.group("idle"); rooms.s[SP]["state"] = "idle"
    for e, said in (("media_player.patio_ma", "It's A, on the patio."), (MR, "It's A, in the media room."), ("media_player.hp_ma", "It's A, in the house and patio.")):
        rooms.s[e]["state"] = "playing"; rooms.s[e]["attributes"].update(media_title="A", media_artist=None)
        assert ask() == said
        rooms.s[e]["state"] = "idle"
    rooms.s[MR]["state"] = "playing"; rooms.s["media_player.patio_ma"]["state"] = "playing"
    assert media.several(rooms.all()) in ("Music is playing in 2 places: Media Room Receiver and Patio Speakers. Tell me which one.", "Music is playing in 2 places: Patio Speakers and Media Room Receiver. Tell me which one.")


@pytest.mark.parametrize("age,asks", [(0, False), (musicmove.SETTLE_S + 1, True)])
def test_pause_right_after_a_move(rooms, age, asks):
    """The old group still says "playing" for a moment."""
    from omi_pipeline import media
    assert run(rooms, "Move my music to the kitchen.")["ok"]
    rooms.group("playing"); rooms.s["media_player.media_room_tv_ma"]["state"] = "off"; rooms.calls.clear(); musicmove._moved["t"] -= age
    r = media.execute({"cmd": "pause"}, device="omi-phone")
    assert ("2 places" in r["spoken"]) == asks and [c[:2] for c in rooms.calls] == ([] if asks else [("media_player.kitchen_ma", "media_pause")])


def test_music_started_elsewhere_after_the_move_counts(rooms):
    from omi_pipeline import media
    assert run(rooms, "Move my music to the kitchen.")["ok"]
    rooms.s["media_player.patio_ma"]["state"] = "playing"
    assert "2 places" in media.execute({"cmd": "pause"}, device="omi-phone")["spoken"]
