"""With guests here, or when nobody knows, no heard word goes to the normal output. And a bad number in the settings doesn't cost him the answer."""
import ast
import glob
import json
import re
import time
import urllib.request

import pytest

from omi_pipeline import aloud, clips, duck, env as settings, goon, guests, hallucination, ledger, media, recent, responder, room, wakestitch
from test_goes_on import b, PHONE, PINE  # noqa: F401
from test_own_words import BOB, n, said  # noqa: F401
from test_room import env, srv  # noqa: F401

ON = ['{"on": true}', '{"on": tr', "[]", ""]
SAY = ["Read by example, 35.", "Read by example, 35. Umbrella.", "Pineapple umbrella for the", "Umbrella.", "What time is the pineapple meeting?", "Add pineapple to the list."]


def switch(state):
    guests._path().parent.mkdir(parents=True, exist_ok=True); guests._path().write_text(state)


def words(out):
    return [w for w in ("read by", "umbrella", "pineapple", "example", "meeting") if w in out.lower()]


@pytest.mark.parametrize("state", ON + ['{"on": false}'])
def test_what_the_room_and_the_phone_heard(n, capfd, state):  # noqa: F811
    ownwords_seen()
    switch(state)
    for q in SAY:
        t = time.time(); said(t - 15, None, BOB); room._woke[PINE] = t - 3; room.run(PINE, q, be=n.agent, wait=0.1)
        room._woke[PINE] = time.time() - 3; room.run(PINE, q, be=n.agent, wait=0.1)  # the same again: a duplicate
    n.t = time.time() - 6; n.wakes(); n.says("Add pineapple to the list."); n.says("And an umbrella.")
    responder._no_answer(PHONE, {"question": "Pineapple umbrella?"}, "test") if hasattr(responder, "_no_answer") else None
    got = capfd.readouterr(); out = got.out + got.err; assert out
    assert bool(words(out)) == (state == '{"on": false}'), out


def ownwords_seen():
    from omi_pipeline import ownwords
    ownwords._noted.clear()


@pytest.mark.parametrize("state", ON)
def test_a_dropped_piece_and_a_search(srv, capfd, state):  # noqa: F811
    switch(state)
    hallucination.filter_segments([{"text": "Pineapple umbrella.", "no_speech_prob": 0.99, "avg_logprob": -3.0, "compression_ratio": 9.0}])
    try:
        urllib.request.urlopen(f"{srv}/v1/ha/search?q=pineapple", timeout=3)
    except OSError:
        pass
    time.sleep(0.05); got = capfd.readouterr(); assert "dropped segment" in got.err and "/v1/ha/search?..." in got.err and not words(got.out + got.err)


def test_no_print_shows_words_by_itself():
    """Every place there is, also the ones the cases above don't reach."""
    bad = []
    for p in glob.glob("src/omi_pipeline/*.py"):
        s = open(p).read()
        for c in ast.walk(ast.parse(s)):
            if isinstance(c, ast.Call) and (getattr(c.func, "id", "") in ("print", "log", "_log")):
                for v in ast.walk(c):
                    if isinstance(v, ast.FormattedValue) and re.search(r"\b(text|question|full|kept|heard|transcript)\b", src := ast.get_source_segment(s, v.value) or "") and not re.search(r"guests\.words|\blen\(", src):
                        bad.append((p, c.lineno, src))
    assert bad == []


BAD = ["", "  ", "soon", "nan", "inf", "1,5"]


@pytest.mark.parametrize("bad", BAD)
def test_a_bad_number_is_the_default_and_said_once(monkeypatch, capfd, bad):
    settings._told.clear()
    for f, d in ((goon._f, 15), (ledger._f, 15), (responder._f, 15), (room._f, 15), (wakestitch._f, 15), (duck._env, 15.0)):
        monkeypatch.setenv("OMI_HELD_S", bad); assert f("OMI_HELD_S", d) == 15
    assert capfd.readouterr().out.count("OMI_HELD_S") == 1
    monkeypatch.setenv("OMI_HELD_S", "0.5"); assert goon._f("OMI_HELD_S", "15") == 0.5
    monkeypatch.setenv("OMI_LEDGER_MOMENT_S", "-1"); assert ledger._f("OMI_LEDGER_MOMENT_S", "2") == -1  # this one is switched off that way


@pytest.mark.parametrize("bad", [None, "", "soon"])
@pytest.mark.parametrize("way", ["room", "phone"])
def test_he_still_gets_his_answer(n, monkeypatch, bad, way):  # noqa: F811
    """Every number setting at once, through both ways in. None = nothing is set, as a yardstick."""
    names = sorted(set(re.findall(r'(?:_f|_env|num)\("(OMI_[A-Z_]+)"', "".join(open(p).read() for p in glob.glob("src/omi_pipeline/*.py")))))
    assert {"OMI_HELD_S", "OMI_ALOUD_DIP_CHARS", "OMI_PAUSED_WAIT_S", "OMI_CLIP_AFTER_S", "OMI_WENT_ON_S"} <= set(names)
    for k in names: monkeypatch.delenv(k, raising=False) if bad is None else monkeypatch.setenv(k, bad)
    if way == "room":
        room._woke[PINE] = time.time() - 3; o = room.run(PINE, "What is on my list for tomorrow?", be=n.agent, wait=3); assert o["text"] and len(n.agent.asked) == 1
    else:
        n.t = time.time() - 6; n.wakes(); n.says("What is the weather like in Paris?"); [n.check(n.t + x) for x in (3, 6, 12)]; assert len(n.agent.asked) == 1


def test_the_numbers_of_a_room(monkeypatch, capfd):
    settings._told.clear(); c = {"player": "media_player.ma", "volume": "media_player.rx", "of": 0, "listen": "low", "before": "", "voice": 60, "above": None, "max": "loud", "fade": "yes", "fade_ms": [], "after_pause": "NETWORK"}
    monkeypatch.setenv("OMI_ROOM_VOICE", json.dumps({"Loft": c}))
    for _ in range(3): r = aloud.rooms()["loft"]
    assert set(r) == {"player", "volume", "voice", "after_pause"} and aloud.voice_level(r, 0.5) == pytest.approx(min(0.75, max(0.5 + 3 / 80, 15 / 80))) and aloud.listening_level("media_player.rx") is None
    out = capfd.readouterr().out; assert out.count("OMI_ROOM_VOICE") == 5 and "fade" in out
