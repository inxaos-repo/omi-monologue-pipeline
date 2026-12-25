"""2026-12-24 17:49: the result of a tapped card was queued for a phone that asks every 110 s, expired after 30 s, and "Said on the speaker." was reported.
Fakes only: no Home Assistant, no phone, no Telegram."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from omi_pipeline import haact, speak, voiceguard
from test_speak import TOKEN, _req, env  # noqa: F401

TOOL = Path(__file__).parent.parent / "mcp" / "bob-voice-ok"
CONF = {"notify": "notify.mobile_app_mine", "package": "org.example.bridge", "action": "org.example.bridge.POLL_SPEECH"}


def until(ok, s=4.0):
    end = time.monotonic() + s
    while time.monotonic() < end:
        if ok():
            return True
        time.sleep(0.01)
    return ok()


@pytest.fixture
def phone(env, monkeypatch):  # noqa: F811
    p = type("P", (), {})()
    p.url, p.woke, p.tg, p.on_wake, p.tg_ok = env, [], [], None, True
    monkeypatch.setenv("OMI_PHONE_WAKE", json.dumps({"pixel": CONF})); monkeypatch.setenv("OMI_PHONE_FETCH_S", "0.8"); monkeypatch.setenv("OMI_PHONE_CONFIRM_S", "0.6")
    monkeypatch.setenv("OMI_PHONE_WAKE_GAP_S", "0"); monkeypatch.setattr("omi_pipeline.mode.speech_allowed", lambda: True)
    for d in ("_queues", "_items", "_polls", "_poll_end"):
        getattr(speak, d, {}).clear()

    def call(domain, service, data, target):
        p.woke.append((domain, service, data, target))
        if p.on_wake:
            threading.Thread(target=p.on_wake, daemon=True).start()
        return {}
    monkeypatch.setattr(haact, "_default_call", call); monkeypatch.setattr(voiceguard, "telegram_send", lambda t: p.tg.append(t) or p.tg_ok)

    def say(text="The file is moved.", device="pixel"):
        st, b, _ = _req(f"{env}/v1/speak?device={device}", "POST", {"text": text})
        assert st == 202
        return json.loads(b)

    def fetch(wait=0, device="pixel"):
        st, b, _ = _req(f"{env}/v1/speak/next?device={device}&wait={wait}")
        return json.loads(b) if st == 200 else None

    def play(item, **report):
        st, audio, _ = _req(env + item["audio"])
        _req(f"{env}/v1/speak/played?device=pixel", "POST", {"id": item["id"], "ttfa_ms": 100, "played_ms": 300, "bytes": len(audio) if st == 200 else 0, **report})
        return st
    p.say, p.fetch, p.play = say, fetch, play
    p.state = lambda i, wait=0: json.loads(_req(f"{env}/v1/speak/result?id={i}&wait={wait}")[1]).get("state")
    yield p
    assert until(lambda: not [t for t in threading.enumerate() if t.name == "speak-follow"], 6)


def test_a_sleeping_phone_is_woken_at_once_and_the_line_is_said(phone):
    phone.on_wake = lambda: phone.play(phone.fetch(1))
    t = time.monotonic()
    i = phone.say()["id"]
    assert until(lambda: phone.woke, 0.5) and time.monotonic() - t < 0.5
    assert phone.state(i, 3) == "said" and phone.tg == [] and len(phone.woke) == 1


def test_the_wake_message_is_the_documented_one_and_holds_no_content(phone):
    phone.say("The door code is on the table, says Sam.")
    assert until(lambda: phone.woke)
    assert phone.woke == [("notify", "mobile_app_mine", {"message": "command_broadcast_intent", "data": {
        "ttl": 0, "priority": "high", "intent_package_name": CONF["package"], "intent_action": CONF["action"]}}, None)]


def test_a_phone_that_is_listening_is_not_woken(phone):
    got = []
    t = threading.Thread(target=lambda: got.append(phone.fetch(3))); t.start()
    assert until(lambda: speak._polls.get("pixel"))
    i = phone.say()["id"]; t.join(3)
    assert got[0]["id"] == i and phone.play(got[0]) == 200 and phone.state(i, 2) == "said" and phone.woke == []


def test_a_phone_between_two_polls_is_not_woken(phone):
    phone.fetch(0)
    i = phone.say()["id"]; time.sleep(0.3)
    assert phone.play(phone.fetch(0)) == 200 and phone.state(i, 2) == "said" and phone.woke == []


@pytest.mark.parametrize("ha", ["ok", "down"])
def test_not_fetched_in_time_it_is_never_spoken_and_goes_to_telegram_once(phone, monkeypatch, ha):
    if ha == "down":
        monkeypatch.setattr(haact, "_default_call", lambda *a: 1 / 0)
    t = time.monotonic(); i = phone.say()["id"]  # nobody polls, nobody queues: it must end by itself
    assert phone.state(i) == "waiting" and phone.state(i, 4) == "telegram" and 0.7 < time.monotonic() - t < 2.5
    assert phone.fetch(0) is None and _req(f"{phone.url}/v1/speak/audio?id={i}")[0] == 404
    time.sleep(0.8)
    assert len(phone.tg) == 1 and phone.tg[0].endswith("The file is moved.") and "didn't answer" in phone.tg[0]


def test_fetched_but_never_confirmed_goes_to_telegram_once(phone):
    i = phone.say()["id"]; item = phone.fetch(1)
    assert phone.state(i) == "playing" and phone.state(i, 5) == "telegram" and len(phone.tg) == 1 and "maybe not heard" in phone.tg[0]
    assert phone.play(item) == 404 and phone.state(i) == "telegram" and len(phone.tg) == 1


@pytest.mark.parametrize("report", [{"bytes": 0, "ttfa_ms": -1}, {"bytes": 200}, {"bytes": None}, {"bytes": "x"}])
def test_a_report_without_the_whole_line_is_not_said(phone, report):
    i = phone.say()["id"]; phone.play(phone.fetch(1), **report)
    assert phone.state(i, 3) == "telegram" and len(phone.tg) == 1


class Broken:
    """A renderer that stops half-way."""
    def __init__(self, how):
        self.how, self.n = how, 0

    def __enter__(self): return self

    def __exit__(self, *a): pass

    def read(self, k=0):
        self.n += 1
        if self.n > 2:
            raise self.how
        return b"\x01\x00" * 4000


@pytest.mark.parametrize("pre", ["0", "1"])
def test_a_line_that_breaks_off_is_not_said(phone, monkeypatch, pre):
    """The phone gets some audio, and the server never saw the end of it."""
    import http.client
    monkeypatch.setenv("OMI_TTS_PRERENDER", pre); monkeypatch.setattr(speak, "open_tts", lambda item: Broken(http.client.IncompleteRead(b"")))
    i = phone.say()["id"]; phone.play(phone.fetch(1), bytes=16000)
    assert phone.state(i, 3) == "telegram" and len(phone.tg) == 1


def test_a_second_full_try_counts(phone):
    i = phone.say()["id"]; item = phone.fetch(1); speak._items[i]["pcm_bytes"] = None
    assert phone.play(item) == 200 and phone.state(i, 2) == "said" and phone.tg == []


def test_audio_asked_for_late_is_refused_so_it_is_not_both(phone, monkeypatch):
    monkeypatch.setenv("OMI_PHONE_CONFIRM_S", "5"); monkeypatch.setenv("OMI_PHONE_AUDIO_S", "0.3")
    i = phone.say()["id"]; item = phone.fetch(1); time.sleep(0.5)
    assert phone.state(i) == "playing" and phone.play(item) == 404
    assert phone.state(i, 3) == "telegram" and len(phone.tg) == 1


def test_as_shipped_audio_is_refused_after_10_seconds_and_only_for_phones_that_can_be_woken(phone):
    now = time.time(); it = lambda age, d="pixel": {"device": d, "delivered_at": now - age}  # noqa: E731
    assert not speak.audio_refused(it(9)) and speak.audio_refused(it(10.5)) and not speak.audio_refused(it(60, "tablet"))


def test_a_question_that_never_plays_reaches_telegram_once(phone, monkeypatch):
    from omi_pipeline import outreach
    outreach.reset()
    for n, f in (("_start_ticker", lambda: None), ("quiet_hours", lambda now=None: False), ("busy", lambda d, now=None: None), ("_mode", lambda: "normal")):
        monkeypatch.setattr(outreach, n, f)
    r = outreach.ask("Your token expires tomorrow. Renew it now?", device="pixel")
    assert phone.state(r["speak_id"], 4) == "dropped" and phone.tg == []  # the speech is gone; the question has its own way
    t0 = time.time()
    for s in range(0, 400, 2):  # the ticker looks every 2 s
        outreach.tick(t0 + s)
        if phone.tg:
            break
    assert 100 <= s <= 116 and len(phone.tg) == 1 and "Your token expires" in phone.tg[0]
    for s in range(400, 500, 2):
        outreach.tick(t0 + s)
    assert len(phone.tg) == 1 and outreach.get(r["id"])["status"] == "no-answer"
    outreach.reset()


def test_telegram_down_is_said_as_it_is(phone):
    phone.tg_ok = False
    assert phone.state(phone.say()["id"], 4) == "lost" and len(phone.tg) == 1


def test_a_line_waits_while_the_phone_plays_another(phone, monkeypatch):
    monkeypatch.setenv("OMI_PHONE_CONFIRM_S", "5")
    first = phone.say("One.")["id"]; item = phone.fetch(1); n = len(phone.woke)
    second = phone.say("Two.")["id"]; time.sleep(1.2)  # longer than the time to fetch
    assert phone.state(second) == "waiting" and len(phone.woke) == n
    phone.play(item); assert phone.state(first, 2) == "said"
    assert phone.play(phone.fetch(1)) == 200 and phone.state(second, 2) == "said" and phone.tg == []


@pytest.mark.parametrize("source,sent", [("api", 1), ("voice-answer", 1), ("followup", 1), ("voice-media", 0), ("outreach", 0), ("test", 0)])
def test_only_text_that_is_nowhere_else_is_sent(phone, source, sent):
    i = speak.enqueue("pixel", "Short.", source=source)["id"]
    assert phone.state(i, 4) == ("telegram" if sent else "dropped") and len(phone.tg) == sent


def test_an_acknowledgement_does_not_wake_the_phone(phone):
    speak.enqueue("pixel", "On it.", source="voice-ack"); time.sleep(0.4)
    assert phone.woke == []


@pytest.mark.parametrize("c", ["", "{}", "nonsense", "[]", json.dumps({"other": CONF}), *[json.dumps({"pixel": {**CONF, **x}}) for x in ({"notify": "light.x"}, {"notify": "notify.notify"}, {"package": ""}, {"action": "a b"}, {"action": None})]])
def test_without_a_good_setting_all_is_as_before(phone, monkeypatch, c):
    monkeypatch.setenv("OMI_PHONE_WAKE", c)
    r = phone.say(); time.sleep(1.0)
    assert "confirm" not in r and phone.woke == [] and phone.fetch(0)["id"] == r["id"] and phone.tg == []


def test_as_shipped_it_is_15_seconds(phone, monkeypatch):
    monkeypatch.delenv("OMI_PHONE_FETCH_S")
    it = {"id": "x", "device": "pixel", "source": "api", "queued_at": 1000.0}
    assert not speak._too_old(it, 1014.9) and speak._too_old(it, 1015.1)


# --- bob-voice-ok done
@pytest.fixture
def done(phone, tmp_path):
    (tmp_path / "token").write_text(TOKEN); (tmp_path / "m.json").write_text(json.dumps({"ingest_url": phone.url}))
    e = {"PATH": os.environ["PATH"], "BOB_VOICE_OK_DIR": str(tmp_path / "ok"), "BOB_OWNER": "777", "OMI_MCP_CONFIG": str(tmp_path / "m.json"), "OMI_INGEST_TOKEN_FILE": str(tmp_path / "token")}
    b = tmp_path / "bin"; b.mkdir(); (b / "openclaw").write_text("#!/bin/bash\nprintf '%s\\n' \"$@\" >> " + str(tmp_path / "card") + "\n"); (b / "openclaw").chmod(0o755); e["PATH"] = f"{b}:{e['PATH']}"

    def run(*a, **k):
        return subprocess.run([sys.executable, str(TOOL), *a], capture_output=True, text=True, timeout=60, env=e, **k).stdout.strip()

    def go(device="pixel"):
        import re
        run("ask", "--device", device, input=json.dumps({"request": "Move it", "action": "Move the test file."}))
        value = re.search(r"voiceok:do:\w+:\w+", (tmp_path / "card").read_text()).group()
        i = json.loads(run("tap", value, "--by", "777"))["accepted"]
        return run("done", i, "The file is moved.")
    return go


def test_the_tool_says_said_only_after_the_phone_did(phone, done):
    at = []

    def slow():
        item = phone.fetch(1); time.sleep(0.4); at.append(time.monotonic()); phone.play(item)
    phone.on_wake = slow
    out = done()
    assert out.startswith("Said on the phone") and at and time.monotonic() >= at[0] and phone.tg == []


def test_the_tool_says_telegram_when_the_phone_sleeps_on(phone, done):
    out = done()
    assert "Said" not in out and "Telegram instead" in out and "Don't send it again" in out and len(phone.tg) == 1


def test_the_tool_does_not_guess_for_other_phones(phone, done):
    out = done("tablet")
    assert out == "Handed to the speaker. Whether it was heard is not known."
