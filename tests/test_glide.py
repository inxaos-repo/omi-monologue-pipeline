"""A volume he asks for, as a fade, up or down. His knob in the middle of it has the last word, also when Home Assistant tells us late."""
import json
import os
import threading
import time

import pytest

from omi_pipeline import duck, haact, media, volumes
from test_fade import LAGS, PINE, p, turns  # noqa: F401
from test_room import env  # noqa: F401
from test_stuck_receiver import DAMON, MA, RX, make, until, wake  # noqa: F401

CONF = {"Loft": {**DAMON["Loft"], "fade": 4, "fade_ms": 30, "ask_ms": 1000}}


@pytest.fixture
def g(p, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OMI_ROOM_VOICE", json.dumps(CONF)); monkeypatch.setenv("OMI_VOLUME_STEPS", json.dumps({RX: 80})); return p


def start(p, n):
    p.n = p.shown = n; volumes._keep(RX, n / 80); p.hist.clear()


def ask(n, ent=RX):
    return haact.call("media_player", "volume_set", {"volume_level": n / 80}, entities=[ent], path="fast")


@pytest.mark.parametrize("a,b,least,most", [(58, 30, .5, 1.1), (20, 60, .7, 1.2), (30, 40, .2, .6), (60, 20, .7, 1.2)])
@pytest.mark.parametrize("lag", LAGS)
def test_in_small_steps(g, a, b, least, most, lag):
    start(g, a); g.lag = lag; t = time.time(); r = ask(b); took = g.t[-1] - g.t[0]; got = [n for _, n in g.hist]
    assert r["ok"] and g.n == b and least * .6 < took < most and max(abs(x - y) for x, y in zip([a] + got, got)) <= 4 and got == sorted(got, reverse=b < a)
    assert g.t[0] - t < 0.1 and (lag > 1 or r["shows"][RX] == b / 80); time.sleep(1 + lag); assert g.n == b and volumes.last(RX) == pytest.approx(b / 80)


@pytest.mark.parametrize("b", [57, 56, 60])
def test_one_or_two_steps_go_at_once(g, b):
    ask(b); assert g.hist == [("bob", b)]


def test_without_the_setting(p):  # noqa: F811
    ask(20); assert p.hist == [("bob", 20)]


@pytest.mark.parametrize("what", ["paused", "off", "muted", "group"])
def test_one_step_where_nothing_is_heard_or_a_group(g, monkeypatch, what):
    if what == "paused": g.state = "paused"
    if what == "off": g.rx = "off"
    real = g.get
    if what in ("muted", "group"): monkeypatch.setattr(duck, "_getter", lambda e: (lambda s: {**s, "attributes": {**s["attributes"], **({"is_volume_muted": True} if what == "muted" else {"group_members": [RX, "media_player.b"]})}})(real(e)))
    ask(20); assert g.hist == [("bob", 20)]


# --- his knob
PAIRS = [(53, 21), (21, 53), (41, 67), (67, 41), (10, 11), (47, 45), (72, 9)]


@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("at,every", [(0.07, 0.06), (0.3, 0.2), (0.85, 0.1)])
@pytest.mark.parametrize("his", PAIRS if os.environ.get("OMI_TEST_ALL") else PAIRS[:4])
@pytest.mark.parametrize("a,b", [(20, 60), (60, 20)])
def test_two_turns(g, lag, at, every, his, a, b):
    """In the middle, at the end, and after the last step has gone out. The last turn stays, whatever of ours was on its way."""
    start(g, a); g.lag = lag; th = turns(g, at, his, every); ask(b); th.join(); time.sleep(0.8 + 3 * lag); assert g.n == his[-1]
    time.sleep(0.8); assert g.n == his[-1] and volumes.last(RX) == pytest.approx(his[-1] / 80, abs=0.0126)


@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("clicks", [1, 3, 25])
@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("a,b", [(20, 60), (60, 20)])
def test_clicks(g, lag, clicks, sign, a, b):
    """Single steps from wherever it is: it ends where he let go."""
    start(g, a); g.lag = lag; end = []
    def click():
        time.sleep(0.1)
        for _ in range(clicks): n = max(5, min(75, g.n + sign)); g.steps(n); end[:] = [n]; time.sleep(0.03)
    th = threading.Thread(target=click); th.start(); ask(b); th.join(); time.sleep(0.8 + 3 * lag); assert g.n == end[0]


def test_a_turn_to_one_of_our_steps_is_remembered(g):
    start(g, 20); th = turns(g, 0.9, [52], 0); ask(60); th.join(); time.sleep(1); assert g.n == 52 and volumes.last(RX) == pytest.approx(52 / 80)


def test_he_is_told(g, monkeypatch):
    start(g, 20); th = turns(g, 0.15, [35], 0); r = ask(60); th.join(); assert r["ok"] and r["by_hand"] and "himself" in r["note"] and g.n == 35


def test_the_words(monkeypatch, g):
    st = {"entity_id": RX, "state": "on", "attributes": {"volume_level": .25, "friendly_name": "Loft"}}; monkeypatch.setattr(media, "resolve", lambda *a, **k: st); start(g, 40)
    r = media.execute({"cmd": "volume_set", "level": 40}, room_player=RX); assert r["ok"] and r["spoken"] and "still shows" not in r["spoken"]
    monkeypatch.setattr(haact, "call", lambda *a, **k: {"ok": True, "shows": {RX: .25}}); assert "still shows 20" in media.execute({"cmd": "volume_set", "level": 60}, room_player=RX)["spoken"]
    monkeypatch.setattr(haact, "call", lambda *a, **k: {"ok": True, "by_hand": True}); assert "turned it yourself" in media.execute({"cmd": "volume_set", "level": 60}, room_player=RX)["spoken"]


# --- together with the dip
@pytest.mark.parametrize("lag", [0.0, 0.4])
@pytest.mark.parametrize("at", [0.1, 0.5, 0.9])
def test_he_speaks_during_it(g, lag, at):
    """What he asked for is finished first, then the music goes down, and comes back to the new level."""
    start(g, 58); g.lag = lag; th = threading.Thread(target=ask, args=(40,)); th.start(); time.sleep(at); wake(); th.join(); time.sleep(0.3); assert g.n == 30; duck.on_turn_end(PINE); time.sleep(1.2 + lag); assert g.n == 40


@pytest.mark.parametrize("lag", [0.0, 0.4])
def test_asked_while_the_music_is_down(g, lag):
    start(g, 58); g.lag = lag; wake(); time.sleep(0.2 + lag); ask(44); duck.on_turn_end(PINE); time.sleep(1.2 + lag); assert g.n == 44 and max(n for _, n in g.hist) == 58


def test_a_second_command_right_after(g):
    start(g, 20); ths = [threading.Thread(target=ask, args=(n,)) for n in (60, 30)]; ths[0].start(); time.sleep(0.2); ths[1].start(); [t.join() for t in ths]; time.sleep(0.5); assert g.n == 30


def test_a_refused_step(g, monkeypatch):
    real, n = duck._set, [0]
    monkeypatch.setattr(duck, "_set", lambda *a: n.__setitem__(0, n[0] + 1) or (False if n[0] == 2 else real(*a))); start(g, 20); assert ask(60)["ok"] and g.n == 60


def test_a_player_that_counts_in_percent(g, monkeypatch):
    """Listed in OMI_FADE. It cuts 0.57 down to 56."""
    monkeypatch.setenv("OMI_FADE", json.dumps({"media_player.x": {"fade": 8, "fade_ms": 60, "ask_ms": 1000}})); v = [70]; seen = []
    st = lambda: {"entity_id": "media_player.x", "state": "playing", "attributes": {"volume_level": v[0] / 100}}  # noqa: E731
    monkeypatch.setattr(duck, "_getter", lambda e: st())
    def call(d, s, data, t): v[0] = int(data["volume_level"] * 100); seen.append(v[0]); duck.on_level({"entity_id": "media_player.x", "new_state": st()}); return {}
    monkeypatch.setattr(haact, "_default_call", call); r = haact.call("media_player", "volume_set", {"volume_level": 0.3}, entities=["media_player.x"], path="fast")
    assert r["ok"] and not r.get("by_hand") and len(seen) >= 5 and v[0] == 30 and seen == sorted(seen, reverse=True)
