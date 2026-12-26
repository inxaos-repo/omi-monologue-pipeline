"""2026-12-25, 16:54:57 to 16:55:56 and from 16:59:36: after an answer the receiver stayed at the dip. The stand-in is the real pair: the receiver has 80 steps,
Music Assistant reads whole percent (rounded down), puts back what it found before the clip, and throws pause and skip away while it speaks. All levels go through
the same Home Assistant user, so nothing tells them apart but their value and moment."""
import json
import threading
import time

import pytest

from omi_pipeline import aloud, clips, duck, guests, haact, media, mode, responder, room, speak, turns, volumes, where
from test_room import env  # noqa: F401

PINE, OMI = "pinevoice", "omi-phone"
MA, RX = "media_player.onkyo_tx_nr686_ed2853_4", "media_player.tx_nr686"
DAMON = {"Loft": {"player": MA, "volume": RX, "of": 80, "listen": 30, "before": 48, "voice": 60, "above": 3, "least": 15, "max": 0.82}}
OLD = {"Loft": {"player": MA, "volume": RX, "steps": 7, "of": 80, "max": 0.82}}


class Pair:
    IGNORED = {"media_pause", "media_play", "media_next_track", "media_previous_track"}

    def __init__(self, steps):
        self.n, self.state, self.track, self.saying, self.said, self.lost, self.hist, self.clip, self.during, self.after, self.late, self.broken = steps, "playing", 1, False, [], [], [], 0.2, None, None, False, False
        self.free = threading.Lock()

    @property
    def v(self):
        return self.n / 80

    def set(self, v, by="bob"):
        self.n = round(v * 80); self.hist.append((by, self.n))
        for e in (RX, MA):
            d = {"entity_id": e, "new_state": self.get(e)}; duck.on_level(d); volumes.on_state(d)

    def steps(self, *n):
        self.set((n[-1]) / 80, "damon")

    def get(self, e):
        if e == MA:
            return {"entity_id": MA, "state": self.state, "attributes": {"app_id": "music_assistant", "mass_player_type": "player", "media_title": str(self.track), "volume_level": int(self.v * 100 + 1e-9) / 100}}
        return {"entity_id": RX, "state": "on", "attributes": {"volume_level": self.v}} if e == RX else {"entity_id": e, "state": "idle", "attributes": {}}

    def call(self, domain, svc, data, target):
        if svc == "volume_set":
            self.set(data["volume_level"])
        elif svc == "play_announcement":
            with self.free:
                time.sleep(0.05); found = self.get(MA)["attributes"]["volume_level"]; self.saying = True; self.set(data["announce_volume"] / 100, "ma"); time.sleep(self.clip / 2)
                if self.during: self.during()
                time.sleep(self.clip / 2); self.saying = False; self.said.append((data["message"], data["announce_volume"]))
                if self.late:
                    threading.Timer(0.3, self.set, (found, "ma")).start(); raise haact.NotKnown("no answer")
                self.set(found, "ma")
                if self.after: self.after()
                time.sleep(0.05)  # the call came back 0.9 s after that
        elif svc in self.IGNORED and self.saying:
            self.lost.append(svc)
        elif svc in ("media_pause", "media_play"):
            self.state = "paused" if svc == "media_pause" else "playing"
        elif svc == "media_next_track":
            self.track += 1
        return {}


def until(f, s=3):
    end = time.time() + s
    while not f() and time.time() < end:
        time.sleep(0.01)
    return f()


@pytest.fixture
def make(monkeypatch, tmp_path, env):  # noqa: F811
    def go(steps=57, conf=DAMON):
        p = Pair(steps); duck.reset(); aloud.reset(); where.reset(); room.reset(); clips.reset(); volumes.reset()
        for k, v in {"OMI_ROOM_VOICE": json.dumps(conf), "OMI_VOLUME_OF": json.dumps({MA: RX}), "OMI_INTAKE_DIR": str(tmp_path), "OMI_TELEMETRY_DIR": str(tmp_path / "t"), "OMI_DUCK": "1", "OMI_HASS_URL": "http://ha", "OMI_HASS_TOKEN": "t",
                     "OMI_ALOUD_LEAD_S": "0.1", "OMI_VOLUME_SETTLE_S": "0.3", "OMI_DUCK_NET_S": "0.8", "OMI_CLIP_AFTER_S": "0.02"}.items():
            monkeypatch.setenv(k, v)
        monkeypatch.setattr(haact, "_default_call", p.call); monkeypatch.setattr(haact, "states", lambda *a, **k: [p.get(MA), p.get(RX)]); monkeypatch.setitem(haact._states_cache, "states", [p.get(MA), p.get(RX)]); monkeypatch.setattr(duck, "_getter", p.get)
        monkeypatch.setattr(aloud, "ready", lambda *a: True); monkeypatch.setattr(duck, "LOOK_S", (0.1,) * 4); monkeypatch.setattr(mode, "speech_allowed", lambda *a, **k: True); monkeypatch.setattr(guests, "on", lambda: False)
        volumes._keep(RX, steps / 80); volumes._keep(MA, int(steps / 80 * 100 + 1e-9) / 100)
        return p
    yield go
    for th in threading.enumerate():
        if th.name == "aloud": th.join(5)
    duck.reset(); clips.reset(); volumes.reset()


N = [0]


def wake(dev=PINE):
    N[0] += 1; duck.on_wake(dev, N[0], MA).join(2)


def answer(p, text="It's 4:55 PM.", dev=PINE):
    t = aloud.target("Loft", text); th = aloud.start(t, text, lambda *a: None); duck.on_turn_end(dev); return th


def ma_set(p, *n):
    p.set(n[-1] / 80, "ma")


def test_the_stand_in_makes_0125_of_014(make):
    """What the logs show: 0.14 sent -> 0.1375 -> Music Assistant puts 0.13 back -> 0.125."""
    p = make(); p.set(0.14); assert p.v == 0.1375 and p.get(MA)["attributes"]["volume_level"] == 0.13; p.set(0.13); assert p.v == 0.125


@pytest.mark.parametrize("conf", [OLD, DAMON])
def test_1654_two_questions_in_a_row(make, conf):
    p = make(57, conf); wake(); assert p.n == (11 if conf is OLD else 30); answer(p).join(5); assert until(lambda: p.n == 57)
    wake(); assert p.n == (11 if conf is OLD else 30); answer(p, "Will do. The music only dips while we talk.").join(5); assert until(lambda: p.n == 57)
    time.sleep(1.2); assert p.n == 57 and [v for _, v in p.said] == ([80, 80] if conf is OLD else [75, 75]) and volumes.last(RX) == 0.7125 and volumes.last(MA) == 0.71 and not duck._dips and not duck._owed


@pytest.mark.parametrize("conf", [OLD, DAMON])
def test_a_second_question_the_moment_the_first_answer_ends(make, conf):
    p = make(57, conf); wake(); p.after = lambda: (setattr(p, "after", None), wake()); answer(p).join(5); assert p.n in (10, 11, 30)
    answer(p, "Two.").join(5); assert until(lambda: p.n == 57); time.sleep(0.5); assert p.n == 57 and volumes.last(RX) == 0.7125 and volumes.last(MA) == 0.71


def test_the_steps_of_the_demo(make):
    p = make(); wake(); answer(p).join(5); assert until(lambda: p.n == 57); assert p.hist == [("bob", 30), ("bob", 48), ("ma", 60), ("ma", 48), ("bob", 57)]


def test_1659_he_turns_it_up_by_holding_the_button(make):
    """17:00:22 back to 10, 17:00:25 he starts: 11, 13, 14, 16 ... 58. Now the music is back before that, and what he does then stays."""
    p = make(57, OLD); wake(); answer(p, "Skipped.").join(5); assert until(lambda: p.n == 57)
    ma_set(p, 58); time.sleep(1.3); assert p.n == 58 and volumes.last(RX) == 0.725


def test_he_starts_from_the_dip_before_we_are_back(make):
    """The same, faster than us: his steps count from where they end."""
    p = make(57, OLD); p.after = lambda: [ma_set(p, n) for n in (11, 13, 14, 16, 18, 24, 34, 48)]; wake(); answer(p, "Skipped.").join(5); time.sleep(1.3); assert p.n == 48 and until(lambda: volumes.last(RX) == 0.6)


# --- quiet music, late evening
@pytest.mark.parametrize("his,listen,before,voice", [(57, 30, 48, 60), (64, 30, 48, 64), (50, 30, 48, 53), (48, 30, None, 51), (40, 30, None, 43), (30, None, None, 33), (20, None, None, 23), (8, None, None, 15)])
def test_the_music_is_never_raised_and_the_voice_goes_with_it(make, his, listen, before, voice):
    p = make(his); wake(); answer(p).join(5); assert until(lambda: p.n == his); time.sleep(0.2); got = [n for by, n in p.hist if by == "bob"]
    assert p.said[0][1] == round(voice / 80 * 100) and [n for by, n in p.hist if by == "ma"][0] == round(round(voice / 80 * 100) / 100 * 80) and got == [x for x in (listen, before) if x] + [his] and p.n == his


def test_another_receiver_keeps_its_share(make):
    p = make(57); assert duck._down_to("media_player.other", 0.5) == 0.1 and duck._down_to(RX, 0.7125) == 0.375 and duck._down_to(RX, 0.2) == 0.2


# --- the net
def stuck(monkeypatch):
    """The normal restore doesn't get through, though Home Assistant says ok."""
    real = duck._set; monkeypatch.setattr(duck, "_set", lambda e, v, d, why: True if why in ("restore", "restore again") else real(e, v, d, why))


def test_the_net_brings_it_back_once(make, monkeypatch, capsys):
    p = make(); stuck(monkeypatch); wake(); answer(p).join(5); time.sleep(0.3); assert p.n in (46, 47, 48); assert until(lambda: p.n == 57, 2); time.sleep(0.1); assert "NET:" in capsys.readouterr().out
    p.set(0.3, "ma"); time.sleep(1.2); assert p.n == 24  # never a second time


@pytest.mark.parametrize("who", ["voice", "app", "slider to a level of ours"])
def test_the_net_leaves_his_choice_alone(make, monkeypatch, who):
    p = make(); wake(); answer(p).join(5); assert until(lambda: p.n == 57)
    if who == "voice": haact.call("media_player", "volume_set", {"volume_level": 0.375}, entities=[RX], path="fast")
    elif who == "app": [ma_set(p, n) for n in (55, 52, 45, 38, 30)]
    else:
        assert until(lambda: duck._after[RX].get("home")); duck._after[RX]["end"] -= 11; ma_set(p, 30)
    time.sleep(1.2); assert p.n == 30


def test_the_net_waits_while_he_is_talking(make, monkeypatch):
    p = make(); stuck(monkeypatch); wake(); answer(p).join(5); p.set(0.6); wake(OMI); time.sleep(1.0); assert p.n == 30 and duck._dips[RX]["orig"] == 0.7125


def test_a_late_put_back(make):
    """No answer in time, and Music Assistant puts its level back after ours."""
    p = make(); p.late = True; wake(); answer(p, "Hi.").join(5); assert until(lambda: ("ma", 48) in p.hist or ("ma", 47) in p.hist); assert until(lambda: p.n == 57, 3); time.sleep(0.5); assert p.n == 57


# --- nothing of this is remembered as his
def test_nothing_of_ours_is_stored(make, monkeypatch):
    p = make(); stuck(monkeypatch); monkeypatch.setenv("OMI_DUCK_NET_S", "9"); wake(); answer(p).join(5); time.sleep(1.2); assert p.n != 57 and volumes.last(RX) == 0.7125 and volumes.last(MA) == 0.71


def test_a_dip_from_a_leftover_goes_back_to_his(make, monkeypatch):
    """16:55:29: the second question took 0.12 for his level and went to 0.03."""
    p = make(57, OLD); stuck(monkeypatch); wake(); answer(p).join(5); assert p.n in (10, 11); wake(); assert duck._dips[RX]["orig"] == 0.7125 and p.n == 11


def test_he_changes_it_by_voice_during_the_answer(make):
    p = make(); p.during = lambda: haact.call("media_player", "volume_set", {"volume_level": 0.5}, entities=[RX], path="fast"); wake(); answer(p).join(5); assert until(lambda: p.n == 40); time.sleep(1.2); assert p.n == 40


@pytest.mark.parametrize("cmd,want", [("pause", ("paused", 1)), ("next", ("playing", 2))])
def test_pause_and_skip_during_the_answer(make, cmd, want):
    p = make(); p.clip = 0.5; wake(); th = answer(p); assert until(lambda: p.saying); r = media.execute({"cmd": cmd}, room_player=MA); assert r["ok"] and (p.state, p.track) == want and p.lost == [] and not p.saying
    th.join(5); assert until(lambda: p.n == 57)


def test_a_restart_during_the_answer(make, monkeypatch):
    monkeypatch.setattr(duck, "AGAIN_S", 0.05); p = make(); wake(); key = duck.hold_voice(RX, 0.75, 1); duck.before_clip(RX, 0.6); p.set(0.75, "ma"); duck.reset(); monkeypatch.setattr(duck, "_getter", p.get)
    assert duck.recover() == 1 and until(lambda: p.n == 57); p.set(0.6, "ma"); assert until(lambda: p.n == 57) and key
