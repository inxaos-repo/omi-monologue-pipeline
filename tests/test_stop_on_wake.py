""""Hey Bob" while an answer plays from the receiver stops it (2026-12-25 21:09:57: the answer went on for 17 s, over his next request). Through Home Assistant's own
events and HTTP. The stand-in player does what the installed Music Assistant does: nothing ends a clip, pause is thrown away, its volume steps come when they come."""
import json
import os
import threading
import time

import pytest

from omi_pipeline import aloud, clips, duck, halisten, room, where
from test_paused_there import HIS, MA, OMI, PE, PINE, RX, done, h, phone, queued, say, spoken, until  # noqa: F401
from test_room import env, srv, TOKEN  # noqa: F401
from test_wait_line import f  # noqa: F401

A, LONG = "It costs 90 dollars.", "What does the plan for the workshop cost?"


def on(monkeypatch, v=True):
    c = json.loads(os.environ["OMI_ROOM_VOICE"]); c["Loft"].pop("filler", None); c["Loft"].pop("stop", None)
    if v is not None: c["Loft"]["stop"] = v
    monkeypatch.setenv("OMI_ROOM_VOICE", json.dumps(c))


@pytest.fixture
def s(f, monkeypatch):  # noqa: F811
    """lead: silence between the start of the clip and its first word; then the player reads the level, sets Bob's, and puts back at the end what it had read."""
    on(monkeypatch); monkeypatch.setenv("OMI_STOPPED_WAIT_S", "0.5"); f.lead, f.secs, f.levels, f.marks, f.sat = 0.2, 1.2, [], [], "idle"; real = f.call
    f.agent(delay=0.05)

    def level(v, who):
        f.v = v; f.levels.append((time.time(), round(v, 4), who)); f.push()

    def call(domain, svc, data, target):
        if svc == "volume_set":
            f.log.append(svc); level(data["volume_level"], "bob"); return {}
        if svc != "play_announcement":
            return real(domain, svc, data, target)
        f.log.append(svc); f.saying = True; f.marks.append(["sent", time.time()]); f.push(); time.sleep(f.lead)
        back = f.v; level(data["announce_volume"] / 100, "player"); f.marks.append(["first word", time.time()]); time.sleep(f.secs); level(back, "player"); f.saying = False
        f.said.append(data["message"]); f.marks.append(["over", time.time()]); f.push(); return {}
    f.call = call
    from omi_pipeline import haact
    monkeypatch.setattr(haact, "_default_call", call); f.level = level
    yield f
    until(lambda: not [t for t in threading.enumerate() if t.name == "stopped"], 5)


def sat(f, state, old=None):
    """The PineVoice as Home Assistant tells it: "listening" is the wake."""
    was, f.sat = f.sat, state
    halisten.on_state({"entity_id": "assist_satellite.p", "new_state": {"entity_id": "assist_satellite.p", "state": state, "attributes": {}, "last_changed": time.time()}, "old_state": {"entity_id": "assist_satellite.p", "state": was, "attributes": {}}})


def answer(f, at="first word", q=LONG):
    say(f, q); assert until(lambda: [m for m in f.marks if m[0] == at]); time.sleep(0.05)


def loud_after(f, t, grace=0.25):
    return max([v for x, v, _ in f.levels if x > t + grace] + [next((v for x, v, _ in reversed(f.levels) if x <= t + grace), 0)])


def over(f):
    return next((m[1] for m in f.marks if m[0] == "over"), None)


def test_it_goes_down_at_once_and_stays_down(s):
    answer(s); t = time.time(); sat(s, "listening"); assert until(lambda: s.v <= 0.375, 0.5) and time.time() - t < 0.3
    assert until(lambda: over(s)); assert max(v for x, v, _ in s.levels if t + 0.25 < x < over(s) - 0.02) <= 0.375 if [1 for x, *_ in s.levels if t + 0.25 < x < over(s) - 0.02] else True
    sat(s, "idle"); assert until(done) and s.v == pytest.approx(HIS) and s.music == "playing" and s.lost == []


def test_without_the_setting_it_plays_on(s, monkeypatch):
    on(monkeypatch, None); answer(s); sat(s, "listening"); time.sleep(0.4); assert s.v == pytest.approx(0.71); sat(s, "idle"); assert until(done) and s.v == pytest.approx(HIS) and s.tg == []


def test_just_before_the_first_word(s):
    """The player turns it up after us: down again."""
    s.lead = 0.5; answer(s, "sent"); time.sleep(0.15); sat(s, "listening"); assert until(lambda: [m for m in s.marks if m[0] == "first word"]) and until(lambda: s.v <= 0.375, 0.6); w = time.time()
    time.sleep(0.3); assert s.v <= 0.375; sat(s, "idle"); assert until(done) and s.v == pytest.approx(HIS), w


def test_then_he_is_listened_to_and_answered(s):
    answer(s); sat(s, "listening"); time.sleep(0.2); s.agent("Four o'clock.", 0.05); sat(s, "processing"); say(s, "When does the concert in Portland start?", wake=False); sat(s, "idle")
    assert until(lambda: len(s.said) == 2) and s.said[1] == "Four o'clock." and until(done) and s.v == pytest.approx(HIS); time.sleep(0.6); assert s.tg == []
    second = [m[1] for m in s.marks if m[0] == "first word"][1]; assert max(v for x, v, _ in s.levels if x > second - 0.01) >= 0.7  # and that one is at Bob's level again


def test_he_says_nothing_after_all(s):
    """A wake for nothing, perhaps by Bob's own voice: the answer isn't lost."""
    answer(s); sat(s, "listening"); time.sleep(0.2); sat(s, "idle"); assert until(lambda: s.tg) and len(s.tg) == 1 and A in s.tg[0] and aloud.STOPPED in s.tg[0] and until(done) and s.v == pytest.approx(HIS)


def test_an_answer_that_still_waits_is_dropped_once_he_asks(s):
    """The next one is ready while the first one plays."""
    answer(s); r = []; aloud.start(aloud.target("Loft", "The second answer."), "The second answer.", lambda res, *_: r.append(res)); sat(s, "listening"); time.sleep(0.1)
    s.agent("Four o'clock.", 0.05); say(s, "When does the concert in Portland start?", wake=False); sat(s, "idle"); assert until(lambda: r) and r == ["overtaken"] and until(done) and "The second answer." not in s.said


@pytest.mark.parametrize("to", [0.25, 0.5])
def test_his_knob_while_it_is_down(s, to):
    answer(s); sat(s, "listening"); assert until(lambda: s.v <= 0.375); time.sleep(0.1); s.level(to, "he"); time.sleep(0.2); assert s.v == pytest.approx(to); sat(s, "idle"); assert until(done) and s.v == pytest.approx(to)


def test_he_turned_it_just_before(s):
    """He set the level during the clip: "Hey Bob" doesn't take it away. Afterwards the music moves by as much as he turned, as without a stop."""
    answer(s); s.level(0.5, "he"); time.sleep(0.05); sat(s, "listening"); time.sleep(0.3); assert s.v == pytest.approx(0.5); sat(s, "idle"); assert until(done) and s.v == pytest.approx(HIS + 0.5 - 0.71, abs=0.01)


@pytest.mark.parametrize("his", [0.1, 0.25, 0.375, 0.5, 0.8])
def test_never_louder_than_his_and_back_to_it(s, his):
    s.v = his; s.push(); answer(s); t = time.time(); voice = s.v; sat(s, "listening"); time.sleep(0.3); assert s.v <= min(his, 0.375) and s.v <= max(voice - 0.2, 0.05); sat(s, "idle"); assert until(done) and s.v == pytest.approx(his) and loud_after(s, t) <= his + 1e-6


def test_the_dip_of_the_new_question_goes_on(s):
    """The clip ends while he still speaks: the music stays at the listening level."""
    s.secs = 0.6; answer(s); sat(s, "listening"); assert until(lambda: over(s)); time.sleep(0.4); assert s.v <= 0.375; sat(s, "idle"); assert until(done) and s.v == pytest.approx(HIS)


def test_another_room_does_not_stop_it(s):
    answer(s); room._woke[PE] = time.time(); assert aloud.stop("Living room", time.time()) is False and s.v == pytest.approx(0.71) and until(done)


def test_nothing_plays(s):
    sat(s, "listening"); time.sleep(0.2); assert s.v == pytest.approx(0.375); sat(s, "idle"); assert until(done) and s.v == pytest.approx(HIS) and s.tg == []


@pytest.mark.parametrize("ago,room_ear,stops", [(0.1, True, True), (20, True, False), (0.1, False, False)])
def test_the_phone_heard_it(s, monkeypatch, ago, room_ear, stops):
    """Only a "Hey Bob" from after the clip was sent (each piece of a recording names its wake again), and only where he is."""
    answer(s); w = time.time() - ago; monkeypatch.setattr(where, "guess", lambda *a, **k: {"room": "Loft" if room_ear else None}); [aloud.stop_worn(OMI, w * 1000) for _ in range(3)]
    time.sleep(0.25); assert (s.v <= 0.375) is stops; assert until(done) and s.v == pytest.approx(HIS)


def test_a_restart_meanwhile(s):
    answer(s); sat(s, "listening"); assert until(lambda: s.v <= 0.375); d = json.loads(duck._file().read_text()) if duck._file() and duck._file().exists() else None
    assert d and d[RX]["orig"] == pytest.approx(HIS) and d[RX]["hush"] <= 0.375; sat(s, "idle"); assert until(done)


@pytest.mark.parametrize("asks", [False, True])
def test_a_stopped_answer_survives_a_restart(s, asks):
    """While it isn't clear whether he asks something, the answer is in the file from which the next process sends what was left."""
    kept = lambda: aloud._file().exists() and A in aloud._file().read_text()  # noqa: E731
    answer(s); assert until(lambda: not kept()); sat(s, "listening"); assert until(kept) and aloud._beat[0].is_alive(); time.sleep(0.1)
    if asks: s.agent("Four o'clock.", 0.05); sat(s, "processing"); say(s, "When does the concert in Portland start?", wake=False)
    sat(s, "idle"); assert until(lambda: not kept(), 8) and until(done); time.sleep(0.3); assert sum(aloud.STOPPED in m for m in s.tg) == (not asks)


def test_the_next_process_has_sent_it(s):
    answer(s); sat(s, "listening"); assert until(lambda: aloud._file().exists()); aloud._file().unlink(); sat(s, "idle"); assert until(done); time.sleep(1); assert s.tg == []


def test_paused_is_not_worth_a_message(s, monkeypatch):
    c = json.loads(os.environ["OMI_ROOM_VOICE"]); c["Loft"]["after_pause"] = "NETWORK"; monkeypatch.setenv("OMI_ROOM_VOICE", json.dumps(c))
    say(s, "Pause my music."); assert until(lambda: s.saying); time.sleep(0.05); sat(s, "listening"); time.sleep(0.2); sat(s, "idle"); assert until(done); time.sleep(0.8); assert s.tg == [] and s.v == pytest.approx(HIS) and s.music in ("paused", "idle")


@pytest.mark.parametrize("gap", [0, 0.05, 0.12, 0.2, 0.3, 0.5, 0.8, 1.1, 1.3, 1.45, 1.6])
def test_at_any_moment_his_level_comes_back(s, gap):
    say(s, LONG); assert until(lambda: s.marks); time.sleep(gap); sat(s, "listening"); time.sleep(0.25); assert s.v <= 0.375 + 1e-6; sat(s, "idle"); assert until(done) and s.v == pytest.approx(HIS) and s.said == [A]


def test_a_very_short_turn(s):
    """It is over before the volume command was answered."""
    answer(s)
    for _ in range(3): sat(s, "listening"); sat(s, "idle")
    assert until(done, 6) and s.v == pytest.approx(HIS)


def test_through_http_from_the_phone(s, srv, monkeypatch):  # noqa: F811
    """The first piece of the phone's recording, as the app sends it."""
    import urllib.error
    import urllib.request
    answer(s); w = int((time.time() - 0.05) * 1000); where.note(PINE, "wake", t=time.time())
    r = urllib.request.Request(f"{s.url}/v1/segments?device={OMI}&ext=wav&wake_ms={w}&sent_ms={int(time.time() * 1000)}", data=b"RIFF" + b"\0" * 3200, headers={"Content-Type": "application/octet-stream", "Authorization": f"Bearer {TOKEN}"}, method="POST")
    try: code = urllib.request.urlopen(r, timeout=3).status
    except urllib.error.HTTPError as e: code = e.code, e.read()
    assert code == 201 and until(lambda: s.v <= 0.375, 0.6); duck.on_turn_end(OMI); assert until(done) and s.v == pytest.approx(HIS)
