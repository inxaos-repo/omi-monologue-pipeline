"""2026-12-26 10:13: he came home, his phone had played 50 songs in the car through Music Assistant. "Move my music to the loft" took an old Spotify session and said
"moved". And the way back: to his phone. A fake Music Assistant and a fake house; nothing real is asked or told."""
import time

import pytest
from test_music_move import FEED, LOFT, RX, SP, TRACK, env, house  # noqa: F401

from omi_pipeline import maqueues, media, musicmove

PHONE, PQ, LQ = "media_player.my_phone", "pq", "lq"


class MA:
    """Music Assistant's queues. A transfer takes everything along, unless `loses`, `restarts` or `other` says otherwise."""
    def __init__(self, house):
        self.h, self.q, self.told, self.down, self.fails, self.loses, self.restarts, self.other, self.silent = house, {}, [], False, None, 0, False, False, False

    def add(self, qid, name, items=0, state="idle", ago=300.0, index=23, at=196.0, song="Ascend", available=True, track="abc"):
        self.q[qid] = {"queue_id": qid, "display_name": name, "available": available, "state": state, "items": items, "ended": False, "current_index": index if items else None, "elapsed_time": at if items else 0,
                       "elapsed_time_last_updated": time.time() - (0 if state == "playing" else ago),
                       "current_item": {"name": f"Someone - {song}", "duration": 260, "media_item": {"name": song, "uri": f"spotify--x://track/{track}"}} if items else None}
        return self.q[qid]

    def ask(self, command, timeout=4, **a):
        if self.down: raise OSError("down")
        if command == "player_queues/all": return [dict(q) for q in self.q.values()]
        self.told.append((command, a))
        if self.fails: raise OSError(self.fails)
        if command == "player_queues/transfer":
            x, y = self.q[a["source_queue_id"]], self.q[a["target_queue_id"]]
            y.update({k: x[k] for k in ("current_item", "current_index")}, items=x["items"] - self.loses, elapsed_time=0 if self.restarts else x["elapsed_time"], elapsed_time_last_updated=time.time())
            if self.other: y.update(current_index=0, current_item={"name": "Other", "duration": 200, "media_item": {"name": "Other"}})
            x.update(items=0, current_item=None, current_index=None, state="idle"); self._plays(y)
        elif command == "player_queues/play": self._plays(self.q[a["queue_id"]])
        else: raise AssertionError(command)

    def _plays(self, q):
        if self.silent: return
        q["state"] = "playing"; e = {LQ: LOFT, PQ: PHONE}.get(q["queue_id"])
        if e in self.h.s: self.h.s[e]["state"] = "playing"


@pytest.fixture
def ma(house, monkeypatch):  # noqa: F811
    m = MA(house); monkeypatch.setenv("OMI_MA_URL", "http://ma.invalid"); monkeypatch.setenv("OMI_MA_TOKEN", "t"); monkeypatch.setattr(maqueues, "ask", m.ask); monkeypatch.setattr(media, "_last", {}); musicmove._moved.clear()
    m.add(LQ, "Loft Receiver"); m.add("dq", "The Downstairs"); house.s[SP].update(state="idle"); house.s[SP]["attributes"].update(source=None, media_title=None, media_content_id=None, media_playlist=None)
    m.phone = lambda state="idle": house.s.update({PHONE: {"state": state, "attributes": {"app_id": "music_assistant", "mass_player_type": "player", "friendly_name": "My Phone", "volume_level": 0.9}}})
    m.spotify = lambda state, song="Ascend", track="abc", ago=60: (house.s[SP].update(state=state), house.s[SP]["attributes"].update(source="Pixel", media_title=song, media_content_id=f"spotify:track:{track}", media_position_updated_at=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - ago))))
    return m


TO_LOFT = [("player_queues/transfer", {"source_queue_id": PQ, "target_queue_id": LQ, "auto_play": True})]


# --- phone -> room
@pytest.mark.parametrize("ha", [None, "idle", "unavailable"])
@pytest.mark.parametrize("there", [True, False])
def test_the_real_case(house, ma, ha, there):  # noqa: F811
    """Whether Home Assistant shows the phone or not, and also when the app on it has gone."""
    ma.add(PQ, "My Phone", 50, available=there); ma.phone(ha) if ha else None
    r = house.run("Move my music to the loft."); assert r["ok"] and r["spoken"] == "Music moved to the loft." and "note" not in r and ma.told == TO_LOFT
    assert r["queue"] == {"songs": 50, "of": 50, "song": "Ascend", "checked": True} and house.did("select_source", "media_play") == []  # Spotify isn't touched
    assert house.s[RX]["attributes"]["volume_level"] <= 0.7


def test_without_it_the_fault_is_there(house, ma, monkeypatch):  # noqa: F811
    monkeypatch.delenv("OMI_MA_TOKEN"); ma.add(PQ, "My Phone", 50); house.run("move my music to the loft"); assert ma.told == [] and (SP, "select_source") in house.did()


@pytest.mark.parametrize("state", ["playing", "paused"])
def test_the_same_song_in_spotify_the_queue_wins(house, ma, state):  # noqa: F811
    ma.add(PQ, "My Phone", 50, song="The Island (Remix)", track="zz"); ma.spotify(state, "The Island - Remix"); r = house.run("move my music to the loft")
    assert r["ok"] and ma.told == TO_LOFT and house.did("media_pause") == ([(SP, "media_pause")] if state == "playing" else []) and house.did("media_play", "select_source") == []


def test_spotify_plays_something_else(house, ma):  # noqa: F811
    ma.add(PQ, "My Phone", 50); ma.spotify("playing", "Forever", "xyz"); r = house.run("move my music to the loft"); assert r["ok"] and ma.told == [] and (SP, "select_source") in house.did()


@pytest.mark.parametrize("song", ["Ascend", "Forever"])
def test_an_abandoned_queue_never_beats_what_plays(house, ma, song):  # noqa: F811
    ma.add(PQ, "My Phone", 50, ago=3 * 86400); ma.spotify("playing", song, "xyz"); r = house.run("move my music to the loft"); assert r["ok"] and ma.told == []


def test_an_abandoned_queue_and_one_that_plays(house, ma):  # noqa: F811
    ma.add(PQ, "My Phone", 50, ago=100); ma.q["dq"].update(ma.add("x", "The Downstairs", 7, "playing", song="B"), queue_id="dq"); del ma.q["x"]
    r = house.run("move my music to the loft"); assert r["ok"] and ma.told[0][1]["source_queue_id"] == "dq" and r["queue"]["of"] == 7


def test_only_an_old_queue_is_asked_about(house, ma):  # noqa: F811
    ma.add(PQ, "My Phone", 50, ago=3 * 86400); r = house.run("move my music to the loft"); assert not r["ok"] and "hours ago" in r["spoken"] and ma.told == [] and house.calls == []


@pytest.mark.parametrize("spotify_ago,wins", [(60, "spotify"), (3000, "queue")])
def test_two_that_have_stopped_the_later_one(house, ma, spotify_ago, wins):  # noqa: F811
    ma.add(PQ, "My Phone", 50, ago=600); ma.spotify("paused", "Forever", "xyz", spotify_ago); r = house.run("move my music to the loft"); assert r["ok"] and bool(ma.told) is (wins == "queue")


def test_two_queues_that_play(house, ma):  # noqa: F811
    ma.add(PQ, "My Phone", 50, "playing"); ma.add("o", "Office speaker", 5, "playing"); r = house.run("move my music to the loft"); assert not r["ok"] and "My Phone and Office speaker" in r["spoken"].replace("Office speaker and My Phone", "My Phone and Office speaker") and ma.told == []


# --- "moved" only after looking
@pytest.mark.parametrize("how,says", [("loses", "but only 40 of the 50 queued songs came along"), ("restarts", "but the song started over"), ("other", "but not at the same song")])
def test_what_did_not_come_along_is_said(house, ma, how, says):  # noqa: F811
    ma.add(PQ, "My Phone", 50); setattr(ma, how, 10 if how == "loses" else True); r = house.run("move my music to the loft"); assert r["ok"] and says in r["spoken"] and "moved" not in r["spoken"] and r["note"] == r["spoken"]


def test_it_could_not_be_checked(house, ma, monkeypatch):  # noqa: F811
    ma.add(PQ, "My Phone", 50); o = ma.ask
    monkeypatch.setattr(maqueues, "ask", lambda c, **a: (_ for _ in ()).throw(OSError()) if ma.told and c.endswith("all") else o(c, **a))
    r = house.run("move my music to the loft"); assert r["ok"] and "couldn't check" in r["spoken"] and "moved" not in r["spoken"] and not r["queue"]["checked"]


def test_the_next_song_began_meanwhile(house, ma):  # noqa: F811
    q = ma.add(PQ, "My Phone", 50, at=255.0); had = {**q, "at": 255.0}; got = {**q, "current_index": 24, "elapsed_time": 3, "current_item": {"name": "N"}}
    assert maqueues.came_along(had, got, 5) is None and "not at the same song" in maqueues.came_along({**had, "at": 100.0}, got, 5)


@pytest.mark.parametrize("spotify", [False, True])
def test_a_transfer_that_fails(house, ma, spotify):  # noqa: F811
    ma.add(PQ, "My Phone", 50); ma.fails = "HTTP 500"; ma.spotify("playing") if spotify else None; r = house.run("move my music to the loft")
    assert not r["ok"] and "couldn't move it to the loft" in r["spoken"] and "still where it was" in r["spoken"] and ("Spotify is paused" in r["spoken"]) is spotify and ma.q[PQ]["items"] == 50


def test_it_arrives_and_does_not_play(house, ma):  # noqa: F811
    ma.add(PQ, "My Phone", 50); ma.silent = True; r = house.run("move my music to the loft"); assert not r["ok"] and "whole queue is there" in r["spoken"] and "moved" not in r["spoken"]


def test_music_assistant_does_not_answer(house, ma):  # noqa: F811
    """As before, with what Home Assistant shows."""
    ma.down = True; ma.spotify("playing", "Forever", "xyz"); assert house.run("move my music to the loft")["ok"] and (SP, "select_source") in house.did()


# --- room -> phone
@pytest.mark.parametrize("text", ["Move my music to my phone.", "move the music to the phone", "move my music to the car", "Hey Bob, move my music to my car", "play my music on my phone", "move my music to my truck"])
def test_to_his_phone(house, ma, text):  # noqa: F811
    ma.phone(); ma.add(PQ, "My Phone"); ma.q[LQ].update(ma.add("x", "Loft Receiver", 50, "playing"), queue_id=LQ); del ma.q["x"]; house.s[LOFT]["state"] = "playing"
    r = house.run(text); assert r["ok"] and r["spoken"] == "Music moved to your phone." and ma.told == [("player_queues/transfer", {"source_queue_id": LQ, "target_queue_id": PQ, "auto_play": True})]
    assert house.did("volume_set") == [] and house.s[PHONE]["attributes"]["volume_level"] == 0.9  # its volume is his


@pytest.mark.parametrize("listed", [True, False])
@pytest.mark.parametrize("ha", [None, "unavailable"])
@pytest.mark.parametrize("spotify", [False, True])
def test_the_phone_is_not_connected(house, ma, listed, ha, spotify):  # noqa: F811
    ma.add(PQ, "My Phone", available=False) if listed else None; ma.phone(ha) if ha else None; ma.q[LQ].update(ma.add("x", "Loft Receiver", 50, "playing"), queue_id=LQ); del ma.q["x"]; ma.spotify("playing", "Forever") if spotify else None
    r = house.run("move my music to my phone"); assert not r["ok"] and "Open the Music Assistant app" in r["spoken"] and ma.told == [] and house.calls == [] and ma.q[LQ]["state"] == "playing"


def test_connected_but_home_assistant_does_not_know_yet(house, ma):  # noqa: F811
    ma.add(PQ, "My Phone"); ma.q[LQ].update(ma.add("x", "Loft Receiver", 50, "playing"), queue_id=LQ); del ma.q["x"]; r = house.run("move my music to my phone"); assert r["ok"] and r["spoken"] == "Music moved to your phone."


def test_already_there_and_paused_there(house, ma):  # noqa: F811
    ma.phone(); ma.add(PQ, "My Phone", 50, "playing"); assert house.run("move my music to my phone")["already"] and ma.told == []
    ma.add(PQ, "My Phone", 50); r = house.run("move my music to my phone"); assert r["ok"] and r["spoken"] == "Playing on your phone." and ma.told == [("player_queues/play", {"queue_id": PQ})]


def test_nothing_to_move_to_the_phone(house, ma):  # noqa: F811
    ma.phone(); ma.add(PQ, "My Phone"); r = house.run("move my music to my phone"); assert not r["ok"] and "can't find any music" in r["spoken"] and house.calls == []


@pytest.mark.parametrize("text", ["send it to my phone", "send this to my phone", "put it on my phone", "switch to my phone", "talk to me on my phone", "answer on my phone", "call my phone", "play it in the car"])
def test_the_phone_he_talks_through_is_something_else(text): assert musicmove.classify(text) is None


def test_the_log_has_no_token_and_the_same_gate(house, ma, monkeypatch):  # noqa: F811
    from omi_pipeline import haact
    seen = []; monkeypatch.setattr(haact, "write", lambda r: seen.append(r) or r); monkeypatch.setenv("OMI_MA_TOKEN", "sekret-1"); ma.add(PQ, "My Phone", 50); house.run("move my music to the loft")
    assert any(x["service"] == "transfer_queue" and x["entities"] == [LOFT] for x in seen) and "sekret-1" not in str(seen)
    ma.add(PQ, "My Phone", 50); ma.add(LQ, "Loft Receiver"); house.s[LOFT]["state"] = "idle"; ma.told.clear(); monkeypatch.setattr(haact, "gate", lambda d, *a, **k: "needs OK" if d == "music_assistant" else None); r = house.run("move my music to the loft"); assert r.get("gated") and ma.told == []


def test_the_feed_is_no_spotify_of_its_own(house, ma):  # noqa: F811
    ma.add(PQ, "My Phone", 50); ma.spotify("playing", "Ascend"); house.s[SP]["attributes"]["source"] = FEED; assert house.run("move my music to the loft")["ok"] and house.did("media_pause") == [] and TRACK


def test_what_the_agent_reads(house, ma):  # noqa: F811
    """10:19: "I can't send music to your phone, only to the house speakers." The places it was given were rooms only."""
    import pathlib
    assert "your phone" in musicmove.target_names() and all(musicmove.target(musicmove._clean(x))["source"] == "My Phone" for x in ("my phone", "phone", "the phone", "his phone", "my car", "the car", "your phone"))
    t = (pathlib.Path(__file__).parent.parent / "mcp/omi-speak-mcp").read_text(); assert "or to his phone" in t and "Spotify" not in str(musicmove.plan(musicmove.target("my phone")))


# --- review of #186
def test_a_failure_beside_an_older_longer_queue(house, ma):  # noqa: F811
    ma.add(PQ, "My Phone", 50); ma.add(LQ, "Loft Receiver", 60, ago=20000); ma.fails = "HTTP 500"; r = house.run("move my music to the loft")
    assert not r["ok"] and "still where it was" in r["spoken"] and "is there now" not in r["spoken"] and "replaced" not in r["spoken"] and media._last == {}


def test_an_error_although_it_arrived(house, ma, monkeypatch):  # noqa: F811
    ma.add(PQ, "My Phone", 50); o = ma.ask

    def ask(c, **a):
        r = o(c, **a)
        if c.endswith("transfer"): raise OSError("timeout")
        return r
    monkeypatch.setattr(maqueues, "ask", ask); assert house.run("move my music to the loft")["spoken"] == "Music moved to the loft."


@pytest.mark.parametrize("ago,queue", [(300, True), (3 * 3600, False)])
def test_the_same_song_hours_ago_does_not_beat_spotify(house, ma, ago, queue):  # noqa: F811
    ma.add(PQ, "My Phone", 50, ago=ago); ma.spotify("playing"); assert house.run("move my music to the loft")["ok"] and bool(ma.told) is queue
