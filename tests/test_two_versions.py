"""One sentence, two or more devices, different words. A contradiction: the one he wears is right. A piece of it: the fuller one counts. Never both, one answer.
Replays: 2026-12-25 13:16 (weather) and 15:03 ("resume." on the phone, "Zoom light music on the downstairs." in the living room)."""
import itertools
import threading
import time

import pytest

from omi_pipeline import clock, ledger, mode, responder, room, speak, turns, versions
from test_room import env  # noqa: F401
from test_wake_never_silent import PHONE, W, phone  # noqa: F401

PINE, PE = "pinevoice", "voice-pe"
REAL_HANDLE = responder.handle
WORLD, TOMORROW = "What's the weather in the world?", "what's the weather tomorrow?"
ZOOM, FULL = "Zoom light music on the downstairs.", "resume. My music on the downstairs."


class House:
    """Every speaker's real turn; only the work itself is replaced. ran = what was carried out or answered."""
    def __init__(self, mp):
        self.ran, self.out, self.th, self.takes = [], {}, [], {}
        mp.setattr(responder, "handle", self.handle)

    def handle(self, dev, wake, be=None):
        q = wake["question"]; self.ran.append((dev, q)); turns.start(dev, wake, time.time()) if not room.is_room(dev) else None
        time.sleep(self.takes.get(dev, 0))
        speak.enqueue(room.here_tag(dev), f"<{q}>", source="ha")
        return {"kind": "ha"}

    def hears(self, dev, text, woke_ago):
        room._woke[dev] = time.time() - woke_ago; room._ear[dev] = {"t": room._woke[dev], "end": time.time()}

        def go():
            self.out[dev] = room.run(dev, text)
            room._ear[dev]["over"] = True
        t = threading.Thread(target=go, daemon=True); t.start(); self.th.append(t); return t

    def phone(self, text, woke_ago):
        now = time.time(); at = now - woke_ago; room._worn[PHONE] = at
        ev = ledger.admit("omi-wake", PHONE, text, key=f"p{now}", ts=now, heard=at)
        if ev["act"]:
            w = {"question": text, "wake_ms": at * 1000, "detected_at": now, "endpoint_reason": "eou", "chunk": None, "context": ""}
            t = threading.Thread(target=self.handle, args=(PHONE, w), daemon=True); t.start(); self.th.append(t); time.sleep(0.05)
        elif responder._two_versions(PHONE, text, ev):
            self.phone_acts(text, at, now)
        return ev

    def phone_acts(self, text, at, now):
        t = threading.Thread(target=self.handle, args=(PHONE, {"question": text, "wake_ms": at * 1000, "detected_at": now, "endpoint_reason": "eou", "chunk": None, "context": ""}), daemon=True); t.start(); self.th.append(t)

    def done(self):
        for t in self.th:
            t.join(8); assert not t.is_alive()

    def aloud(self):
        """Everything he hears."""
        time.sleep(0.1)
        with speak._cv:
            here = [i["text"] for i in speak._items.values() if i["device"] == PHONE and not i.get("elsewhere") and not str(i.get("outcome")).startswith("not said")]
        return [o["text"] for o in self.out.values() if o["text"]] + here


@pytest.fixture
def h(monkeypatch, env, tmp_path):  # noqa: F811
    monkeypatch.setenv("OMI_PRIVATE_DEVICES", "omi-phone,voice-pe,pinevoice,kitchen"); monkeypatch.setenv("OMI_WORN_WAIT_S", "0.6"); monkeypatch.setenv("OMI_ROOM_TAKES_S", "1")
    monkeypatch.setenv("OMI_ROOM_SPEAKERS", '{"voice-pe": {"satellite": "assist_satellite.pe"}, "pinevoice": {"satellite": "assist_satellite.pine"}, "kitchen": {"satellite": "assist_satellite.k"}}')
    monkeypatch.setattr(mode, "speech_allowed", lambda *a, **k: True); monkeypatch.setattr(speak, "_render", lambda i: None)
    room.reset(); ledger.reset(); turns.reset(); clock.reset()
    with speak._cv:
        speak._items.clear(); speak._queues.clear()
    box = House(monkeypatch); box.later = []; monkeypatch.setattr(room, "after", lambda d, t: box.later.append((d, t)))
    yield box
    for t in box.th: t.join(5)  # a late answer must not reach the next test
    room.reset(); ledger.reset(); turns.reset()


# --- a contradiction: the one he wears is right
def test_the_weather_at_1316(h):
    """The living room was first by 0.23 s, and its question was already being worked on."""
    h.takes[PE] = 0.5; h.hears(PE, WORLD, 3.96); time.sleep(0.23); assert not h.phone(TOMORROW, 3.37)["act"]
    h.done(); assert [q for _, q in h.ran] == [WORLD, TOMORROW] and h.aloud() == [f"<{TOMORROW}>"]  # nothing was carried out, so there is nothing to explain


def test_the_weather_the_other_way_round(h):
    h.takes[PHONE] = 0.4; assert h.phone(TOMORROW, 3)["act"]; h.hears(PE, WORLD, 3.4); h.done()
    assert h.ran == [(PHONE, TOMORROW)] and h.aloud() == [f"<{TOMORROW}>"] and h.out[PE]["text"]  # said where he stands


@pytest.mark.parametrize("room_heard,omi", [("Turn on the office light.", "Turn off the office light."), ("Set the volume to fifty.", "Set the volume to fifteen."), ("Move my music to the bedroom.", "Move my music to the bathroom."), ("Turn it up.", "Turn it down."), ("Call Anna.", "Call Peter.")])
def test_a_command_waits_for_the_omi_and_runs_once(h, room_heard, omi):
    room._worn[PHONE] = time.time() - 3; h.hears(PE, room_heard, 3); time.sleep(0.2); assert h.ran == []
    h.phone(omi, 3); h.done(); assert [q for _, q in h.ran] == [omi] and len(h.aloud()) == 1 and h.aloud()[0].startswith("I went with")


def test_already_carried_out_is_said_and_not_reversed(h):
    h.hears(PE, "Turn on the office light.", 3); h.done(); h.phone("Turn off the office light.", 3); time.sleep(0.1)
    assert len(h.ran) == 1 and h.later == [(PE, 'I heard that two ways. I went with "Turn on the office light", not "Turn off the office light".')]


def test_switched_off_the_first_one_counts(h, monkeypatch):
    monkeypatch.setenv("OMI_WORN_WINS", "0"); room._worn[PHONE] = time.time() - 3; t = time.time(); h.hears(PE, "Turn on the office light.", 3).join(5); assert time.time() - t < 0.4
    h.phone("Turn off the office light.", 3); h.done(); assert len(h.ran) == 1 and h.later == []


def test_the_same_words_end_the_waiting_at_once(h):
    room._worn[PHONE] = time.time() - 3; t = time.time(); h.hears(PE, "Turn on the office light.", 3); time.sleep(0.1); h.phone("turn on the office light", 3); h.done()
    assert time.time() - t < 0.5 and h.aloud() == ["<Turn on the office light.>"]


@pytest.mark.parametrize("cmd", ["Pause.", "Skip.", "Stop the music.", "Next song."])
def test_pause_and_skip_never_wait(h, cmd):
    room._worn[PHONE] = time.time() - 3; t = time.time(); h.hears(PE, cmd, 3).join(5); assert time.time() - t < 0.4 and len(h.ran) == 1


def test_no_waiting_when_the_phone_did_not_wake(h):
    room._worn[PHONE] = time.time() - 30; t = time.time(); h.hears(PE, "Turn on the office light.", 3).join(5); assert time.time() - t < 0.4


# --- a piece of it: the fuller one counts
def test_1503_the_phone_was_first_with_a_piece(h):
    """As it was: the phone resumed the Loft, 6 s later the living room had more."""
    h.takes[PHONE] = 0.4; h.phone("resume.", 1); h.hears(PE, ZOOM, 1.3); h.done()
    assert h.ran == [(PHONE, "resume."), (PE, "Resume my music in downstairs.")] and h.aloud() == ['At first I only heard "resume". <Resume my music in downstairs.>']


def test_1503_after_the_phone_had_answered(h):
    h.phone("resume.", 1); time.sleep(0.2); n = len(h.aloud()); h.hears(PE, ZOOM, 1.3); h.done(); assert n <= 1 and len(h.ran) == 2 and h.out[PE]["text"].startswith("At first I only heard")


def test_1503_the_room_was_first(h):
    room._worn[PHONE] = time.time() - 1; h.hears(PE, ZOOM, 1.3); time.sleep(0.1); h.phone("resume.", 1); h.done(); assert h.ran == [(PE, "Resume my music in downstairs.")] and len(h.aloud()) == 1


def test_1503_as_it_goes_now(h):
    """The phone waits for its next piece and has the whole sentence; the garbled one is a duplicate."""
    h.takes[PHONE] = 0.3; h.phone(FULL, 3); h.hears(PE, ZOOM, 3.3); h.done(); assert h.ran == [(PHONE, FULL)] and len(h.aloud()) == 1


@pytest.mark.parametrize("short,long,want", [
    ("resume.", ZOOM, "Resume my music in downstairs."), ("Resume.", "Resume my music in the bedroom.", "Resume my music in the bedroom."), ("Turn off the light.", "Turn off the kitchen light.", "Turn off the kitchen light."),
    ("Skip.", "Skip this song.", None), ("Pause.", "Pause the music downstairs.", None), ("Turn it up.", "Turn it up by 10.", None), ("resume.", "Zoom light music.", None), ("Turn on the light.", "Turn off the kitchen light.", None),
    ("what's the", "Something on the downstairs.", None), ("You", ZOOM, None), (ZOOM, "resume.", None), ("resume.", "resume", None), ("Turn off the light.", "Something in the kitchen", None)])
def test_what_completes_what(short, long, want):
    assert versions.whole(short, long) == want


@pytest.mark.parametrize("text", ["On the downstairs.", "downstairs", "the kitchen", ZOOM])
def test_garbled_room_words_are_no_command(text):
    assert versions.quick(text) is None


def test_garbled_room_words_do_not_act_beside_a_real_command(h):
    h.takes[PHONE] = 0.3; h.phone("Pause my music.", 2); h.hears(PE, "Boss music on the downstairs.", 2.2); h.done(); assert h.ran == [(PHONE, "Pause my music.")]


# --- one Omi and several room speakers, in any order
@pytest.mark.parametrize("order", list(itertools.permutations([PHONE, PE, PINE])))
def test_three_devices_in_any_order(h, order):
    said = {PHONE: "Turn on the kitchen lights.", PE: "Turn on the kitten lights.", PINE: "turn on the kitchen light"}; h.takes = {d: 0.25 for d in said}; room._worn[PHONE] = time.time() - 3
    for d in order:
        h.phone(said[d], 3) if d == PHONE else h.hears(d, said[d], 3.2); time.sleep(0.06)
    h.done(); assert len(h.ran) == 1 and len(h.aloud()) == 1


@pytest.mark.parametrize("order", [(PHONE, PE, PINE, "kitchen"), ("kitchen", PINE, PHONE, PE), (PE, PINE, "kitchen", PHONE)])
def test_four_devices(h, order):
    said = {PHONE: TOMORROW, PE: WORLD, PINE: "Whether tomorrow", "kitchen": "What's the weather to borrow?"}; h.takes = {d: 0.4 for d in said}
    for d in order:
        h.phone(said[d], 3) if d == PHONE else h.hears(d, said[d], 3.2); time.sleep(0.05)
    h.done(); assert len(h.aloud()) == 1 and h.ran[-1][1] == TOMORROW


def test_two_room_speakers_and_nothing_between_them_the_phone_says_it(h):
    h.takes[PHONE] = 0.3; h.phone(TOMORROW, 3); h.hears(PE, TOMORROW, 3.2); h.hears(PINE, TOMORROW, 3.1); h.done(); assert h.ran == [(PHONE, TOMORROW)] and h.aloud() == [f"<{TOMORROW}>"] and not any(o["text"] for o in h.out.values())


# --- the speaker is chosen when the answer is ready
def test_the_room_still_listens_when_the_answer_is_ready(h):
    room._ear[PE] = {"t": time.time() - 3.2, "end": None}; h.phone(TOMORROW, 3); time.sleep(0.2); assert h.aloud()  # held, not lost
    assert not speak._queues.get(PHONE); h.hears(PE, WORLD, 3.2); h.done(); assert h.out[PE]["text"] == f"<{TOMORROW}>" and h.aloud() == [f"<{TOMORROW}>"] and turns.open_turn(PHONE) is None


def test_the_room_never_ends_the_phone_says_it(h):
    room._ear[PE] = {"t": time.time() - 3.2, "end": None}; h.phone(TOMORROW, 3); time.sleep(1.5); assert len(speak._queues.get(PHONE) or []) == 1


def test_no_room_speaker_woke(h):
    h.phone(TOMORROW, 3); time.sleep(0.2); assert len(speak._queues.get(PHONE) or []) == 1


# --- the phone's "On it." beside a room speaker. The living room has no short line of its own, and without the phone's there were up to 25 s of silence.
LOFT = '{"Loft": {"player": "media_player.ma", "volume": "media_player.rx", "of": 80, "voice": 60}}'
SLOW = "What does the plan for the workshop cost?"


@pytest.fixture
def two(h, monkeypatch):
    """The living room, and the Loft with its receiver; Home Assistant tells what the speaker does, as in the house."""
    monkeypatch.setenv("OMI_ROOM_SPEAKERS", '{"voice-pe": {"satellite": "assist_satellite.pe", "name": "Living room"}, "pinevoice": {"satellite": "assist_satellite.pine", "name": "Loft"}}')
    monkeypatch.setenv("OMI_ROOM_VOICE", LOFT); monkeypatch.setenv("OMI_ACK_WAIT_S", "0.8"); h.was = {}
    from omi_pipeline import duck, haact
    h.ha = {"media_player.ma": "paused", "media_player.rx": "on"}  # the Loft without music
    monkeypatch.setattr(duck, "_get", lambda e: {"entity_id": e, "state": h.ha[e], "attributes": {"volume_level": 0.6}} if h.ha.get(e) else None); monkeypatch.setattr(haact, "state_of", duck._get)

    def sat(dev, state):
        e = "assist_satellite." + ("pe" if dev == PE else "pine")
        room.on_satellite({"entity_id": e, "new_state": {"entity_id": e, "state": state}, "old_state": {"entity_id": e, "state": h.was.get(dev, "idle")}}); h.was[dev] = state
    h.sat = sat; h.wakes = lambda dev: (sat(dev, "listening"), room._ear[dev].update(t=time.time() - 3.2))
    h.asks = lambda q=SLOW: turns.start(PHONE, {"question": q, "wake_ms": (time.time() - 3) * 1000, "detected_at": time.time()}, time.time())
    yield h
    until = time.time() + 5
    while [t for t in threading.enumerate() if t.name == "ack-waits"] and time.time() < until: time.sleep(0.02)


def phone_says():
    with speak._cv:
        return [speak._items[i]["text"] for i in speak._queues.get(PHONE) or []]


def soon(f, s=1.5):
    end = time.time() + s
    while not f() and time.time() < end: time.sleep(0.01)
    return f()


def ack(text="On it."):
    return speak.enqueue(PHONE, text, source="voice-ack")


NO_MUSIC = [("paused", "on"), ("idle", "on"), ("off", "on"), ("unknown", "on"), ("unavailable", "on"), (None, None), ("playing", "off"), ("playing", "standby"), ("playing", "unavailable"), ("playing", "unknown"), ("playing", None), ("paused", "off")]
BOTH = pytest.mark.parametrize("dev", [PE, PINE])


@pytest.mark.parametrize("ma,rx", NO_MUSIC + [("playing", "on")])
def test_on_it_from_the_phone_beside_the_living_room(two, ma, rx):
    """What plays in the Loft makes no difference here."""
    two.ha.update({"media_player.ma": ma, "media_player.rx": rx}); two.wakes(PE); two.sat(PE, "processing"); two.asks(); ack(); assert phone_says() == ["On it."]


@pytest.mark.parametrize("ma,rx", NO_MUSIC)
def test_in_the_loft_without_music(two, ma, rx):
    """Paused, off or not known: as on main, where the phone always says it."""
    two.ha.update({"media_player.ma": ma, "media_player.rx": rx}); two.wakes(PINE); two.sat(PINE, "processing"); two.asks(); ack(); assert phone_says() == ["On it."]


@pytest.mark.parametrize("still_listens", [False, True])
def test_none_in_the_loft_with_music(two, still_listens):
    two.ha["media_player.ma"] = "playing"; two.wakes(PINE)
    if not still_listens: two.sat(PINE, "processing")
    two.asks(); assert ack()["outcome"] == "not said: the room speaker answers"; two.sat(PINE, "processing"); time.sleep(0.2); assert phone_says() == []


@pytest.mark.parametrize("how", ["ma", "spotify"])
def test_the_music_starts_before_the_line(two, monkeypatch, how):
    from omi_pipeline import duck, media
    monkeypatch.setattr(duck, "loud_of", lambda st: "media_player.rx"); two.wakes(PINE); two.asks(); ack(); time.sleep(0.1); assert phone_says() == []
    two.ha["media_player.ma" if how == "ma" else media.PREFERRED] = "playing"; two.sat(PINE, "processing"); time.sleep(0.3); assert phone_says() == []


@pytest.mark.parametrize("on,wanted", [("media_player.rx", []), ("media_player.kitchen", ["On it."])])
def test_spotify_straight_on_the_receiver_is_music_too(two, monkeypatch, on, wanted):
    from omi_pipeline import duck, media
    monkeypatch.setattr(duck, "loud_of", lambda st: on); two.ha[media.PREFERRED] = "playing"; two.wakes(PINE); two.sat(PINE, "processing"); two.asks(); ack(); assert phone_says() == wanted


@BOTH
def test_it_waits_while_the_room_speaker_still_listens(two, dev):
    """Otherwise it would be part of his sentence there, and keep the microphone open."""
    two.wakes(dev); two.asks(); ack(); time.sleep(0.3); assert phone_says() == []; t = time.time(); two.sat(dev, "processing"); assert soon(phone_says) == ["On it."] and time.time() - t < 0.2


@BOTH
def test_home_assistant_never_says_it_stopped(two, dev):
    two.wakes(dev); two.asks(); t = time.time(); ack(); assert soon(phone_says) == ["On it."] and 0.7 < time.time() - t < 1.1


@BOTH
def test_the_answer_is_there_first(two, dev):
    two.wakes(dev); two.asks(); ack(); speak.enqueue(PHONE, "It costs 90 dollars.", source="ha"); two.sat(dev, "processing"); time.sleep(0.3); assert "On it." not in phone_says()


@BOTH
def test_he_says_hey_bob_again_meanwhile(two, dev):
    """The phone must hear him then: it hears no "Hey Bob" while it plays something."""
    two.wakes(dev); two.asks(); ack(); two.sat(dev, "idle"); two.sat(dev, "listening"); time.sleep(1); assert phone_says() == []


@BOTH
@pytest.mark.parametrize("how", ["ended", "next question", "silenced", "completed", "silent mode"])
def test_no_longer_the_phones_request(two, monkeypatch, how, dev):
    two.wakes(dev); two.asks(); ack()
    if how == "ended": turns.end(PHONE, "x")
    elif how == "next question": two.asks("What time is it?")
    elif how == "silenced": room.silence(PHONE)
    elif how == "completed": room._hushed[PHONE] = threading.Event()
    else: monkeypatch.setattr(mode, "speech_allowed", lambda *a, **k: False)
    two.sat(dev, "processing"); time.sleep(0.3); assert phone_says() == []


@BOTH
@pytest.mark.parametrize("line", responder.ACCEPTED + responder.DIGGING + ["On it."])
@pytest.mark.parametrize("before", ["", "What is on my calendar for tomorrow?"])
def test_if_the_room_heard_it_after_all_it_is_not_his(two, line, before, dev):
    two.wakes(dev); two.sat(dev, "processing"); two.asks(); ack(line); time.sleep(0.01); assert room.without_bob(dev, f"{before} {line}".strip(), time.time() - 3, time.time() + 2) == before


@pytest.mark.parametrize("dev,ma,wanted", [(PE, "playing", 1), (PE, "paused", 1), (PINE, "playing", 0), (PINE, "paused", 1)])
def test_the_whole_way_with_a_slow_agent(two, monkeypatch, dev, ma, wanted):
    """The phone was first and its agent takes long: one short line where the room has none, then one answer."""
    two.ha["media_player.ma"] = ma; got = []; q = speak._queue
    monkeypatch.setattr(speak, "_queue", lambda i: (got.append((i["source"], i["text"])), q(i))[1]); monkeypatch.setenv("OMI_ANSWER_ACK_S", "0.1")

    class Slow:
        name = "slow"

        def answer(self, *a, **k):
            time.sleep(0.6); return "It costs 90 dollars."
    monkeypatch.setattr(responder, "handle", REAL_HANDLE); two.wakes(dev); n = time.time()
    t = threading.Thread(target=responder.handle, args=(PHONE, {"question": SLOW, "wake_ms": (n - 3) * 1000, "detected_at": n, "endpoint_reason": "eou", "chunk": None, "context": ""}, Slow()), daemon=True); t.start()
    time.sleep(0.25); assert [x for x in got if x[0] == "voice-ack"] == []; two.sat(dev, "processing"); time.sleep(0.2); assert len([x for x in got if x[0] == "voice-ack"]) == wanted
    t.join(5)



# --- the phone's first piece (15:03: acted 0.9 s after the wake)
def first(p, text, **k):
    p.put(W - 3.5, W, f"Hey Bob, {text}", W + 0.35, preroll=True, **k)


def test_1503_waits_for_the_next_piece(phone):  # noqa: F811
    first(phone, "resume."); phone.check(W + 0.85); phone.check(W + 2); assert phone.handled == []
    phone.put(W + 0.1, W + 2, "My music on the downstairs.", W + 2.4, preroll=False); phone.check(W + 2.8); assert phone.handled == [FULL]


@pytest.mark.parametrize("cmd", ["pause.", "skip.", "stop.", "mute.", "next song.", "move my music to the loft."])
def test_what_is_complete_runs_at_once(phone, cmd):  # noqa: F811
    first(phone, cmd); phone.check(W + 0.85); assert len(phone.handled) == 1


@pytest.mark.parametrize("a,b,want", [("Turn off the light.", "In the kitchen.", None), ("Turn off the light.", "I love this song", "Turn off the light."), ("Turn it up.", "This is my song", "Turn it up."), ("Resume.", "Hey where did we go", "Resume.")])
def test_a_line_of_a_song_is_no_detail(phone, a, b, want):  # noqa: F811
    got = responder.fast_intent({"question": f"{a} {b}", "parts": [a, b]}); assert (got or {}).get("question") == want or want is None and (got is None or got["question"] == f"{a} {b}")


def test_nothing_more_comes(phone):  # noqa: F811
    first(phone, "resume."); phone.check(W + 3.2); assert phone.handled == []; phone.check(W + 3.5); assert phone.handled == ["resume."]


def test_the_next_piece_is_empty(phone):  # noqa: F811
    first(phone, "resume."); phone.check(W + 0.85); phone.put(W + 0.1, W + 1, "", W + 1.4, preroll=False, eou=True); phone.check(W + 1.6); assert phone.handled == ["resume."]


# --- noise
@pytest.mark.parametrize("text", ["You", "Thank you.", "Bye.", "Uh..."])
def test_noise_ends_silently_and_at_once(h, text):
    t = time.time(); h.hears(PE, text, 3).join(5); assert time.time() - t < 0.3 and h.ran == [] and h.out[PE]["text"] == "" and not h.out[PE]["late"]


def test_noise_on_the_phone(phone):  # noqa: F811
    first(phone, "You", eou=True); phone.check(W + 3); phone.check(W + 9); assert phone.handled == [] and phone.said == [] and phone.turns()[0][1] == "dropped: noise"


@pytest.mark.parametrize("text", ["Stop.", "Pause.", "Movie time."])
def test_short_words_that_mean_something(h, text):
    h.hears(PE, text, 3).join(5); assert h.ran == [(PE, text)] and h.out[PE]["text"]


def test_a_scrap_of_talk_nothing_runs_nothing_said(h, monkeypatch):
    monkeypatch.setenv("OMI_ROOM_DOUBT_S", "0.3"); monkeypatch.setattr(responder, "handle", lambda *a, **k: {"kind": "delegated"}); t = time.time(); h.hears(PE, "That was it.", 3).join(5)
    assert time.time() - t < 1 and h.out[PE]["text"] == "" and h.out[PE]["kind"] == "nothing" and room.doubtful("That was it.")


@pytest.mark.parametrize("text", ["Restart Jellyfin", "Call Anna.", "Remind me tomorrow.", "Yes.", "What's up?", "Pause."])
def test_a_request_is_never_taken_for_noise(text):
    assert not room.doubtful(text) and not ledger.noise(text)


def test_the_agent_says_that_nothing_was_asked(h, monkeypatch):
    monkeypatch.setattr(responder, "handle", lambda d, w, be=None: speak.enqueue(room.here_tag(d), "(nothing)") and {"kind": "delegated"}); h.hears(PE, "That was it.", 3).join(5); assert h.out[PE]["text"] == ""


# --- the phone's clock
def test_the_clock_is_measured():
    clock.reset(); t = time.time()
    for d in (0.09, 0.4, 0.05, 2.0):
        clock.sent(PHONE, t + 0.75, t + d)
    assert clock.ahead(PHONE) == pytest.approx(0.75, abs=0.01) and clock.ours(PHONE, t) == pytest.approx(t - 0.75, abs=0.01) and clock.ahead("pendant") == 0 and clock.ahead(PHONE, t + 4000) == 0
    clock.reset(); [clock.sent(PHONE, t, t + d) for d in (0.5, 0.9, 3)]; assert clock.ahead(PHONE) == 0  # late may just be a slow network
    clock.reset(); clock.sent(PHONE, t + 0.75, t); assert clock.ahead(PHONE) == 0  # one is not enough


# --- what contradicts what
@pytest.mark.parametrize("a,b,want", [("Turn on the light", "turn off the light", "opposite"), ("volume fifty", "volume fifteen", "number"), ("Call Anna", "Call Peter", "words"), (WORLD, TOMORROW, "words"), ("turn off the light", "turn off the kitchen light", None), ("Move my music to the bedroom", "Move my music to the kitchen", "words")])
def test_difference(a, b, want):
    assert ledger.difference(a, b) == want


# --- the second review: what worked before
@pytest.mark.parametrize("scrap", ["That was it.", "Thank you so much", "Hold on a second"])
@pytest.mark.parametrize("real", ["Turn off the kitchen light.", "What's the weather tomorrow?", "Restart Jellyfin."])
def test_a_scrap_on_the_phone_does_not_swallow_the_command(h, scrap, real):
    h.takes[PHONE] = 0.4; h.phone(scrap, 3); t = time.time(); h.hears(PE, real, 3.2); time.sleep(0.2); assert h.ran[-1] == (PE, real) and time.time() - t < 0.4  # and nobody waited for the phone
    h.done(); assert h.aloud() == [f"<{real}>"]


def test_set_a_timer_before_for_ten_minutes(h):
    h.takes[PHONE] = 0.4; h.phone("Set a timer", 3); h.hears(PE, "Set a timer for ten minutes.", 3.2); h.done(); assert h.ran[-1] == (PE, "Set a timer for ten minutes.") and h.aloud() == ["<Set a timer for ten minutes.>"]


def test_the_phone_speaks_again_for_its_next_request(h):
    h.takes[PHONE] = 0.3; h.phone("That was it.", 3); h.hears(PE, "Restart Jellyfin.", 3.2); h.done(); assert room.hushed(PHONE)
    room.heard_again(PHONE); assert not room.hushed(PHONE)


@pytest.mark.parametrize("a,b", [("Call Anna", "Call Anna and Peter"), ("Add milk", "Add milk to the shopping list"), ("What's the weather", TOMORROW)])
def test_what_may_have_been_done_is_not_done_again(h, a, b):
    h.takes[PHONE] = 0.3; h.phone(a, 3); h.hears(PE, b, 3.2); h.done(); assert (PE, b) not in h.ran


@pytest.mark.parametrize("known,garbled", [("Move my music to the media room.", "Move my music to the meteor room."), ("Turn off the kitchen light.", "Turn off the kitten lied."), ("Turn off the kitchen light.", "Churn of the chicken light")])
def test_a_garbled_phone_does_not_replace_a_known_command(h, known, garbled, monkeypatch):
    real = versions.quick; monkeypatch.setattr(versions, "quick", lambda t: ("ha", {"cmd": known}) if t == known else None if t == garbled else real(t))
    room._worn[PHONE] = time.time() - 3; h.hears(PE, known, 3); time.sleep(0.2); h.phone(garbled, 3); h.done(); assert h.ran == [(PE, known)] and h.aloud() == [f"<{known}>"] and h.later == []


@pytest.mark.parametrize("q", ["How about turning on the fan?", "How about turning on the lamp", "Do me a favor and turn off the lamp.", "Why don't you turn on the fan"])
def test_a_polite_command_runs_once(h, q):
    assert not room._asks(q); h.takes[PE] = 0.3; room._worn[PHONE] = time.time() - 3; h.hears(PE, q, 3); time.sleep(0.2); h.phone(q.replace("fan", "van").replace("lamp", "lamb"), 3); h.done(); assert len(h.ran) == 1 and len(h.aloud()) == 1


@pytest.mark.parametrize("q", [WORLD, "What's playing?", "Who is it by?", "How are you?", "Where is my package?"])
def test_a_plain_question_still_starts_at_once(q):
    assert room._asks(q)


@pytest.mark.parametrize("first,second", [(PHONE, PE), (PE, PHONE)])
def test_skip_this_and_turn_on_the_fan_skips_once(h, monkeypatch, first, second):
    def hears(d, t): return h.phone(t, 3) if d == PHONE else h.hears(d, t, 3.2)
    hears(first, "Skip this."); time.sleep(0.2); ev = hears(second, "Skip this and turn on the fan.")
    if second == PHONE: assert ev["act"] and ev["rest"] == "turn on the fan."
    h.done(); assert h.ran[0] == (first, "Skip this.") and (second == PHONE or h.ran[1:] == [(PE, "turn on the fan.")])


@pytest.mark.parametrize("text,first,want", [("Skip this and turn on the fan.", "Skip this", "turn on the fan."), ("Skip this, then turn on the fan", "skip this.", "turn on the fan"), ("Play Rock and Roll", "Pause", None), ("Skip this and", "Skip this", None), ("Skip this", "Skip this", None)])
def test_what_is_left(text, first, want):
    assert versions.after_first(text, first) == want


def test_silent_mode_while_the_room_waits_for_the_phone(h, monkeypatch):
    h.takes[PHONE] = 1.5; h.phone(TOMORROW, 3); h.hears(PE, TOMORROW, 3.2); time.sleep(0.2); monkeypatch.setattr(mode, "speech_allowed", lambda *a, **k: False); t = time.time(); h.th[1].join(3)
    assert time.time() - t < 1 and h.out[PE]["text"] == ""


def test_silent_mode_at_the_last_moment(h, monkeypatch):
    from omi_pipeline import voiceguard
    sent = []; monkeypatch.setattr(voiceguard, "telegram_send", lambda t: sent.append(t) or True); quiet = lambda *a: monkeypatch.setattr(mode, "speech_allowed", lambda *a, **k: False); monkeypatch.setattr(room, "_guests_now", quiet)  # noqa: E731
    h.takes[PHONE] = 0.3; h.phone(TOMORROW, 3); h.hears(PE, TOMORROW, 3.2); h.done(); assert h.out[PE]["text"] == "" and len(sent) == 1


@pytest.mark.parametrize("order", [(PE, PINE), (PINE, PE)])
def test_a_scrap_and_two_room_speakers_run_it_once(h, order):
    h.takes = {PHONE: 0.4, PE: 0.3, PINE: 0.3}; h.phone("That was it.", 3)
    for d in order: h.hears(d, "Restart Jellyfin.", 3.2); time.sleep(0.06)
    h.done(); assert [r for r in h.ran if r[0] != PHONE] == [(order[0], "Restart Jellyfin.")] and h.aloud() == ["<Restart Jellyfin.>"]


@pytest.mark.parametrize("q,asks", [("Is the garage open?", True), ("Is the garage open and close it", False), ("What's the time and turn on the fan", False), ("What about turning on the fan", False), ("What song is playing?", True), ("Who is this playing?", True)])
def test_question_or_command(q, asks):
    assert room._asks(q) == asks


# --- together with "let him finish": the phone still hears him while the room speaker has only half
def test_half_in_the_room_and_the_phone_goes_on(h, monkeypatch):
    monkeypatch.setattr(responder, "still_hearing", lambda *a: PHONE); h.hears(PE, "Did you pull up the...", 3).join(3); assert h.ran == [] and h.out[PE]["kind"] == "left" and h.out[PE]["text"] == ""


def test_half_in_the_room_and_the_phone_has_it_already(h):
    """The room speaker stands beside him: it says the phone's answer."""
    h.takes[PHONE] = 0.4; h.phone("could you pull up the Bob Voice Research Plan.", 3); h.hears(PE, "Did you pull up the...", 3.2); h.done()
    assert h.ran == [(PHONE, "could you pull up the Bob Voice Research Plan.")] and len(h.aloud()) == 1


def test_half_on_the_phone_and_all_of_it_in_the_room(h):
    h.takes[PE] = 0.3; h.hears(PE, "Could you pull up the Bob Voice Research Plan?", 3.2); time.sleep(0.1); h.phone("could you pull up the...", 3); h.done()
    assert h.ran == [(PE, "Could you pull up the Bob Voice Research Plan?")] and len(h.aloud()) == 1


# --- 2026-12-25 19:56:14, music on: the Voice PE heard "Cheers.", the phone "Skip.", 1.7 s later. He got two answers
@pytest.mark.parametrize("stray", ["Cheers.", "Yes!", "Okay.", "Good night."])
@pytest.mark.parametrize("real", ["Skip.", "Pause my music.", "What time is it?"])
def test_a_stray_word_in_the_room_waits_for_the_omi(h, monkeypatch, stray, real):
    monkeypatch.setenv("OMI_STRAY_WAIT_S", "4"); room._worn[PHONE] = time.time() - 2.9; h.hears(PE, stray, 2.9); time.sleep(0.9); h.phone(real, 3.8); h.done()
    assert h.ran == [(PE, real)] and h.aloud() == [f"I went with \"{real.rstrip('.?')}\". <{real}>"] or h.ran == [(PE, real)] and h.aloud() == [f"<{real}>"]


def test_the_omi_comes_while_the_stray_word_is_being_answered(h, monkeypatch):
    monkeypatch.setenv("OMI_STRAY_WAIT_S", "0.2"); h.takes[PE] = 0.8; room._worn[PHONE] = time.time() - 2.9; h.hears(PE, "Cheers.", 2.9); time.sleep(0.5); assert h.ran == [(PE, "Cheers.")]
    h.phone("Skip.", 3.4); h.done(); assert h.ran == [(PE, "Cheers."), (PE, "Skip.")] and len(h.aloud()) == 1 and "<Skip.>" in h.aloud()[0]


def test_the_omi_comes_after_that_answer_and_still_counts(h, monkeypatch):
    monkeypatch.setenv("OMI_STRAY_WAIT_S", "0.1"); room._worn[PHONE] = time.time() - 2.9; h.hears(PE, "Cheers.", 2.9); time.sleep(0.6); ev = h.phone("Skip.", 3.5); h.done()
    assert h.ran == [(PE, "Cheers."), (PHONE, "Skip.")] and ev["act"]
    h.hears(PINE, "Skip.", 3.6); h.done(); assert [q for _, q in h.ran].count("Skip.") == 1  # a third device doesn't skip again


def test_a_stray_word_and_no_omi_is_answered_as_before(h, monkeypatch):
    t = time.time(); h.hears(PE, "Cheers.", 2.9); h.done(); assert h.ran == [(PE, "Cheers.")] and time.time() - t < 0.5
    monkeypatch.setenv("OMI_STRAY_WAIT_S", "0.4"); room._worn[PHONE] = time.time(); h.hears(PINE, "Good night.", 0); h.done()  # 3 s later: another request; assert h.ran[-1] == (PINE, "Good night.")


def test_a_command_in_the_room_and_a_stray_word_on_the_omi(h):
    h.takes[PE] = 0.3; room._worn[PHONE] = time.time() - 3; h.hears(PE, "Skip this.", 3); time.sleep(0.1); h.phone("Cheers.", 3.1); h.done(); assert h.ran == [(PE, "Skip this.")] and len(h.aloud()) == 1


@pytest.mark.parametrize("apart", [4.0, 6.0])
def test_two_separate_requests_both_survive(h, apart):
    """Not the same moment: "Cheers." to one, "Skip." with a wake word of its own later."""
    h.hears(PE, "Cheers.", 3 + apart); h.done(); h.phone("Skip.", 3); h.done(); assert h.ran == [(PE, "Cheers."), (PHONE, "Skip.")]


def test_two_real_requests_at_two_speakers_both_survive(h):
    h.hears(PE, "What time is it?", 9); h.done(); h.hears(PINE, "Pause my music.", 3); h.done(); assert h.ran == [(PE, "What time is it?"), (PINE, "Pause my music.")]
