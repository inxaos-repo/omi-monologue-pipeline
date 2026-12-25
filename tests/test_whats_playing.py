"""2026-12-25 10:39: "What's playing?" said "Spotify isn't playing anything." while Music Assistant played in that very room."""
import pytest

from omi_pipeline import haact, media, responder, room, status
from test_one_queue import DOWN, FEED, LOFT, M, SP, TV, house, ma  # noqa: F401
from test_room import env  # noqa: F401

PINE, PE, PHONE = "pinevoice", "voice-pe", "omi-phone"
Q = "What's playing?"


def ask(dev=PINE, q=Q):
    return status.answer(status.classify(q), device=dev)


@pytest.fixture
def loft(house):  # noqa: F811
    """As it was: Music Assistant on the loft's player, Spotify idle without a source."""
    house.group("idle"); house.s[TV]["state"] = "off"; house.s[SP].update(state="idle"); house.s[SP]["attributes"].update(source=None, media_title=None)
    house.s[LOFT] = ma("playing", "up0009", "Loft Receiver (Music Assistant)", 0.7, media_title="Next Song", media_artist="Some Band")
    return house


@pytest.mark.parametrize("dev,said", [(PINE, "It's Next Song by Some Band."), (PHONE, "It's Next Song by Some Band, in the loft."), (PE, "It's Next Song by Some Band, in the loft.")])
@pytest.mark.parametrize("sp", [("idle", None), ("playing", FEED), ("paused", FEED)])
def test_music_assistant_in_the_room(loft, dev, said, sp):
    loft.s[SP]["state"], loft.s[SP]["attributes"]["source"] = sp
    assert ask(dev) == said


def test_the_group_is_one_place(house):
    house.s[TV]["state"] = "off"
    assert ask(PINE) == ask(PHONE) == "It's I Found You, downstairs."


def test_spotify_itself(loft):
    loft.s[LOFT]["state"] = "idle"; loft.s[SP].update(state="playing"); loft.s[SP]["attributes"].update(source="Onkyo TX-NR686 ED2853", media_title="Direct Song", media_artist="Her")
    assert ask(PHONE) == "It's Direct Song by Her, in the loft." and ask(PINE) == "It's Direct Song by Her."
    loft.s[SP]["attributes"]["source"] = "Pixel 10 Pro"
    assert ask(PINE) == "It's Direct Song by Her, on the Pixel 10 Pro."


def test_the_own_room_comes_first(house):
    house.s[TV]["state"] = "off"; house.s[LOFT] = ma("playing", "up0009", "Loft Receiver (Music Assistant)", 0.7, media_title="Next Song")
    assert ask(PINE) == "Here it's Next Song. Downstairs it's I Found You."
    assert set(ask(PHONE).split(". ")) >= {"Downstairs it's I Found You"} or "Downstairs it's I Found You." in ask(PHONE)


@pytest.mark.parametrize("why", ["nothing", "only a tv", "no title", "home assistant is down"])
def test_never_a_negative(loft, monkeypatch, why):
    if why == "no title":
        loft.s[LOFT]["attributes"]["media_title"] = None
    else:
        loft.s[LOFT]["state"] = "idle"
    if why == "only a tv":
        loft.s[TV]["state"] = "playing"; loft.s[SP]["state"] = "paused"; loft.s[SP]["attributes"].update(source="Pixel", media_title="Old Song")
    if why == "home assistant is down":
        def down(*a, **k):
            raise OSError("x")
        monkeypatch.setattr(haact, "states", down)
    assert ask(PINE) is None  # the agent answers


def test_paused(loft):
    loft.s[LOFT]["state"] = "paused"
    assert ask(PINE) == "Paused: Next Song by Some Band." and ask(PHONE) == "Paused: Next Song by Some Band, in the loft."


@pytest.mark.parametrize("q,kind", [("Is the music playing?", "spotify"), ("Is it still playing?", "spotify"), ("What song is this?", "spotify"), ("What is this song", "spotify"), ("Is it on?", "entity"), ("Is that off?", "entity")])
def test_which_questions(q, kind):
    assert (status.classify(q) or {}).get("kind") == kind


@pytest.mark.parametrize("cmd", ["pause", "next"])
def test_a_queue_and_spotify_elsewhere_are_not_guessed(house, cmd):
    """It used to take Spotify, always."""
    house.s[SP]["attributes"]["source"] = "Pixel 10 Pro"; house.s[TV]["state"] = "off"
    r = media.execute({"cmd": cmd}, device=PHONE)
    assert not r["ok"] and "2 places" in r["spoken"] and house.moved() == []
