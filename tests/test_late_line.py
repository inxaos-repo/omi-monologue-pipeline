"""2026-12-26 13:13, Loft: "Resume." The receiver had been idle for 9 minutes and started after 5.4 s; at 5.06 s it was given up, and "I sent that, but the player hasn't answered yet." came
10 s later over the running music. And one that really doesn't start is still reported."""
import io
import time
import urllib.request

import pytest

from omi_pipeline import duck, haact, late, media, speak, voiceguard
from test_room import env  # noqa: F401
from test_stuck_receiver import MA, OMI, PINE, RX, make, until  # noqa: F401

SEND = voiceguard.telegram_send  # the real one: the fixtures replace it
LINE = "I sent that, but the player hasn't answered yet."


@pytest.fixture
def p(make, monkeypatch):  # noqa: F811
    late.reset(); x = make(54); x.state = "idle"; x.answers = False; real = x.call
    def call(d, svc, data, target):
        if svc == "media_play" and not x.answers: raise haact.NotKnown("no answer")
        return real(d, svc, data, target)
    monkeypatch.setattr(haact, "_default_call", call); monkeypatch.setattr(media, "resumable", lambda st: next(s for s in st if s["entity_id"] == MA)); yield x
    late.reset()


def resume(): return media.execute(media.classify("Resume."), device=PINE)


def test_the_limit_for_a_start():
    assert haact._patience("media_player", "media_play") == 12 and haact._patience("media_player", "media_pause") == 5 and haact._patience("media_player", "media_next_track") == 5


def test_it_had_started_when_we_gave_up(p, monkeypatch):
    o = haact._default_call
    def call(*a): p.state = "playing"; return o(*a)
    monkeypatch.setattr(haact, "_default_call", call); r = resume(); assert r["ok"] and r["spoken"] == "Playing."


def test_it_starts_before_the_receiver_says_it(p, monkeypatch):
    """The exact case: true when it was decided, no longer when it was said."""
    from omi_pipeline import aloud
    r = resume(); assert not r["ok"] and r["spoken"] == LINE; p.state = "playing"; t = aloud.target("Loft", LINE); aloud.start(t, LINE, lambda *a: None).join(5); assert [x for x, _ in p.said] == ["Playing."]


def test_it_starts_before_the_phone_says_it(p, monkeypatch):
    resume(); p.state = "playing"; monkeypatch.setattr(speak, "prerender", lambda i: None); i = {"device": OMI, "text": LINE, "id": "x"}; monkeypatch.setattr(speak, "managed", lambda d: False); speak._render(i); assert i["text"] == "Playing."


@pytest.mark.parametrize("starts", [True, False])
def test_the_telegram_copy(p, monkeypatch, starts):
    resume(); p.state = "playing" if starts else "idle"; sent = []; monkeypatch.setenv("OMI_TELEGRAM_BOT_TOKEN", "x")
    class R(io.BytesIO): status = 200
    monkeypatch.setattr(urllib.request, "urlopen", lambda u, b, timeout=0: sent.append(b.decode()) or R()); assert SEND(f"PineVoice: {LINE}"); assert ("Playing." in sent[0]) is starts and ("answered+yet" in sent[0]) is not starts


def test_one_that_never_starts_is_reported(p):
    r = resume(); assert not r["ok"] and r["sent"] and r["spoken"] == LINE and late.now(LINE) == LINE


@pytest.mark.parametrize("ha", ["gone", "broken"])
def test_it_cannot_be_seen(p, monkeypatch, ha):
    resume(); p.state = "playing"
    def broken(e): raise OSError
    monkeypatch.setattr(duck, "_getter", broken if ha == "broken" else lambda e: None); assert late.now(LINE) == LINE


def test_an_old_line_means_nothing(p, monkeypatch): resume(); p.state = "playing"; late._lines[LINE]["t"] -= 999; assert late.now(LINE) == LINE


@pytest.mark.parametrize("svc,data,at,want", [("media_next_track", {}, {"media_title": "B"}, True), ("media_next_track", {}, {"media_title": "A"}, False), ("volume_set", {"volume_level": 0.5}, {"volume_level": 0.5}, True), ("volume_set", {"volume_level": 0.5}, {"volume_level": 0.3}, False)])
def test_skip_and_volume(monkeypatch, svc, data, at, want):
    s = {"entity_id": MA, "state": "playing", "attributes": at}; monkeypatch.setattr(duck, "_get", lambda e: s)
    assert media._happened(svc, {"entity_id": MA, **data}, media.track({"entity_id": MA, "state": "playing", "attributes": {"media_title": "A"}})) is want


def test_a_lamp_that_was_only_slow(monkeypatch):
    st = {"state": "off"}; monkeypatch.setattr(haact, "state_of", lambda e: st); L = "I sent that, but Home Assistant hasn't answered yet."
    assert late.line(L, lambda: st["state"] == "on", "Fan is on.") == L; st["state"] = "on"; assert late.now(L) == "Fan is on."
