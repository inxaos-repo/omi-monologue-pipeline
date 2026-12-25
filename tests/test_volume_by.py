"""2026-12-25: "Increase the Loft Receiver Volume by 10." took 23 s and ten calls; and a dip put a stale level back on the receiver."""
import json
import time

import pytest

from omi_pipeline import duck, haact, ledger, media, musicmove, responder
from test_speakers import LOFT, MA, PE, RX, SP, TV, agent, fed, loft  # noqa: F401

PHONE, ONKYO = "omi-phone", "Onkyo TX-NR686 ED2853"


@pytest.fixture
def house(fed, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OMI_VOLUME_STEPS", json.dumps({RX: 80})); media._last_by.clear(); media._asked.clear()
    monkeypatch.setattr(musicmove, "TARGETS", [(p, src, vol and (RX, vol[1]), n) for p, src, vol, n in musicmove.TARGETS])
    yield fed
    media._last_by.clear(); media._asked.clear()


def say(q, dev=PHONE):
    c = media.classify(q)
    assert c, q
    return media.execute(c, device=dev)


@pytest.mark.parametrize("q", ["Increase the Loft Receiver Volume by 4.", "Turn it up by 4", "Turn it up four steps, please.", "Can you turn the volume on the receiver up by 4?", "Volume up 4.", "Raise the volume in the loft by 4 notches", "Make it 5 percent louder."])
def test_one_call_on_the_receivers_own_scale(house, q):
    put, st, calls = house
    st[RX] = ("on", 0.5); put()
    r = say(q)
    assert r["ok"] and calls == [(RX, "volume_set", 0.55)]


def test_by_ten_is_ten_and_the_most(house):
    put, st, calls = house
    st[RX] = ("on", 0.5); put()
    r = say("Increase the Loft Receiver Volume by 10.")
    assert calls == [(RX, "volume_set", 0.625)] and r["spoken"] == "Up 10 steps."
    for q in ("Turn it up by 50.", "Turn it up by 15.", "Turn it up by 40 percent."):  # from 63 of 80, 50 was full volume
        st[RX] = ("on", 0.7875); put(); calls.clear()
        r = say(q)
        assert calls == [(RX, "volume_set", 0.9125)] and r["spoken"].endswith("the most in one go. Say it again to go higher."), q


@pytest.mark.parametrize("q,lvl,said", [
    ("Volume 40.", 0.5, "Volume 40."), ("Set the volume to 40 percent.", 0.4, "Volume 40 percent."), ("Turn it up to 36.", 0.45, "Volume 36."), ("Set the loft receiver volume to 40.", 0.5, "Volume 40."),
    ("Volume 45.", 0.55, "I stopped at 44. Say it again to go higher."), ("Volume 70 percent.", 0.55, "I stopped at 55 percent. Say it again to go higher."), ("Volume half.", 0.5, "Volume 50 percent."),
    ("Volume 100.", 0.55, "I stopped at 44. Say it again to go higher."), ("Turn it up.", 0.5, "Volume 40."), ("Turn it down.", 0.35, "Volume 28."), ("Volume 20.", 0.25, "Volume 20.")])
def test_a_bare_number_is_the_one_on_the_display(house, q, lvl, said):
    put, st, calls = house
    st[RX] = ("on", 0.45); put()
    assert say(q)["spoken"] == said and calls == [(RX, "volume_set", lvl)]


@pytest.mark.parametrize("q,lvl,said", [("Volume 40.", 0.4, "Volume 40."), ("Volume 40 percent.", 0.4, "Volume 40."), ("Turn it up by 10.", 0.6, "Volume 60."), ("Turn it down by 21.", 0.291, "Volume 29.")])
def test_elsewhere_it_is_per_cent(house, q, lvl, said):
    put, st, calls = house
    put(MA, "idle"); put(SP, "idle"); put(TV, "playing", app_id="youtube"); st[TV] = ("playing", 0.5); calls.clear()
    assert say(q)["spoken"] == said and calls == [(TV, "volume_set", lvl)]


@pytest.mark.parametrize("now,q,lvl,said", [
    (0.5, "Turn it down by 10.", 0.375, "Down 10 steps."), (0.05, "Turn it down by 10.", 0.0, "Down 4 steps."), (0.975, "Turn it up by 5.", 1.0, "Up 2 steps."), (0.5, "Turn it up by one.", 0.5125, "Up 1 step."),
    (0.5, "Turn it up by 5 percent.", 0.55, "Volume 55 percent."), (1.0, "Turn it up by 5.", 1.0, "It's as loud as it goes."), (0.0, "Turn it down by 5.", 0.0, "It's at zero already.")])
def test_levels_and_words(house, now, q, lvl, said):
    put, st, calls = house
    st[RX] = ("on", now); put()
    assert say(q)["spoken"] == said and calls == [(RX, "volume_set", lvl)]


def test_every_step_survives_the_cut(monkeypatch):
    """Home Assistant cuts the number off after times 80, so 0.6999 would be a step short."""
    monkeypatch.setenv("OMI_VOLUME_STEPS", json.dumps({"media_player.x": 80}))
    for k in range(80):
        assert int(media._plan_by({"by": 1, "unit": "step"}, "media_player.x", k / 80)[1]["volume_level"] * 80) == k + 1


def test_another_ten(house):
    put, st, calls = house
    st[RX] = ("on", 0.3); put()
    assert media.classify("Another 10.") is None  # of what?
    say("Increase the loft receiver volume by 4."); say("Another 4."); say("4 more")
    assert [c[2] for c in calls] == [0.35, 0.4, 0.45]
    say("Another 4 down."); assert calls[-1][2] == 0.4
    say("Another 4"); assert calls[-1][2] == 0.35
    r = say("Another 4.", dev=PE); assert not r["ok"] and len(calls) == 5  # said in another room
    media._last_by["t"] -= media.AGAIN_S + 1
    assert media.classify("Another 10.") is None


@pytest.mark.parametrize("q", ["Turn it up to 50.", "Turn up the heat by 2.", "Turn it up 2 degrees.", "Raise the kitchen lights by 10.", "Increase the TV volume by 10.", "Turn the loft up by 10.", "Lower the thermostat by 3.", "How do I turn it up by 10?",
                               "Turn it down by 0.", "Skip 10.", "Another 10 minutes.", "Add 10 more eggs.", "Decrease the bedroom volume by 5.", "Turn up the volume by 10 pm."])
def test_what_is_not_this(house, q):
    media._last_by.update(dir=1, unit="step", target="", device=PHONE, t=time.time())
    assert (media.classify(q) or {}).get("cmd") != "volume_by"


def test_the_old_commands_are_as_they_were(house):
    for q, c in (("Turn it up.", {"cmd": "volume_up"}), ("Volume 40.", {"cmd": "volume_set", "level": 40}), ("Quieter.", {"cmd": "volume_down"})):
        assert media.classify(q) == c


def test_it_needs_no_agent_and_waits_for_the_number(house):
    f = lambda *p: (responder.fast_intent({"question": " ".join(p), "parts": list(p)}) or {}).get("cmd")  # noqa: E731
    assert f("Increase the loft receiver volume by 10.")["cmd"] == "volume_by" and f("Turn it up", "by 10.")["by"] == 10 and f("Turn it up")["cmd"] == "volume_up"
    assert f("Turn it up", "I love this song")["cmd"] == "volume_up"


def test_the_receiver_is_off(house):
    put, st, calls = house
    st[RX] = ("off", None); put()
    r = say("Increase the loft receiver volume by 5.")
    assert not r["ok"] and r["spoken"] == "That receiver is off." and calls == []


def test_a_dip_neither_undoes_it_nor_is_undone(house, monkeypatch):
    """The level to start from is the real one, and what comes after, the end of the turn and the time limit, leaves the new one alone."""
    monkeypatch.setenv("OMI_DUCK_MAX_S", "0.3")
    put, st, calls = house
    st[RX] = ("on", 0.5); put()
    duck.on_wake(PHONE, 7).join(2)
    assert st[RX][1] == 0.1
    say("Turn it up by 4.")
    assert st[RX][1] == 0.55 and [c[2] for c in calls] == [0.1, 0.5, 0.55]
    duck.on_turn_end(PHONE); time.sleep(1.2)
    assert st[RX][1] == 0.55
    duck.on_wake(PHONE, 8).join(2); duck.on_turn_end(PHONE)
    end = time.time() + 2
    while st[RX][1] != 0.55 and time.time() < end:
        time.sleep(0.02)
    assert st[RX][1] == 0.55


# --- the stale level: 18:22:06 receiver at 0.6 after the move, 18:22:13 Spotify still said 0.49, dipped and "restored" to that
@pytest.fixture
def direct(house):
    put, st, calls = house
    st[RX], st[SP] = ("on", 0.6), ("playing", 0.49); put(MA, "idle"); put(SP, "playing", source=ONKYO)
    return house


@pytest.mark.parametrize("dev", [PHONE, PE])
def test_a_dip_with_spotify_on_the_receiver_uses_the_receivers_level(direct, dev):
    _, st, calls = direct
    duck.on_wake(dev, 7).join(2); duck.on_turn_end(dev)
    end = time.time() + 2
    while len(calls) < 2 and time.time() < end:
        time.sleep(0.02)
    assert calls == [(RX, "volume_set", 0.12), (RX, "volume_set", 0.6)] and st[SP][1] == 0.49


@pytest.mark.parametrize("q,lvl", [("Turn it up.", 0.65), ("Turn it down.", 0.5), ("Volume 52.", 0.65), ("Turn it up by 4.", 0.65)])
def test_louder_counts_from_the_receiver_too(direct, q, lvl):
    _, _, calls = direct
    say(q)
    assert calls == [(RX, "volume_set", lvl)]


@pytest.mark.parametrize("src", ["Pixel", None])
def test_spotify_elsewhere_keeps_its_own_level(direct, src):
    put, _, calls = direct
    put(SP, "playing", source=src); calls.clear()
    say("Turn it up.")
    assert [c[0] for c in calls] == [SP]


def test_a_receiver_that_is_off_is_not_dipped(direct):
    put, st, calls = direct
    st[RX] = ("off", None); put(SP, "playing", source=ONKYO); calls.clear()
    duck.on_wake(PHONE, 7).join(2)
    assert calls == []


# --- the agent
def test_the_agent_cannot_step_past_the_limit(house):
    put, st, calls = house
    st[RX] = ("on", 0.5); put()
    got = [agent("media_player.volume_up", [RX])["ok"] for _ in range(10)]  # as at 18:23:31, all in one second
    assert got == [True] * 8 + [False] * 2 and len(calls) == 8
    ledger.admit("omi-wake", PHONE, "a bit louder please", key="n1")  # he asks again
    assert agent("media_player.volume_up", [RX])["ok"]
    assert all(agent("media_player.volume_up", [TV])["ok"] for _ in range(12)) and all(agent("media_player.volume_up", [RX], agent="main")["ok"] for _ in range(12))


def test_the_agent_can_see_the_level_also_during_a_dip(house):
    put, st, calls = house
    st[RX] = ("on", 0.5); put(TV, "playing")
    see = lambda: next(r for r in haact.search("rx", "media_player") if r["entity_id"] == RX)["volume_level"]  # noqa: E731
    assert see() == 0.5
    duck.on_wake(PHONE, 7).join(2)
    assert st[RX][1] == 0.1 and see() == 0.5
    r = {x["entity_id"]: x for q in ("rx", "tv", "loft", "ma") for x in haact.search(q, "media_player")}
    assert r[RX]["volume_steps"] == 80 and "40 of 80" in r[RX]["volume_note"] and "40 = volume_level 0.5, by 10 = 0.125" in r[RX]["volume_note"]
    assert r[MA]["volume_is_set_on"] == RX and "volume_level" not in r[MA] and r[TV]["volume_steps"] == 100


NAMES = [RX, MA, SP]


@pytest.mark.parametrize("names", [[RX], [MA], [SP], NAMES])
def test_the_agents_steps_count_for_the_device_not_the_name(house, names):
    """28 calls went through by changing between the three names."""
    put, st, calls = house
    st[RX] = ("on", 0.4); put(MA, "idle"); put(SP, "playing", source=ONKYO)
    ok = [n for i in range(30) if agent("media_player.volume_up", [n := names[i % len(names)]])["ok"]]
    assert sum(1 / 80 if n == RX else 0.1 for n in ok) <= media.JUMP + 0.001


@pytest.mark.parametrize("names", [[RX], NAMES])
def test_a_burst_of_plus_ten_is_one_plus_ten(house, names):
    put, st, calls = house
    st[RX] = ("on", 0.4); put(MA, "idle"); put(SP, "playing", source=ONKYO); got = []
    for i, want in enumerate((0.5, 0.6, 0.7, 0.8, 0.9, 1.0)):
        if agent("media_player.volume_set", [names[i % len(names)]], {"volume_level": want})["ok"]:
            got.append(want); st[RX] = ("on", want); put()
    assert got == [0.5]
    assert not agent("media_player.volume_up", [RX])["ok"]
    ledger.admit("omi-wake-pe", PE, "louder still", key="n2")
    assert agent("media_player.volume_set", [RX], {"volume_level": 0.6})["ok"]


def test_the_agent_may_go_down_and_back(house):
    put, st, calls = house
    st[RX] = ("on", 0.5); put()
    for want in (0.45, 0.4, 0.5):
        assert agent("media_player.volume_set", [RX], {"volume_level": want})["ok"]
        st[RX] = ("on", want); put()


@pytest.mark.parametrize("a,b,same", [("Turn it up by 10.", "turn it up by ten", True), ("volume 25", "Volume twenty five", True), ("Volume twenty-five", "volume 25", True), ("volume 40", "volume forty", True), ("someone called", "some 1 called", False)])
def test_two_spellings_are_one_sentence(a, b, same):
    assert (ledger.norm(a) == ledger.norm(b)) == same
    if same:
        ledger.admit("omi-wake-pe", PE, a, key="s1" + a, ts=1000.0)
        assert not ledger.admit("omi-wake", PHONE, b, key="s2" + a, ts=1002.0)["act"]
