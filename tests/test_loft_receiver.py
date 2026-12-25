"""Bob's answers through the Loft receiver while Music Assistant plays there. A simulated receiver and Music Assistant, with the live duck.py: Music Assistant
raises the volume for the clip and then puts back what it found (its log of 2026-12-25 14:07), which is the dip when he has just asked something."""
import json
import threading
import time

import pytest

from omi_pipeline import aloud, duck, guests, haact, media, room, speak, turns, where
from test_room import Gateway, env  # noqa: F401

PINE, PE, OMI = "pinevoice", "voice-pe", "omi-phone"
MA, RX = "media_player.ma", "media_player.rx"
TIME = "It's 2:30 in the afternoon."
CONF = {"Loft": {"player": MA, "volume": RX, "steps": 7, "of": 80, "max": 0.82}}


def until(f, s=4):
    end = time.time() + s
    while not f() and time.time() < end:
        time.sleep(0.01)
    return f()


class House:
    def __init__(self):
        self.v, self.playing, self.clip, self.fail, self.hist, self.calls, self.said, self.hand, self.render, self.clips = 57 / 80, "playing", 0.25, None, [], [], [], None, None, []

    def set(self, v):
        self.v = v; self.hist.append(round(v, 4)); duck.on_level({"entity_id": RX, "new_state": self.get(RX)})

    def get(self, e):
        if e == MA:
            return {"entity_id": MA, "state": self.playing, "attributes": {"app_id": "music_assistant", "mass_player_type": "player", "volume_level": self.v}}
        return {"entity_id": RX, "state": "on", "attributes": {"volume_level": self.v}} if e == RX else None

    def call(self, domain, svc, data, target):
        self.calls.append((svc, data))
        if svc == "volume_set":
            self.set(data["volume_level"])
        elif svc == "play_announcement":
            if self.fail == "refused":
                raise RuntimeError("no")
            before = self.v; time.sleep(0.05); self.set(data["announce_volume"] / 100); self.said.append(data["message"]); time.sleep(self.clip / 2)
            if self.hand:
                self.hand()
            time.sleep(self.clip / 2); self.set(before)
            if self.fail == "late":
                raise haact.NotKnown("timed out")
            if self.fail == "broke":
                raise RuntimeError("broke off")
        return {}

    def ha(self, method, path, body=None, timeout=None):
        assert path == "/api/tts_get_url"; self.clips.append((body["message"], timeout)); return {"path": "/api/tts_proxy/x.mp3"}

    def fetch(self, path, timeout):
        self.clips[-1] += (timeout,)
        if self.render:
            return self.render()
        return 9000

    @property
    def spoken(self):
        return [d for s, d in self.calls if s == "play_announcement"]


@pytest.fixture
def h(monkeypatch, tmp_path, env):  # noqa: F811
    h = House(); h.tg = env; duck.reset(); aloud.reset(); where.reset(); room.reset(); turns.reset() if hasattr(turns, "reset") else None
    monkeypatch.setenv("OMI_ROOM_VOICE", json.dumps(CONF)); monkeypatch.setenv("OMI_TELEMETRY_DIR", str(tmp_path / "t")); monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path)); monkeypatch.setenv("OMI_ONE_BRAIN", "*"); monkeypatch.setenv("OMI_DUCK", "1"); monkeypatch.setenv("OMI_HASS_URL", "http://ha"); monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    monkeypatch.setenv("OMI_ALOUD_LEAD_S", "0.1"); monkeypatch.setattr(haact, "_default_call", h.call); monkeypatch.setattr(haact, "states", lambda *a, **k: [h.get(MA), h.get(RX)]); monkeypatch.setattr(duck, "_getter", h.get); monkeypatch.setattr(media, "_ha", h.ha); monkeypatch.setattr(media, "_fetch", h.fetch)
    monkeypatch.setattr(duck, "LOOK_S", (0.1, 0.1, 0.1, 0.1)); monkeypatch.setattr(duck, "_playing", lambda p=None: h.get(RX))
    monkeypatch.setattr(room, "speakers", lambda: {PINE: {"name": "Loft", "satellite": "assist_satellite.p", "player": RX}, PE: {"name": "Living room", "satellite": "assist_satellite.l"}})
    monkeypatch.setattr(room, "is_private", lambda d: not guests.on()); h.ann = []; monkeypatch.setattr(room, "_announce", lambda s, x: h.ann.append((s, x)) or True)
    monkeypatch.setattr("omi_pipeline.outreach.quiet_hours", lambda *a: False); monkeypatch.setattr(speak, "prerender", lambda i: None); monkeypatch.setattr(speak, "managed", lambda d: False)
    yield h
    guests.set_on(False, "telegram"); until(lambda: not [t for t in threading.enumerate() if t.name == "aloud"]); duck.reset(); aloud.reset(); where.reset(); room.reset()
    with speak._cv:
        speak._items.clear(); speak._queues.clear()


def dip(dev=PINE):
    duck.on_wake(dev, time.time()).join(2)


def ask(mp, say=TIME, dev=PINE, q="Tell me something about the day.", wake=3.0):
    room._woke[dev] = time.time() - wake; out = room.run(dev, q, be=Gateway(mp, say=say)); duck.on_turn_end(dev); return out


def over(h):
    return until(lambda: not duck._dips and not duck._owed and not [t for t in threading.enumerate() if t.name == "aloud"])


def test_the_answer_comes_from_the_receiver_and_the_music_comes_back(monkeypatch, h):
    dip(); assert h.v == pytest.approx(0.14); out = ask(monkeypatch); assert out["text"] == "" and not out["continue"]
    assert over(h) and h.said == [TIME] and h.ann == [] and h.spoken[0]["announce_volume"] == 80 and h.spoken[0]["use_pre_announce"] is False
    assert h.v == pytest.approx(57 / 80) and h.hist == [0.14, 0.8, 0.14, 0.7125]  # one dip, 7 steps above the music BEFORE it, and back
    time.sleep(0.5); assert h.v == pytest.approx(57 / 80)


def test_without_a_dip(monkeypatch, h):
    ask(monkeypatch); assert over(h) and h.v == pytest.approx(57 / 80) and max(h.hist) == 0.8


@pytest.mark.parametrize("fail,tg", [("late", 1), ("broke", 0), ("refused", 0)])
def test_whatever_goes_wrong_the_music_comes_back(monkeypatch, h, fail, tg):
    if fail == "broke":
        monkeypatch.setattr(aloud, "SURE_S", 0.1); tg = 1
    h.fail = fail; dip(); ask(monkeypatch); assert over(h) and until(lambda: h.ann or h.tg) and h.v == pytest.approx(57 / 80)
    assert len(h.spoken) == 1 and len(h.ann) == (fail == "refused") and len(h.tg) == tg  # said again only when it certainly wasn't sent


@pytest.mark.parametrize("hand,back", [(0.70, 0.6125), (0.75, 0.6625), (0.95, 0.8125)])
def test_he_turns_the_knob_during_the_answer(monkeypatch, h, hand, back):
    h.hand = lambda: h.set(hand); dip(); ask(monkeypatch); assert over(h) and h.v == pytest.approx(back, abs=0.002)  # as much softer or louder, at most 10 points up


def test_he_says_a_new_volume_during_the_answer(monkeypatch, h):
    h.hand = lambda: haact.call("media_player", "volume_set", {"volume_level": 0.5}, entities=[RX], path="fast"); dip(); ask(monkeypatch); assert over(h) and h.v == pytest.approx(0.5)


def test_two_answers_right_after_each_other(monkeypatch, h):
    dip(); ask(monkeypatch); aloud.start(aloud.target("Loft", "And it is cold."), "And it is cold.", lambda *a: None)
    assert over(h) and h.said == [TIME, "And it is cold."] and [d["announce_volume"] for d in h.spoken] == [80, 80] and h.v == pytest.approx(57 / 80)
    assert 0.7125 not in h.hist[:-1]  # the music doesn't come up in between


def test_he_speaks_again_during_the_answer(monkeypatch, h):
    h.hand = lambda: dip(); dip(); ask(monkeypatch); assert until(lambda: len(h.said) == 1 and not [t for t in threading.enumerate() if t.name == "aloud"])
    assert h.v == pytest.approx(0.14); duck.on_turn_end(PINE); assert over(h) and h.v == pytest.approx(57 / 80)


def test_he_speaks_during_an_answer_that_had_no_dip(monkeypatch, h):
    h.hand = lambda: dip(); ask(monkeypatch); assert until(lambda: h.v == pytest.approx(0.14)); duck.on_turn_end(PINE); assert over(h) and h.v == pytest.approx(57 / 80)


def test_a_restart_in_the_middle(monkeypatch, h):
    dip(); duck.hold_voice(RX, 0.8); h.v = 0.8; duck.reset(); monkeypatch.setattr(duck, "_getter", h.get); assert duck.recover() == 1 and h.v == pytest.approx(57 / 80)


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(duck, "AGAIN_S", 0.05); monkeypatch.setattr(duck, "AGAIN_MOST_S", 1.5)


def restart(monkeypatch, h):
    duck.reset(); aloud.reset(); monkeypatch.setattr(duck, "_getter", h.get); monkeypatch.setattr(duck, "_caller", None); return duck.recover()


@pytest.mark.parametrize("before", [0.02, 0.7])
def test_a_restart_during_the_answer_and_the_player_puts_the_dip_back(monkeypatch, h, quick, before):
    """Every deploy can do this. The announcement goes on without us and at its end Music Assistant sets the 0.14 it had found."""
    dip(); duck.hold_voice(RX, 0.8, most=1); h.set(0.8); assert restart(monkeypatch, h) == 1 and h.v == pytest.approx(57 / 80)
    time.sleep(before); h.set(0.14); assert until(lambda: h.v == pytest.approx(57 / 80), 1)


def test_a_restart_while_the_clip_is_still_rendered(monkeypatch, h, quick):
    dip(); duck.hold_voice(RX, 0.8); assert restart(monkeypatch, h) == 1 and h.v == pytest.approx(57 / 80)
    h.set(0.8); time.sleep(0.12); assert h.v == 0.8; h.set(0.14); assert until(lambda: h.v == pytest.approx(57 / 80), 1)  # Bob's own level is left alone


@pytest.mark.parametrize("newer", ["volume", "dip"])
def test_after_a_restart_something_newer_wins(monkeypatch, h, quick, newer):
    dip(); duck.hold_voice(RX, 0.8); h.set(0.8); restart(monkeypatch, h)
    if newer == "volume":
        haact.call("media_player", "volume_set", {"volume_level": 0.3}, entities=[RX], path="fast"); h.set(0.14); time.sleep(0.4); assert h.v == 0.14
    else:
        dip(PE); time.sleep(0.4); assert h.v == pytest.approx(0.14); duck.on_turn_end(PE); assert over(h) and h.v == pytest.approx(57 / 80)


def test_after_a_restart_it_stops_looking(monkeypatch, h, quick):
    monkeypatch.setattr(duck, "AGAIN_MOST_S", 0.2); dip(); duck.hold_voice(RX, 0.8); h.set(0.8); restart(monkeypatch, h); time.sleep(0.9); h.set(0.14); time.sleep(0.4); assert h.v == 0.14


def test_a_long_answer_is_watched_as_long_as_it_can_take(monkeypatch, h):
    got = []; monkeypatch.setattr(duck, "_later", lambda s, fn, *a: got.append((fn.__name__, a)) or threading.Timer(99, print)); duck._dips.clear()
    (duck._file()).write_text(json.dumps({RX: {"orig": 0.7, "level": 0.14, "t": time.time(), "ours": 0.8, "until": time.time() + 300}})); h.v = 0.14
    duck.recover(); assert [a[1] - time.time() for n, a in got if n == "_still_speaking"][0] == pytest.approx(300, abs=2)


def test_the_knob_during_the_first_of_two_answers(monkeypatch, h):
    h.hand = lambda: (h.set(0.70), setattr(h, "hand", None)); dip(); ask(monkeypatch); aloud.start(aloud.target("Loft", "And it is cold."), "And it is cold.", lambda *a: None)
    assert over(h) and len(h.said) == 2 and h.v == pytest.approx(0.6125, abs=0.002)


# --- any length
LONG = "This is one of many sentences in a long answer. " * 30


def test_a_very_long_answer(monkeypatch, h):
    dip(); ask(monkeypatch, LONG); assert over(h) and h.said == [LONG.strip()] and h.v == pytest.approx(57 / 80) and h.ann == [] and h.tg == []
    assert h.clips[0][2] > 180 and haact._patience("music_assistant", "play_announcement", {"message": LONG}) > 180 and haact._patience("music_assistant", "play_announcement", {"message": "Hi."}) < 43


def test_the_dip_lasts_through_a_long_answer(monkeypatch, h):
    """Longer than every limit of a normal dip."""
    monkeypatch.setenv("OMI_DUCK_MAX_S", "0.1"); monkeypatch.setenv("OMI_DUCK_TALK_S", "0.2"); h.clip = 1.2; h.render = lambda: time.sleep(0.4) or 9000
    dip(); ask(monkeypatch, LONG); assert over(h) and h.hist == [0.14, 0.8, 0.14, 0.7125]


def test_over_the_limit_the_rest_is_in_telegram(monkeypatch, h):
    text = "This is one of many sentences. " * 80; where.note(PINE, "wake", t=time.time() - 4); omi(h, text); assert over(h) and len(h.said) == 1 and len(h.said[0]) <= speak.max_chars() and queued() == [] and until(lambda: len(h.tg) == 1)


def boom():
    raise OSError("no")


@pytest.mark.parametrize("render", [lambda: 0, boom])
def test_no_clip_means_nothing_was_sent(monkeypatch, h, render):
    h.render = render; dip(); ask(monkeypatch, LONG); assert over(h) and until(lambda: h.ann) and h.spoken == [] and len(h.ann) == 1 and h.tg == [] and h.v == pytest.approx(57 / 80)


# --- what changed while it waited or was rendered
@pytest.mark.parametrize("change", ["guests", "silent", "paused"])
@pytest.mark.parametrize("when", ["render", "queue"])
def test_a_private_line_that_waited(monkeypatch, h, change, when):
    def now():
        if change == "guests": guests.set_on(True, "telegram")
        elif change == "silent": monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: False)
        else: h.playing = "paused"
    if when == "render":
        h.render = lambda: now() or 9000
    else:  # another answer is being said
        aloud.start(aloud.target("Loft", "First."), "First.", lambda *a: None); assert until(lambda: h.said == ["First."]); h.hand = now
    n = len(h.said); room.late(PINE, "Your appointment is at ten."); assert over(h) and until(lambda: h.ann or h.tg) and len(h.said) == n
    assert (len(h.ann), len(h.tg)) == ((1, 0) if change == "paused" else (0, 1))


def test_silent_mode_meanwhile_the_phone_is_quiet_too(monkeypatch, h):
    where.note(PINE, "wake", t=time.time() - 4); h.render = lambda: monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: False) or 9000
    omi(h); assert until(lambda: h.tg) and queued() == [] and h.said == [] and len(h.tg) == 1


# --- he speaks again before the clip is ready (review of 2026-12-25)
def again(kind, h):
    if kind == "stop":  # at the speaker: the music stops, and that must not make the PineVoice read the old answer
        where.note(PINE, "wake"); h.playing = "paused"
    elif kind == "question":
        where.note(PINE, "wake"); where.asked(PINE, "What time is it?")
    else:  # to the phone
        where.asked(OMI, "Stop."); h.playing = "paused"


@pytest.mark.parametrize("kind", ["stop", "question", "phone"])
@pytest.mark.parametrize("who", ["room", "omi", "late"])
def test_an_old_answer_is_said_nowhere(monkeypatch, h, kind, who):
    h.render = lambda: again(kind, h) or 9000
    if who == "room":
        dip(); ask(monkeypatch, LONG)
    elif who == "omi":
        where.note(PINE, "wake", t=time.time() - 4); omi(h, LONG)
    else:
        room.late(PINE, LONG)
    assert over(h) and until(lambda: h.tg); time.sleep(0.2)
    assert h.said == [] and h.ann == [] and queued() == [] and len(h.tg) == 1 and aloud.OVERTAKEN in str(h.tg[0]) and "maybe not heard" not in str(h.tg[0]) and h.v == pytest.approx(57 / 80)


def test_the_new_answer_is_said_and_the_old_one_is_not(monkeypatch, h):
    def render():
        h.render = None; again("question", h); aloud.start(aloud.target("Loft", "It is ten."), "It is ten.", lambda *a: None); return 9000
    h.render = render; dip(); ask(monkeypatch, LONG); assert over(h) and h.said == ["It is ten."] and until(lambda: len(h.tg) == 1) and h.ann == []


def test_an_answer_that_waits_behind_another_is_overtaken_too(monkeypatch, h):
    got = []; h.clip = 0.5; aloud.start(aloud.target("Loft", "First."), "First.", lambda *a: None); assert until(lambda: h.said == ["First."])
    aloud.start(aloud.target("Loft", "Second."), "Second.", lambda r, *_: got.append(r)); where.note(PINE, "wake"); assert over(h) and got == ["overtaken"] and h.said == ["First."] and len(h.clips) == 1


def test_what_he_asked_before_is_not_newer(monkeypatch, h):
    where.note(PINE, "wake"); where.asked(PINE, "x"); where.asked(OMI, "x"); time.sleep(0.02); dip(); ask(monkeypatch); assert over(h) and len(h.said) == 1 and h.tg == []


def test_another_room_does_not_stop_it(h):
    t = time.time() - 1; where.note("elsewhere", "wake", room="Living Room"); assert not where.newer("Loft", t); where.note(PINE, "wake"); assert where.newer("Loft", t)


@pytest.mark.parametrize("back", [0.0, 0.3])
def test_the_hold_ran_out_and_the_player_puts_the_dip_back_later(monkeypatch, h, quick, back):
    dip(); key = duck.hold_voice(RX, 0.8); h.set(0.8); duck._finish(RX, None, "timeout"); assert until(lambda: not duck._dips and not duck._owed)
    h.set(0.14) if not back else None; duck.release_voice(RX, key); time.sleep(back); h.set(0.14); assert until(lambda: h.v == pytest.approx(57 / 80), 1)


# --- when, and when not
@pytest.mark.parametrize("change", ["paused", "idle", "off", "guests", "silent", "setting", "question", "pause", "move"])
def test_otherwise_the_speaker_he_asked(monkeypatch, h, change):
    say = {"pause": "Paused.", "question": "Shall I turn it up?"}.get(change, TIME)
    if change in ("paused", "idle", "off"): h.playing = change
    if change == "silent": monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: False)
    if change == "setting": monkeypatch.setenv("OMI_ROOM_VOICE", "{}")
    if change == "guests": guests.set_on(True, "telegram")
    assert aloud.target("Loft", say, "music_move" if change == "move" else "media" if change == "pause" else None) is None and h.calls == []
    if change in ("paused", "setting", "question"):
        assert ask(monkeypatch, say)["text"] and h.spoken == []


def test_the_living_room_is_not_the_loft(monkeypatch, h):
    assert ask(monkeypatch, dev=PE)["text"] == TIME and h.spoken == []


@pytest.mark.parametrize("music,voice", [(57 / 80, 80), (40 / 80, 59), (63 / 80, 82), (0.9, 82)])
def test_how_loud(h, music, voice):
    h.v = music; assert round(aloud.target("Loft", TIME)["level"] * 100) == voice


def test_music_that_stops_just_before(h):
    t = aloud.target("Loft", TIME); h.playing = "paused"; got = []; aloud.start(t, TIME, lambda r, *a: got.append(r)).join(3); assert got == ["not sent"] and h.spoken == []


def test_a_late_result_too(h):
    room.late(PINE, TIME); assert over(h) and h.said == [TIME] and h.ann == []


# --- the Omi: what he asked, never where
def omi(h, text=TIME, wake=4.0, source="api"):
    turns.start(OMI, {"question": "what time is it", "wake_ms": (time.time() - wake) * 1000}, time.time()); return speak.enqueue(OMI, text, source=source)


def queued():
    return list(speak._queues.get(OMI) or [])


@pytest.mark.parametrize("first", ["omi", "room"])
def test_both_heard_him_in_the_loft(h, first):
    where.note(PINE, "wake", t=time.time() - (4.8 if first == "room" else 3.2)); i = omi(h); assert queued() == [] and over(h) and h.said == [TIME] and until(lambda: i.get("outcome") == "said")
    assert not turns.open_turn(OMI)


def test_the_omi_alone_knows_no_room(h):
    omi(h); assert queued() and h.spoken == []


@pytest.mark.parametrize("ago,kind,loud", [(143, "request", True), (250, "request", False), (30, "wake", False)])
def test_a_request_there_a_moment_ago(h, ago, kind, loud):
    where.note(PINE, kind, t=time.time() - ago); omi(h); assert bool(queued()) != loud


@pytest.mark.parametrize("later", [(PE, "wake", None), (PE, "request", None), (OMI, "named", "Media Room")])
def test_a_later_sign_of_another_room(h, later):
    where.note(PINE, "request", t=time.time() - 60); where.note(later[0], later[1], room=later[2], t=time.time() - 30); omi(h); assert queued() and h.spoken == []


def test_two_rooms_and_nothing_between_them(h):
    where.note(PINE, "wake", t=time.time() - 4.1); where.note(PE, "wake", t=time.time() - 4.0); omi(h); assert queued() and where.guess(OMI, time.time() - 8)["room"] is None


def test_the_phone_says_it_only_when_it_was_not_sent(h):
    where.note(PINE, "wake", t=time.time() - 4); h.fail = "refused"; omi(h); assert until(queued) and h.said == []


def test_sent_and_no_answer_stays_off_the_phone(h):
    where.note(PINE, "wake", t=time.time() - 4); h.fail = "late"; omi(h); assert until(lambda: h.tg) and queued() == [] and len(h.tg) == 1


@pytest.mark.parametrize("src", ["voice-music-move", "voice-ack", "followup"])
def test_what_is_no_answer_stays_on_the_phone(h, src):
    where.note(PINE, "wake", t=time.time() - 4); omi(h, source=src); assert queued()


def test_nobody_asked(h):
    where.note(PINE, "request"); speak.enqueue(OMI, TIME); assert queued() and h.spoken == []


# --- his own voice
@pytest.mark.parametrize("heard,dropped", [("It's 2:30 in the afternoon.", True), ("2:30 in the afternoon", True), ("Turn on the fan.", False), ("Is it 2:30 in the afternoon?", False), ("Stop.", False)])
def test_the_room_speaker_hears_the_receiver(monkeypatch, h, heard, dropped):
    aloud.start(aloud.target("Loft", TIME), TIME, lambda *a: None); assert until(lambda: h.said); out = ask(monkeypatch, "Okay, done.", q=heard, wake=0.1); assert (out["kind"] == "duplicate") == dropped


def test_long_after_it_is_his(monkeypatch, h):
    aloud.said.append({"room": "Loft", "text": TIME, "t0": time.time() - 60, "end": time.time() - 50}); assert not aloud.own_words("Loft", TIME, time.time() - 3, time.time())


# --- the log
def test_guesses_are_logged_and_checked(h, tmp_path):
    where.note(PINE, "wake", t=time.time() - 4); where.guess(OMI, time.time() - 6); where.note(PE, "request")
    rows = [json.loads(x) for f in (tmp_path / "t").glob("where-*.jsonl") for x in f.read_text().splitlines()]
    assert [r["log"] for r in rows] == ["clue", "guess", "clue", "check"] and rows[1]["room"] == "Loft" and rows[1]["clues"][0]["kind"] == "wake" and rows[3]["right"] is False


def test_nothing_is_noted_with_guests(h, tmp_path):
    guests.set_on(True, "telegram"); where.note(PINE, "wake"); assert where.guess(OMI, time.time() - 6)["room"] is None and not list((tmp_path / "t").glob("where-*"))


def test_history_can_be_off_and_goes_by_age(h, monkeypatch, tmp_path):
    d = tmp_path / "t"; d.mkdir(exist_ok=True); day = lambda n: time.strftime("%Y-%m-%d", time.localtime(time.time() - n * 86400))
    for n in (0, 1, 6, 7, 30):
        (d / f"where-{day(n)}.jsonl").write_text("{}\n")
    assert where.clean() == 2 and len(list(d.glob("where-*"))) == 3 and where.clean() == 0 and where.clean(time.time() + 86400) == 1
    monkeypatch.setenv("OMI_WHERE_DAYS", "0"); where.reset(); assert where.clean() == 2 and not list(d.glob("where-*"))
    where.note(PINE, "wake", t=time.time() - 4); assert where.guess(OMI, time.time() - 6)["room"] == "Loft" and not list(d.glob("where-*"))  # the answer still finds him


def test_a_check_is_not_written_with_guests(h, tmp_path):
    where.note(PINE, "wake", t=time.time() - 4); n = len(next((tmp_path / "t").glob("where-*")).read_text().splitlines()); guests.set_on(True, "telegram"); where._log("check", {}); assert len(next((tmp_path / "t").glob("where-*")).read_text().splitlines()) == n


def test_the_area_in_home_assistant_wins(h, monkeypatch):
    monkeypatch.setitem(haact._meta_cache, "meta", {"assist_satellite.p": {"area": "Garage"}}); assert where.room_of(PINE) == "Garage" and where.room_of(PE) == "Living room"


def test_the_loft_and_loft_are_one_room(monkeypatch, h):
    monkeypatch.setitem(haact._meta_cache, "meta", {"assist_satellite.p": {"area": "The Loft"}, "light.k": {"area": "Media Room"}, "light.l": {"area": "The Loft"}}); monkeypatch.setitem(haact._meta_cache, "t", time.time())
    assert where.room_of(PINE) == "The Loft" and ask(monkeypatch)["text"] == "" and over(h) and h.said == [TIME]
    where.reset(); where.asked(PINE, "Is the loft fan on?"); assert [c["kind"] for c in where._clues] == ["request"]
    where.asked(OMI, "Turn off the media room lights"); assert [(c["kind"], c["room"]) for c in where._clues][1:] == [("named", "Media Room")]


@pytest.mark.parametrize("line,kind", [("Skipped.", "media"), ("Volume 40.", "media"), ("Office light off.", "ha"), ("Done.", "ha")])
def test_short_confirmations_as_well(monkeypatch, h, line, kind):
    from omi_pipeline import responder
    monkeypatch.setattr(responder, "handle", lambda dev, w, be=None: responder._say(dev, line, "voice-media") or {"kind": kind})
    dip(); room._woke[PINE] = time.time() - 3; out = room.run(PINE, "Skip this song"); duck.on_turn_end(PINE); assert out["text"] == "" and over(h) and h.said == [line] and h.v == pytest.approx(57 / 80)


def test_the_phones_confirmation_too(h):
    where.note(PINE, "wake", t=time.time() - 4); omi(h, "Skipped.", source="voice-media"); assert queued() == [] and over(h) and h.said == ["Skipped."]


def test_paused_comes_from_the_speaker_he_asked(monkeypatch, h):
    """The player's state can still say "playing" for a second: nothing may be started for it."""
    from omi_pipeline import responder
    monkeypatch.setattr(responder, "handle", lambda dev, w, be=None: responder._say(dev, "Paused.", "voice-media") or {"kind": "media"}); assert room.run(PINE, "Pause my music")["text"] == "Paused." and h.spoken == []
    where.note(PINE, "wake", t=time.time() - 4); omi(h, "Paused.", source="voice-media"); assert queued() and h.spoken == []
