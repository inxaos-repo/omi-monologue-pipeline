"""One brain: the same sentence takes the same shortcut and gets the same answer from the phone, the pendant, the loft's speaker and the living
room's. Each goes in by its own door: the phone and pendant as transcribed pieces, the speakers as finished text."""
import json
import time

import pytest

from omi_pipeline import followup, haact, recent, responder, room, trivia, turns
from test_one_queue import DOWN, LOFT, RX, SAT, SP, TV, House, ma, house, until  # noqa: F401
from test_room import env  # noqa: F401

PHONE, PENDANT, PINE, PE = "omi-phone", "pendant", "pinevoice", "voice-pe"
WAYS = [PHONE, PENDANT, PINE, PE]
SAME = ["What's playing?", "Is the music playing?", "Pause my music.", "Resume my music.", "Skip this song.", "Previous track.", "Move my music to the loft.", "Move my music to the bedroom.",
        "Turn off the office light.", "Is the office light on?", "What time is it?", "What is the capital of Peru?"]


@pytest.fixture
def home(house, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("OMI_ONE_BRAIN", "*"); monkeypatch.setenv("OMI_ACTION_SPEAK_WAIT_S", "3"); monkeypatch.setenv("OMI_TELEMETRY_DIR", str(tmp_path / "tel"))
    monkeypatch.setenv("OMI_ROOM_SPEAKERS", json.dumps({PINE: {"satellite": SAT, "name": "Loft", "player": LOFT, "music": "loft"}, PE: {"satellite": SAT, "name": "living room"}}))
    house.s[TV]["state"] = "off"; house.s["light.office"] = {"state": "on", "attributes": {"friendly_name": "Office light"}}
    house.s["media_player.bed_ma"] = ma("idle", "bed", "Bedroom Speakers", 0.3)
    monkeypatch.setattr(responder, "enabled", lambda: True); monkeypatch.setattr(followup, "enabled", lambda: False); monkeypatch.setattr(trivia, "answer", lambda q: "It's noon." if "time is it" in q.lower() else None)
    monkeypatch.setattr(responder, "_hold_s", lambda w: 0)
    for d in (responder._done, responder._acked, responder._inflight, responder._first):
        d.clear()
    turns.reset()
    return house


class Agent:
    def __init__(self): self.asked = []

    def answer(self, q, ctx, dev):
        self.asked.append(q); return "The agent's answer."


def through(home, way, q, monkeypatch, tmp_path, pieces=None):
    """-> (which shortcut, what was said, what Home Assistant was told)."""
    from omi_pipeline import musicmove
    be, said, recs = Agent(), [], []
    monkeypatch.setattr(responder, "backend", lambda *a, **k: be, raising=False)
    real = responder.handle
    monkeypatch.setattr(responder, "handle", lambda d, w, b=None: recs.append(real(d, w, be)) or recs[-1])
    monkeypatch.setattr(musicmove.time, "sleep", lambda s, z=time.sleep: z(min(s, 0.002)))
    if way in (PINE, PE):
        r = room.run(way, q, be=be); said.append(r["text"])
    else:
        monkeypatch.setattr(responder, "_say", lambda d, t, *a, **k: said.append(t))
        arch = tmp_path / f"a{time.time_ns()}"; arch.mkdir(); t = time.time() - 8
        for i, p in enumerate(pieces or [q]):
            extra = {"turn": True, "wake_ms": int(t * 1000), "eou": i == len(pieces or [q]) - 1} if way == PHONE else {}
            fn = f"omi-omi-phone-{time.strftime('%Y%m%d-%H%M%S', time.localtime(t + 2 * i))}.chunk.json"
            (arch / fn).write_text(json.dumps({"device": PHONE, "start": t + 2 * i, "end": t + 2 * i + 1.9, "transcript": ("Hey Bob. " if i == 0 else "") + p, "received_at": t + 2 * i + 2, **extra})); recent.note(arch, fn)
        responder.check(arch, be=be); until(lambda: recs, 6)
    until(lambda: recs, 6)
    did = [(e, s, {k: v for k, v in d.items() if k != "entity_id"}) for e, s, d in home.calls if s != "announce"]
    # what is said while it is still being done is for a speaker only
    return recs[0]["kind"], [x for x in said if x and not x.startswith("Moving the music")], did


@pytest.mark.parametrize("q", SAME)
def test_the_same_from_everywhere(home, monkeypatch, tmp_path, q):
    import copy
    start, got = copy.deepcopy(home.s), {}
    for way in WAYS:
        home.s.clear(); home.s.update(copy.deepcopy(start)); home.calls.clear()
        for d in (responder._done, responder._acked, responder._inflight, responder._first):
            d.clear()
        from omi_pipeline import duck, media, musicmove
        duck.reset(); media.remember(None); musicmove._busy.clear(); musicmove._moving.clear(); room.reset(); turns.reset()
        with monkeypatch.context() as m:
            got[way] = through(home, way, q, m, tmp_path)
    if q.startswith("Move my music"):  # a speaker says at once that it is moving, the phone what came of it
        got = {w: (k, [], d) for w, (k, s, d) in got.items()}
    assert all(g == got[PHONE] for g in got.values()), got
    assert (got[PHONE][0] in ("status", "media", "music_move", "ha", "fast")) == ("capital" not in q), got[PHONE]


@pytest.mark.parametrize("q", ["Turn it up.", "Turn it down.", "Volume 40."])
def test_volume_in_a_room_with_a_receiver_is_that_receiver(home, monkeypatch, tmp_path, q):
    """Intended: at the loft's speaker "louder" is the loft, also while the music plays downstairs. The others agree with each other."""
    import copy
    from omi_pipeline import duck
    start, got = copy.deepcopy(home.s), {}
    for way in WAYS:
        home.s.clear(); home.s.update(copy.deepcopy(start)); home.calls.clear(); duck.reset(); room.reset(); turns.reset()
        for d in (responder._done, responder._acked, responder._inflight, responder._first):
            d.clear()
        with monkeypatch.context() as m:
            got[way] = through(home, way, q, m, tmp_path)
    assert got[PHONE] == got[PENDANT] == got[PE] and {k[0] for k in got.values()} == {"media"}
    assert [c[0] for c in got[PHONE][2]] == [DOWN] and [c[0] for c in got[PINE][2]] == [RX]


def test_the_intended_differences(home, monkeypatch, tmp_path):
    """The own room comes first where a speaker has one; everything else is asked of the whole house."""
    home.s[LOFT] = ma("playing", "up0009", "Loft Receiver (Music Assistant)", 0.3, media_title="Next Song")
    with monkeypatch.context() as m:
        k, said, did = through(home, PINE, "Pause my music.", m, tmp_path)
    assert (k, did) == ("media", [(LOFT, "media_pause", {})])
    home.s[LOFT]["state"] = "playing"; home.calls.clear()
    for way in (PE, PHONE):
        with monkeypatch.context() as m:
            k, said, did = through(home, way, "Pause my music.", m, tmp_path)
        assert k == "media" and did == [] and "2 places" in said[0], way


@pytest.mark.parametrize("pieces", [["Turn off", "the office light."], ["What's", "playing?"], ["Move my music", "to the loft."]])
def test_a_sentence_the_phone_sends_in_pieces(home, monkeypatch, tmp_path, pieces):
    with monkeypatch.context() as m:
        k, _, _ = through(home, PHONE, "", m, tmp_path, pieces)
    assert k in ("ha", "status", "music_move")
