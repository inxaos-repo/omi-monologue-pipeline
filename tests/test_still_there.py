"""12:59:16, Loft: only the phone woke; his last words there were 3 min 35 s old, so "Skipped." came from the phone. He stays in the Loft for longer only if everything says so: his
music plays there, the motion sensor there has just seen somebody, and nobody has moved on the way out. Unsure = the phone, never an empty room."""
import json
import time
from datetime import datetime, timezone

import pytest

from omi_pipeline import aloud, haact, where
from test_room import env  # noqa: F401
from test_stuck_receiver import OMI, PINE, make  # noqa: F401

M, G = "binary_sensor.loft_motion", "binary_sensor.stairs"


@pytest.fixture
def at(make, monkeypatch):  # noqa: F811
    """at(last words s ago, motion (state, s ago), way out (state, s ago)) -> the room."""
    p = make(54); monkeypatch.setenv("OMI_WHERE_STAY", json.dumps({"Loft": {"motion": M, "left": [G]}})); monkeypatch.setattr(where, "_away", lambda: False); st = {}; o = haact.state_of
    monkeypatch.setattr(haact, "state_of", lambda e: st.get(e) if e.startswith("binary_sensor.") else o(e))
    def go(words, motion, out=("off", 9999), kind="request", room="Loft", more=()):
        now = time.time(); where.reset(); [st.update({e: {"state": s, "last_changed": datetime.fromtimestamp(now - a, timezone.utc).isoformat()} if s else {}}) for e, (s, a) in ((M, motion), (G, out))]
        for k, r, a in [(kind, room, words), *more]: where.note("pinevoice", k, r, t=now - a)
        return (where.guess(OMI, now - 1, now, now) or {}).get("room")
    go.p = p; return go


@pytest.mark.parametrize("words,motion", [(215, ("on", 5)), (215, ("off", 30)), (1080, ("off", 20)), (1080, ("on", 60))])
def test_still_in_the_loft(at, words, motion): assert at(words, motion) == "Loft"


@pytest.mark.parametrize("words,motion,out", [
    (250, ("off", 20), ("on", 3)), (250, ("off", 20), ("off", 10)),   # 12-25, 4:10 after his last words, on his way out
    (250, ("off", 60), ("off", 9999)), (1244, ("off", 1173), ("off", 1100)),  # 12-26 07:36, he had left
    (1300, ("on", 5), ("off", 9999)), (215, ("on", 900), ("off", 9999)), (215, ("off", 230), ("off", 9999)),  # too long ago; a sensor that hangs; nothing since his words
    (215, ("unavailable", 5), ("off", 9999)), (215, (None, 0), ("off", 9999)), (215, ("on", 5), ("unavailable", 9999))])
def test_unsure_is_the_phone(at, words, motion, out): assert at(words, motion, out) != "Loft"


def test_words_elsewhere_count_more(at): assert at(215, ("on", 5), more=[("request", "Living Room", 200)]) != "Loft"
def test_no_music_there(at): at.p.state = "paused"; assert at(215, ("on", 5)) != "Loft"
def test_a_room_he_only_named(at): assert at(215, ("on", 5), kind="named") != "Loft"
def test_he_is_away(at, monkeypatch): monkeypatch.setattr(where, "_away", lambda: True); assert at(215, ("on", 5)) != "Loft"
def test_without_the_setting_as_before(at, monkeypatch): monkeypatch.delenv("OMI_WHERE_STAY"); assert at(215, ("on", 5)) != "Loft" and at(170, ("off", 999)) == "Loft"
