"""2026-12-25, 16:54:57 to 16:55:56 and from 16:59:36: after an answer the receiver stayed at the dip. The stand-in is the real pair: the receiver has 80 steps,
Music Assistant reads whole percent (rounded down), puts back what it found before the clip, and throws pause and skip away while it speaks. All levels go through
the same Home Assistant user, so nothing tells them apart but their value and moment."""
import json
import os
import threading
import time
from datetime import datetime, timezone

import pytest

from omi_pipeline import aloud, clips, duck, guests, haact, media, mode, responder, room, speak, turns, volumes, where
from test_room import env  # noqa: F401

PINE, OMI = "pinevoice", "omi-phone"
MA, RX = "media_player.onkyo_tx_nr686_ed2853_4", "media_player.tx_nr686"
DAMON = {"Loft": {"player": MA, "volume": RX, "of": 80, "listen": 30, "before": 48, "voice": 60, "above": 3, "least": 15, "max": 0.82}}
if os.environ.get("OMI_TEST_FADE"):  # everything here again with the fade (test_fade.py has its own cases)
    DAMON["Loft"].update(fade=4, fade_ms=10)
OLD = {"Loft": {"player": MA, "volume": RX, "steps": 7, "of": 80, "max": 0.82}}


class Pair:
    IGNORED = {"media_pause", "media_play", "media_next_track", "media_previous_track"}

    def __init__(self, steps):
        self.n, self.state, self.track, self.saying, self.said, self.lost, self.hist, self.clip, self.during, self.after, self.late, self.broken = steps, "playing", 1, False, [], [], [], 0.2, None, None, False, False
        self.free = threading.Lock()

    rx, at = "on", 0.0

    @property
    def v(self):
        return self.n / 80

    @property
    def seen(self):
        return (self.n if self.shown is None else self.shown) / 80

    lag, shown = 0.0, None  # Home Assistant shows and reports a level so much later

    def set(self, v, by="bob"):
        self.n = round(v * 80); self.hist.append((by, self.n)); n = self.n
        if self.lag: threading.Timer(self.lag, self.tell, (n,)).start()
        else: self.tell(n)

    over = False

    def tell(self, n):
        if self.over: return  # its test has ended: a late report must not reach the next one
        self.shown, self.at = n, time.time()
        for e in (RX, MA):
            d = {"entity_id": e, "new_state": self.get(e)}; duck.on_level(d); volumes.on_state(d)

    def steps(self, *n):
        self.set((n[-1]) / 80, "damon")

    def get(self, e):
        if e == MA:
            return {"entity_id": MA, "state": self.state, "attributes": {"app_id": "music_assistant", "mass_player_type": "player", "media_title": str(self.track), "volume_level": int(self.seen * 100 + 1e-9) / 100}}
        return {"entity_id": RX, "state": self.rx, "last_updated": datetime.fromtimestamp(self.at, timezone.utc).isoformat(), "attributes": {"volume_level": self.seen}} if e == RX else {"entity_id": e, "state": "idle", "attributes": {}}

    def call(self, domain, svc, data, target):
        if svc == "volume_set":
            self.set(data["volume_level"])
        elif svc == "play_announcement":
            with self.free:
                time.sleep(0.05); found = int(self.v * 100 + 1e-9) / 100; self.saying = True; self.set(data["announce_volume"] / 100, "ma"); time.sleep(self.clip / 2)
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


def goals(hist, start):
    """Where our changes went: of a fade only its end. One jump each without the fade."""
    out, at = [], start
    for i, (by, n) in enumerate(hist):
        nxt = hist[i + 1] if i + 1 < len(hist) else None
        if by != "bob" or not nxt or nxt[0] != "bob" or (nxt[1] > n) != (n > at): out.append((by, n))
        at = n
    return out


def until(f, s=3):
    end = time.time() + s
    while not f() and time.time() < end:
        time.sleep(0.01)
    return f()


@pytest.fixture
def make(monkeypatch, tmp_path, env):  # noqa: F811
    made = []

    def go(steps=57, conf=DAMON):
        p = Pair(steps); made.append(p); duck.reset(); aloud.reset(); where.reset(); room.reset(); clips.reset(); volumes.reset()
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
    for p in made: p.over = True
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
    p = make(); wake(); answer(p).join(5); assert until(lambda: p.n == 57); assert goals(p.hist, 57) == [("bob", 30), ("bob", 48), ("ma", 60), ("ma", 48), ("bob", 57)]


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
    p = make(his); wake(); answer(p).join(5); assert until(lambda: p.n == his); time.sleep(0.2); got = [n for by, n in goals(p.hist, his) if by == "bob"]
    assert p.said[0][1] == round(voice / 80 * 100) and [n for by, n in p.hist if by == "ma"][0] == round(round(voice / 80 * 100) / 100 * 80) and got == [x for x in (listen, before) if x] + [his] and p.n == his and max(n for by, n in p.hist if by == "bob") <= his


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


# --- the knob while he is heard, while the answer is prepared, and after a restart (review of 2026-12-25)
LAGS = [0.0, 0.15, 0.4]


@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("his,voice", [(20, 23), (40, 43), (70, 66)])
def test_the_knob_while_he_is_talking(make, lag, his, voice):
    """Was: 20 went up to 48 and then 57."""
    p = make(); p.lag = lag; wake(); time.sleep(lag + 0.05); p.hist.clear(); p.steps(his); time.sleep(lag + 0.05); answer(p).join(5); time.sleep(1.5 + 2 * lag)
    assert p.n == his and volumes.last(RX) == pytest.approx(his / 80) and not duck._dips and not duck._owed
    assert p.said[0][1] == round(max(voice, 0) / 80 * 100) if his < 70 else p.said[0][1] == 82
    assert max(n for by, n in p.hist if by == "bob") <= his and 48 not in [n for by, n in p.hist if by == "bob"]


@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("his", [20, 40])
def test_the_knob_while_the_answer_is_prepared(make, monkeypatch, lag, his):
    p = make(); p.lag = lag; wake(); time.sleep(lag + 0.05)
    monkeypatch.setattr(aloud, "ready", lambda *a: p.steps(his) or time.sleep(lag + 0.05) or True); answer(p).join(5); time.sleep(1.5 + 2 * lag)
    assert p.n == his and p.said[0][1] == round((his + 3) / 80 * 100) and volumes.last(RX) == pytest.approx(his / 80)


@pytest.mark.parametrize("his", [20, 40])
def test_the_knob_so_late_that_we_cant_know_before_the_clip(make, monkeypatch, his):
    """Home Assistant reports it 0.4 s later: the step up has gone out by then. His level still counts in the end."""
    p = make(); wake(); p.lag = 0.4; p.clip = 1.2; monkeypatch.setattr(aloud, "ready", lambda *a: p.steps(his) or True); answer(p).join(5); time.sleep(2); assert p.n == his


def test_a_held_button_that_passes_the_level_of_the_voice(make):
    p = make(); wake(); [p.steps(n) for n in range(31, 73)]; answer(p).join(5); time.sleep(1.3); assert p.n == 72


def test_the_knob_and_then_another_question_during_the_answer(make):
    p = make(); wake(); p.steps(40); p.during = lambda: wake(OMI); th = answer(p); th.join(5); assert p.n == 30; duck.on_turn_end(OMI); assert until(lambda: p.n == 40)
    time.sleep(1.2); assert p.n == 40


def test_the_knob_and_an_answer_that_is_never_said(make, monkeypatch):
    p = make(); wake(); p.steps(20); monkeypatch.setattr(aloud, "ready", lambda *a: False); answer(p).join(5); time.sleep(1.2); assert p.n == 20 and p.said == []


def test_a_late_report_of_our_own_dip_is_not_his(make):
    p = make(); p.lag = 0.5; wake(); answer(p).join(5); time.sleep(2.5); assert p.n == 57 and p.said[0][1] == 75 and ("bob", 48) in p.hist


def test_a_late_put_back_during_the_next_question_is_not_his(make):
    """The last answer's level comes back when he is already talking again."""
    p = make(); wake(); answer(p).join(5); assert until(lambda: p.n == 57); wake(); ma_set(p, 47); assert duck._dips[RX]["orig"] == 0.7125; answer(p, "Two.").join(5); time.sleep(1.2); assert p.n == 57


@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("his", [[40], [20], [55, 52, 49, 48], [50, 40, 31, 30]])
def test_the_knob_after_a_restart_is_his(make, monkeypatch, lag, his):
    """Was: put back to 57 every 2 s, for up to 90 s."""
    monkeypatch.setattr(duck, "AGAIN_S", 0.05); p = make(); wake(); duck.hold_voice(RX, 0.75, 1); duck.before_clip(RX, 0.6); p.set(0.75, "ma"); duck.reset(); monkeypatch.setattr(duck, "_getter", p.get)
    p.lag = lag; assert duck.recover() == 1; assert until(lambda: p.n == 57); time.sleep(lag + 0.3); p.hist.clear()
    for n in his: p.steps(n)
    time.sleep(1.5 + lag); assert p.n == his[-1] and [x for x in p.hist if x[0] == "bob"] == []


@pytest.mark.parametrize("lag", LAGS)
def test_after_a_restart_the_end_of_the_clip_is_still_mended(make, monkeypatch, lag):
    """More than 10 s later: Bob was still speaking, and Music Assistant puts the dip back."""
    monkeypatch.setattr(duck, "AGAIN_S", 0.05); p = make(); wake(); duck.hold_voice(RX, 0.75, 1); p.set(0.75, "ma"); duck.reset(); monkeypatch.setattr(duck, "_getter", p.get)
    p.lag = lag; duck.recover(); time.sleep(lag + 0.4); duck._after[RX]["end"] -= 30; ma_set(p, 30); assert until(lambda: p.n == 57)


# --- the second review: a level near Bob's own is his too
@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("his", [46, 48, 50, 60, 62])
def test_the_knob_near_a_level_of_the_answer_before(make, lag, his):
    """More than 10 s after the last answer its levels mean nothing. Was: back to 57."""
    p = make(); wake(); answer(p).join(5); assert until(lambda: p.n == 57); time.sleep(0.2); duck._after[RX]["end"] -= 11
    p.lag = lag; wake(); time.sleep(lag + 0.05); p.set(his / 80, "knob"); time.sleep(lag + 0.05)
    answer(p, "Two.").join(5); time.sleep(1.2 + 2 * lag); assert p.n == his


@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("steps", [[38, 39, 40], [44, 46, 48], [36, 35, 34], [50, 56, 57], [40, 41, 40]])
def test_every_further_step_counts(make, lag, steps):
    """Was: 40 became 39, a step within reach of the level before was taken for it."""
    p = make(); p.lag = lag; wake(); time.sleep(lag + 0.05); [p.set(n / 80, "knob") or time.sleep(0.02) for n in steps]; time.sleep(lag + 0.05); answer(p).join(5); time.sleep(1.2 + 2 * lag)
    assert p.n == steps[-1] and volumes.last(RX) == pytest.approx(steps[-1] / 80)


@pytest.mark.parametrize("steps", [[38, 39, 40], [35, 33, 31, 30], [44, 46, 48], [55, 58, 60, 62]])
def test_every_step_counts_while_the_answer_is_prepared(make, monkeypatch, steps):
    """Each step is seen then, so he may end on a level of Bob's. (While he is still talking only the last one is: ending on exactly 30 there stays a known limit.)"""
    p = make(); wake(); monkeypatch.setattr(aloud, "ready", lambda *a: [p.set(n / 80, "knob") for n in steps] and True); answer(p).join(5); time.sleep(1.2); assert p.n == steps[-1]


def test_within_ten_seconds_the_answer_before_still_counts(make):
    p = make(); wake(); answer(p).join(5); assert until(lambda: p.n == 57); wake(); p.set(47 / 80, "ma"); assert duck._dips[RX]["orig"] == 0.7125; answer(p, "Two.").join(5); time.sleep(1.2); assert p.n == 57


# --- the third review: a second answer or question while the first is said, after he has turned the knob
@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("his", [20, 40, 70])
def test_the_knob_then_a_second_answer_queued_during_the_first(make, lag, his):
    """Was: Bob's own voice was taken for his level. 20 became 17, 40 became 37, 70 became 75."""
    p = make(); p.lag = lag; p.clip = 0.6 + 2 * lag; wake(); time.sleep(lag + 0.05); p.set(his / 80, "knob"); time.sleep(lag + 0.05)
    a = answer(p); assert until(lambda: p.saying); time.sleep(lag + 0.1); b = answer(p, "Two."); a.join(8); b.join(8); time.sleep(1.2 + 2 * lag)
    assert len(p.said) == 2 and p.said[0][1] == p.said[1][1]
    assert p.n == his and volumes.last(RX) == pytest.approx(his / 80) and not duck._dips and not duck._owed


@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("his", [20, 40, 70])
def test_the_knob_then_a_new_question_during_the_answer(make, lag, his):
    p = make(); p.lag = lag; p.clip = 1.0 + 3 * lag; wake(); time.sleep(lag + 0.05); p.set(his / 80, "knob"); time.sleep(lag + 0.05)
    a = answer(p); assert until(lambda: p.saying); time.sleep(lag + 0.1); wake(); time.sleep(lag + 0.1); assert p.saying; b = answer(p, "Two."); a.join(8); b.join(8);  # its answer is ready while the first still plays
    time.sleep(1.2 + 2 * lag)
    assert p.n == his and volumes.last(RX) == pytest.approx(his / 80) and not duck._dips and not duck._owed


def test_a_long_answer_with_damons_levels(make, monkeypatch):
    """Down to listen, up again while it is rendered, down, a little up, the voice, and back."""
    p = make(); monkeypatch.setattr(aloud, "ready", lambda *a: time.sleep(0.5) or True); wake(); answer(p, "This is a long answer. " * 12).join(5); assert until(lambda: p.n == 57)
    time.sleep(0.2); assert goals(p.hist, 57) == [("bob", 30), ("bob", 57), ("bob", 30), ("bob", 48), ("ma", 60), ("ma", 48), ("bob", 57)]


@pytest.mark.parametrize("his", [20, 40])
def test_the_knob_while_a_long_answer_is_rendered(make, monkeypatch, his):
    """The music is up again meanwhile, so it is his plain level; the next dip and the voice start from it."""
    p = make(); monkeypatch.setattr(aloud, "ready", lambda *a: time.sleep(0.3) or p.steps(his) or time.sleep(0.1) or True); wake(); answer(p, "This is a long answer. " * 12).join(5)
    time.sleep(1.3); assert p.n == his and p.said[0][1] == round((his + 3) / 80 * 100) and volumes.last(RX) == pytest.approx(his / 80)


@pytest.mark.parametrize("his", [20, 40, 70])
def test_the_knob_while_our_restore_is_under_way(make, monkeypatch, his):
    """His turn is reported before our call has come back. Was: our level counted as the newer one for two minutes, and the next question brought it back."""
    p = make(); wake(); real = haact._default_call

    def slow(*a):
        r = real(*a); p.set(his / 80, "knob"); time.sleep(0.05); return r
    monkeypatch.setattr(haact, "_default_call", slow); duck.restore(PINE); monkeypatch.setattr(haact, "_default_call", real)
    time.sleep(0.8); assert p.n == his and volumes.last(RX) == pytest.approx(his / 80); wake(); duck.restore(PINE); time.sleep(0.5); assert p.n == his
