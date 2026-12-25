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
