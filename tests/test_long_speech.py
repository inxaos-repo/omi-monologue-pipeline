"""Higgs stops at about 30.8 s of audio and says nothing: an answer of more than some 500 characters could lose its ending."""
import array
import base64
import json

import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from omi_pipeline import duck, longspeech, musicmove, responder, room, speak, turns, voiceguard
from test_room import env  # noqa: F401

REAL_TG = voiceguard.telegram_send
S = "The keeper climbed the stairs, counting each one aloud. "
STORY = " ".join(f"This is sentence number {w} of the story, and it goes on for a while." for w in "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen".split())


@pytest.mark.parametrize("t", [STORY, S * 24, "word " * 300, "a, " * 400, "He said: \u201cstop!\u201d Then he left. " * 30, "No end here and no comma either just words " * 20, "It cost $1,234,567.89 on 12/25/2026, or 99% of it. " * 20, "NASA and the FBI met the CIA. " * 30, "One\u2014two\u2014three. " * 60])
def test_nothing_is_lost_or_doubled(t):
    t = " ".join(t.split()); p = longspeech.parts(t)
    assert " ".join(p) == t and len(p) > 1 and all(longspeech.weight(x) <= longspeech.LIMIT for x in p)


def test_whole_sentences_where_possible():
    p = longspeech.parts(STORY)
    assert all(x.endswith(".") for x in p) and all(len(x) > 200 for x in p[:-1])


@pytest.mark.parametrize("t", ["", "  ", "Paused.", S, "x" * 380])
def test_a_short_line_is_left_alone(t):
    assert longspeech.parts(t) == ([" ".join(t.split())] if t.strip() else [])


def test_an_overlong_sentence_breaks_at_a_comma_then_a_space_then_anywhere():
    t = "a" * 200 + ", " + "b" * 100 + " " + "c" * 200 + "."
    assert longspeech.parts(t)[0] == "a" * 200 + ","
    assert longspeech.parts("a" * 200 + " " + "b" * 300)[0] == "a" * 200
    p = longspeech.parts("z" * 1000); assert "".join(p) == "z" * 1000 and len(p) == 3


@pytest.mark.parametrize("a", ["Dr. Smith", "Mrs. Jones", "St. Helens", "e.g. this", "J. Tolkien", "3.5 miles", "No. 7"])
def test_no_break_after_an_abbreviation(a):
    t = " ".join(f"{'x' * (i % 9 + 20)} went to see {a} again about it today." for i in range(30))
    assert all(re.search(r"today\.$", p) for p in longspeech.parts(t))


def test_no_tiny_last_part():

    p = longspeech.parts(S * 6 + "He never counted them again. " + "Good night.", 365)
    assert len(p) == 2 and len(p[-1]) > 30


# --- a Higgs that says what it was asked and gives a loud tone that ends in the middle of a wave
@pytest.fixture
def higgs(monkeypatch, env):  # noqa: F811
    box = type("B", (), {"asked": [], "fail": {}, "open": 0, "most": 0, "wait": 0.0, "secs": 0.3, "gone": []})()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def do_POST(self):
            t = json.loads(self.rfile.read(int(self.headers["content-length"])))["input"]; box.asked.append(t); n = len(box.asked)
            box.open += 1; box.most = max(box.most, box.open)
            try:
                how = box.fail.get(n)
                if how == "500":
                    self.send_response(500); self.end_headers(); return
                self.send_response(200); self.send_header("content-type", "text/event-stream"); self.end_headers()
                if how == "empty":
                    return
                pcm = array.array("h", [20000] * int(24000 * box.secs)).tobytes()
                for i in range(0, len(pcm), 4001):  # odd on purpose
                    if box.wait:
                        time.sleep(box.wait)
                    self.wfile.write(b"data: " + json.dumps({"type": "speech.audio.delta", "audio": base64.b64encode(pcm[i:i + 4001]).decode()}).encode() + b"\n\n"); self.wfile.flush()
            except OSError:
                box.gone.append(t)
            finally:
                box.open -= 1
    s = ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
    monkeypatch.setenv("OMI_TTS_URL", f"http://127.0.0.1:{s.server_address[1]}"); monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: True)
    yield box
    s.shutdown()
    with speak._cv:
        speak._items.clear(); speak._queues.clear()


def read(text, n=8192):
    out = b""
    with speak.open_tts({"id": "i", "text": text, "voice": "bob"}) as r:
        while b := r.read(n):
            out += b
    return out


@pytest.mark.parametrize("n", [1, 777, 8192])
def test_the_parts_come_in_order_and_one_at_a_time(higgs, n):
    if n == 1:
        higgs.secs = 0.05
    pcm = read(STORY, n); p = longspeech.parts(STORY)
    assert higgs.asked == p and higgs.most == 1
    assert len(pcm) == 2 * int(24000 * higgs.secs) * len(p) + sum(24 * longspeech.pause_ms(x) * 2 for x in p[:-1])


def test_the_join_has_no_click_and_no_gap(higgs):
    a = array.array("h", read(STORY)); part = int(24000 * higgs.secs)
    assert a[0] == 20000 and a[-1] == 20000  # the outer edges stay as rendered
    assert max(abs(x - y) for x, y in zip(a, a[1:])) < 200  # a bare join would jump by 20000
    quiet = [i for i, x in enumerate(a) if x == 0]; assert quiet[0] >= part - 1
    run = longest = 0
    for x in a:
        run = run + 1 if x == 0 else 0; longest = max(longest, run)
    assert longest < 24 * 125


def test_a_short_line_is_one_request_and_untouched(higgs):
    assert read(S + S) == array.array("h", [20000] * int(24000 * 0.3)).tobytes() and len(higgs.asked) == 1


def test_the_first_sound_does_not_wait_for_the_second_part(higgs):
    higgs.wait = 0.05
    with speak.open_tts({"id": "i", "text": STORY, "voice": "bob"}) as r:
        assert r.read(100) and len(higgs.asked) == 1


@pytest.mark.parametrize("how", ["500", "empty"])
def test_a_part_that_fails_is_asked_for_once_more(higgs, how):
    higgs.fail = {2: how}; p = longspeech.parts(STORY)
    read(STORY); assert higgs.asked == [p[0], p[1], *p[1:]]


def test_a_part_that_keeps_failing_is_not_passed_off_as_the_end(higgs):
    higgs.fail = {2: "500", 3: "500"}
    with pytest.raises(OSError):
        read(STORY)


def test_when_the_listener_leaves_the_rest_is_not_rendered(higgs):
    higgs.wait = 0.03; item = {"id": "gone", "text": STORY, "voice": "bob"}
    speak.prerender(item)
    with speak.take_prerender(item) as r:
        assert r.read(100)
    time.sleep(1.0)
    assert len(higgs.asked) == 1 and higgs.open == 0


def test_a_long_line_is_accepted_and_telegram_has_all_of_it(higgs, env):  # noqa: F811
    t = STORY[:1250].rsplit(".", 1)[0] + "."; item = speak.enqueue("omi-phone", t, source="voice-answer")
    assert item["text"] == t; speak._instead(item, "x"); assert env[-1].endswith(t)


def until(f, s=3):
    end = time.time() + s
    while not f() and time.time() < end:
        time.sleep(0.02)
    return f()


@pytest.mark.parametrize("via", ["agent", "server"])
def test_too_long_ends_with_a_whole_sentence_says_so_and_telegram_has_the_rest(higgs, env, via):  # noqa: F811
    t = STORY * 3; got = []
    if via == "agent":
        got = speak.enqueue("omi-phone", t)
    else:
        responder._say("omi-phone", t, "voice-answer"); got = list(speak._items.values())[-1]
    said = got["text"].removesuffix(speak.MORE)
    assert said != got["text"] and 1200 < len(got["text"]) <= speak.max_chars() and said.endswith(".") and t.startswith(said)
    assert until(lambda: env) and len(env) == 1 and env[0].endswith(t)
    speak._instead(got, "not heard"); assert len(env) == 1 and got["outcome"] == "telegram"  # it's there already


@pytest.mark.parametrize("t", ["word " * 700, "a, " * 900, STORY * 3, "He said \u201cno.\u201d " * 200])
@pytest.mark.parametrize("limit", [260, 1500])
def test_shorten_never_cuts_a_word(t, limit):
    t = " ".join(t.split()); s = speak.shorten(t, limit, speak.MORE); body = s.removesuffix(speak.MORE)
    assert len(s) <= limit + 1 and set(re.findall(r"\w+", body)) <= set(re.findall(r"\w+", t)) and body[-1] in ".!?\u201d"
    assert speak.shorten("Short.", limit, speak.MORE) == "Short."


def test_the_backup_answer_is_not_cut_inside_a_word():
    t = "word " * 200; said, details = responder.shape(t)
    assert len(said) <= 261 and set(re.findall(r"\w+", said)) == {"word"} and details


def test_telegram_gets_a_very_long_text_in_pieces(monkeypatch):
    sent = []; monkeypatch.setattr(voiceguard, "telegram_send", REAL_TG); monkeypatch.setenv("OMI_TELEGRAM_BOT_TOKEN", "x")

    class R:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): pass
    import urllib.parse
    monkeypatch.setattr(voiceguard.urllib.request, "urlopen", lambda u, body, timeout: sent.append(urllib.parse.parse_qs(body.decode())["text"][0]) or R())
    t = "word " * 2000; assert voiceguard.telegram_send(t) and len(sent) == 3
    assert " ".join(sent).split() == t.split() and all(len(x) <= 4000 for x in sent)


def test_a_room_speaker_gets_the_same_limit(env, monkeypatch):  # noqa: F811
    t = STORY * 3; took = []; monkeypatch.setattr(room, "offer", lambda i: took.append(i) or True)
    i = speak.enqueue("voice-pe", t); assert i["text"].endswith(speak.MORE) and len(i["text"]) <= speak.max_chars()
    assert until(lambda: env) and env[0].endswith(t)
    took.clear(); env.clear(); i = speak.enqueue("voice-pe-test", t); time.sleep(0.1)
    assert i["text"].endswith(speak.MORE_TEST) and env == []


def test_a_late_long_result_is_announced_short_and_telegram_has_it_once(env, monkeypatch):  # noqa: F811
    t = STORY * 3; said = []
    monkeypatch.setattr(room, "one_brain", lambda d: True); monkeypatch.setattr(room, "is_private", lambda d: True)
    monkeypatch.setattr(room, "_conf", lambda d: {"satellite": "assist_satellite.x"}); monkeypatch.setattr("omi_pipeline.outreach.quiet_hours", lambda *a: False)
    ok = [True]; monkeypatch.setattr(room, "_announce", lambda s, x: said.append(x) or ok[0])
    speak.enqueue("voice-pe", t); assert until(lambda: env) and said[0].endswith(speak.MORE) and len(said[0]) <= speak.max_chars() and len(env) == 1 and env[0].endswith(t)
    ok[0] = False; env.clear(); speak.enqueue("voice-pe", t); time.sleep(0.2)
    assert len(env) == 1 and env[0].endswith(t)


@pytest.mark.parametrize("dev", ["omi-phone", "voice-pe"])
def test_the_prompt_allows_a_story_everywhere(dev, monkeypatch):
    monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: True); a = responder.OpenClawAnswer()
    for p in (a.one_prompt, a.room_prompt, a.prompt):
        assert "a story" in p("tell me a long story", "", dev) and "at most 1400 characters" in p("tell me a long story", "", dev)


def test_a_long_announcement_gets_the_time_it_takes(monkeypatch):
    monkeypatch.setenv("OMI_HASS_URL", "http://h"); monkeypatch.setenv("OMI_HASS_TOKEN", "t"); seen = []

    class R:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def read(self): return b"[]"
    monkeypatch.setattr(musicmove.urllib.request, "urlopen", lambda r, timeout: seen.append(timeout) or R())
    for m in ("Done.", "a" * 1200):
        musicmove._slow_call("assist_satellite", "announce", {"message": m}, {"entity_id": "x"})
    assert seen == [40, 140]


# --- the music stays down until the answer is over, and comes back once
@pytest.fixture
def dip(monkeypatch):
    monkeypatch.setenv("OMI_DUCK_MAX_S", "0.15"); duck.reset(); box = type("B", (), {"sat": "idle", "undone": [], "phone": False})()
    monkeypatch.setattr(duck, "_undo", lambda d, dev, why, n=0: box.undone.append(why) or True); monkeypatch.setattr(duck, "_get", lambda e: {"entity_id": e, "state": box.sat})
    monkeypatch.setattr(room, "speakers", lambda: {"voice-pe": {"satellite": "assist_satellite.x"}}); monkeypatch.setattr(speak, "playing", lambda d: box.phone and d == "omi-phone")

    def start(dev):
        with duck._lock:
            d = duck._dips["media_player.x"] = {"entity": "media_player.x", "orig": 0.5, "level": 0.1, "holders": {dev}, "t": time.time(), "timer": None}
            duck._arm(d)
    box.start = start
    yield box
    duck.reset()


@pytest.mark.parametrize("dev", ["voice-pe", "omi-phone"])
def test_a_long_answer_keeps_it_down(dip, dev):
    dip.sat, dip.phone = "responding", True
    dip.start(dev); time.sleep(0.8); assert dip.undone == []
    duck.on_turn_end(dev); time.sleep(0.4); assert dip.undone == ["turn_end"]


@pytest.mark.parametrize("dev,sat", [("voice-pe", "idle"), ("voice-pe", "processing"), ("omi-phone", "responding")])
def test_the_net_still_works(dip, dev, sat):
    dip.sat = sat; dip.start(dev); time.sleep(0.6); assert dip.undone == ["timeout"]


def test_and_has_an_end(dip, monkeypatch):
    monkeypatch.setenv("OMI_DUCK_TALK_S", "0.5"); dip.sat = "responding"
    dip.start("voice-pe"); time.sleep(1.2); assert dip.undone == ["timeout"]


def test_playing_follows_the_line(higgs, monkeypatch):
    item = speak.enqueue("some-phone", STORY[:400]); assert not speak.playing("some-phone")
    speak.next_item("some-phone", 0); assert speak.playing("some-phone") and not speak.playing("other")
    item["outcome"] = "said"; assert not speak.playing("some-phone")


# --- the end of it, however it comes
class Turn:
    def __init__(self, dev): self.dev = dev

    def __enter__(self):
        turns.start(self.dev, {"question": "tell me a story"}, time.time()); return self

    def __exit__(self, *a):
        with turns._lock:
            turns._open.pop(self.dev, None)


@pytest.fixture
def live(higgs, dip, monkeypatch, tmp_path):
    monkeypatch.setenv("OMI_TELEMETRY_DIR", str(tmp_path)); monkeypatch.setattr(speak, "playing", REAL_PLAYING); dip.start("omi-phone")
    with Turn("omi-phone"):
        yield dip


REAL_PLAYING = speak.playing


def fetched(text=STORY):
    item = speak.enqueue("omi-phone", text); speak.next_item("omi-phone", 0); return item


def test_played_ends_it_once(live):
    i = fetched(); time.sleep(0.7); assert live.undone == []
    turns.on_played(i["id"], time.time(), time.time()); speak.on_played(i["id"], {"bytes": 1}); time.sleep(0.6)
    assert live.undone == ["turn_end"]


def test_a_turn_is_not_closed_in_the_middle_of_the_answer(live, monkeypatch):
    monkeypatch.setenv("OMI_TURN_TIMEOUT_S", "0.1"); i = fetched(); time.sleep(0.3)
    turns.flush(); assert turns.open_turn("omi-phone") and live.undone == []
    i["outcome"] = "said"; turns.flush(); assert not turns.open_turn("omi-phone")
    assert until(lambda: live.undone) and len(live.undone) == 1


def test_a_lost_connection_brings_the_music_back_soon(live, monkeypatch):
    i = fetched(); speak.broke(i, 48000 * 3); now = i["broke_at"]
    assert speak._busy("omi-phone", now + 9) and not speak._busy("omi-phone", now + 14)
    monkeypatch.setattr(speak, "_confirm_by", lambda item: 0); assert until(lambda: live.undone) and live.undone == ["timeout"]
    time.sleep(0.4); assert len(live.undone) == 1


def test_a_new_wake_during_the_answer_keeps_it_down_for_the_new_question(live):
    i = fetched(); time.sleep(0.05); assert duck._join("omi-phone")  # "Hey Bob"
    turns.on_played(i["id"], None, None); time.sleep(0.1); assert live.undone == []  # the old line stops; he is still talking
    with Turn("omi-phone"):
        pass
    turns.start("omi-phone", {"question": "next"}, time.time()); turns.end("omi-phone", "x")
    assert until(lambda: live.undone) and len(live.undone) == 1


def test_superseded_does_not_end_the_new_ones(live):
    turns.start("omi-phone", {"question": "next"}, time.time()); time.sleep(0.1); assert live.undone == []


@pytest.mark.parametrize("how,want", [("idle", 1), ("nothing", 1)])
def test_the_loft_waits_until_bob_has_said_it(dip, monkeypatch, tmp_path, how, want):
    """Home Assistant has the text long before it is said: "room-answered" brought the music back over the answer."""
    monkeypatch.setenv("OMI_TELEMETRY_DIR", str(tmp_path)); monkeypatch.setattr(room, "speakers", lambda: {"voice-pe": {"satellite": "assist_satellite.x", "player": "media_player.x"}})
    ev = lambda s: room.on_satellite({"entity_id": "assist_satellite.x", "new_state": {"state": s}})  # noqa: E731
    dip.sat = "processing"; dip.start("voice-pe"); turns.start("voice-pe", {"question": "a story"}, time.time())
    turns.end("voice-pe", "room-answered"); time.sleep(0.05); assert dip.undone == []
    dip.sat = "responding"; ev("responding"); time.sleep(0.7); assert dip.undone == []
    dip.sat = "idle"
    if how == "idle":  # said, stopped by "Stop", or failed
        ev("idle")
    assert until(lambda: dip.undone) and len(dip.undone) == want; time.sleep(0.4); assert len(dip.undone) == want


def test_a_speaker_without_its_own_player_or_state_ends_as_before(dip, monkeypatch, tmp_path):
    monkeypatch.setenv("OMI_TELEMETRY_DIR", str(tmp_path)); dip.start("voice-pe"); turns.start("voice-pe", {"question": "x"}, time.time() + 1)
    turns.end("voice-pe", "room-answered"); assert until(lambda: dip.undone) == ["turn_end"]


def test_the_music_goes_down_again_for_an_answer_that_took_long_to_write(monkeypatch):
    woke = []; monkeypatch.setattr(duck, "on_wake", lambda d, w, p=None: woke.append((d, w))); monkeypatch.setattr(duck, "ducked", lambda d: None)
    long, item = {"id": "a", "text": STORY}, {"id": "b", "text": "Yes."}
    duck.on_answer("omi-phone", long); assert woke == []  # nobody asked
    with Turn("omi-phone"):
        duck.on_answer("omi-phone", item); duck.on_answer("omi-phone", {**long, "source": "voice-ack"}); assert woke == []
        duck.on_answer("omi-phone", long); assert woke == [("omi-phone", "say:a")]


def test_a_late_announcement_dips_and_ends_it_also_when_it_fails(dip, monkeypatch):
    monkeypatch.setattr(room, "_conf", lambda d: {"satellite": "assist_satellite.x", "player": "media_player.x"}); monkeypatch.setattr(room, "is_private", lambda d: True)
    monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: True); monkeypatch.setattr("omi_pipeline.outreach.quiet_hours", lambda *a: False)
    seen = []

    def wake(dev, w, p=None):
        th = threading.Thread(target=dip.start, args=(dev,)); th.start(); return th
    monkeypatch.setattr(duck, "on_wake", wake)
    for ok in (True, None):
        monkeypatch.setattr(room, "_announce", lambda s, x: time.sleep(0.1) or seen.append(bool(duck.ducked("voice-pe"))) or ok)
        dip.undone.clear(); room.late("voice-pe", STORY); assert until(lambda: dip.undone) == ["turn_end"]
    assert seen == [True, True]


def test_a_question_after_a_minute_of_story_does_not_bring_the_music_back(live, monkeypatch):
    i = fetched(); duck._dips["media_player.x"]["t"] -= 70; time.sleep(0.5); assert live.undone == []
    monkeypatch.setenv("OMI_DUCK_MAX_S", "1"); duck._join("omi-phone"); i["outcome"] = "said"
    time.sleep(0.5); assert live.undone == []
    assert until(lambda: live.undone) and len(live.undone) == 1


def test_the_hard_limit_holds_whatever_happens(live, monkeypatch):
    fetched(); monkeypatch.setenv("OMI_DUCK_MAX_S", "5"); duck._dips["media_player.x"]["t"] -= 179.8
    duck._join("omi-phone"); assert until(lambda: live.undone, 2) and live.undone == ["timeout"]
