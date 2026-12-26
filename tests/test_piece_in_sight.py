"""A piece that has arrived is known all the time: while it is transcribed, while it is written, and after it. 2026-12-26 06:25: the piece after "Hey Bob, go
ahead." had been there for 0.6 s and was transcribed, but not written yet. Just then the server looked, and "go ahead." was answered as all he had said."""
import argparse
import json
import time

import pytest
from test_goes_on import PHONE, b, env  # noqa: F401

from omi_pipeline import cli, playback, recent, responder, wakestitch

REAL_PENDING = recent.pending
LEAD, REST, WHOLE = "Hey Bob, go ahead.", "and start on those 144.", "Hey Bob, go ahead and start on those 144."


@pytest.fixture
def way(b, monkeypatch, tmp_path):  # noqa: F811
    """The real way of a piece, with a look by the server at every step of it."""
    monkeypatch.setattr(recent, "pending", REAL_PENDING)
    now = time.time(); b.t = now - 2.9; b.wake = b.t + 0.7; b.looks = []
    b.piece(LEAD, 0.7, preroll=True)
    inbox = tmp_path / "in"; inbox.mkdir(exist_ok=True)
    f = inbox / f"omi-{PHONE}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(b.t))}-7.ogg"; f.write_bytes(b"x")
    f.with_name(f.name + ".turn").write_text(json.dumps({"wake_ms": int(b.wake * 1000), "preroll": False})); f.with_name(f.name + ".eou").write_text("1")

    def look(step, ret=None):
        def there(*a, **k):
            b.check(time.time()); b.looks.append((step, [x["q"] for x in b.agent.asked])); return ret(*a, **k) if callable(ret) else ret
        return there
    monkeypatch.setattr("omi_pipeline.review.duration", lambda p: 1.62)
    monkeypatch.setattr(cli, "_transcribe", look("transcribing", REST)); monkeypatch.setattr(playback, "check", look("before it is written")); monkeypatch.setattr(cli, "_kick", look("written"))
    monkeypatch.setattr(wakestitch, "stitch", lambda *a, **k: (time.sleep(0.3), {"from": "x", "text": WHOLE, "chunks": [], "skip_s": 0.0, "audio_s": 2.3, "ms": 300})[1])
    b.file, b.args = f, argparse.Namespace(archive_dir=str(b.arch), keep_in_archive=False)
    return b


def test_the_real_case(way):
    cli.transcribe_chunk(way.file, way.args); assert {s for s, _ in way.looks} >= {"transcribing", "before it is written", "written"}
    assert all(q == [] for s, q in way.looks if s != "written")
    time.sleep(0.5); [way.check(time.time() + x) for x in (0, 1, 2)]; assert [x["q"].replace(". and", " and") for x in way.agent.asked] == ["go ahead and start on those 144."]


def test_a_piece_that_comes_while_the_server_looks(way, monkeypatch):
    """The pieces are read, then this one is written and its marker goes, then the markers are asked."""
    load, marker = recent.load, way.arch / f"{way.file.stem}.pending"
    marker.write_text(json.dumps({"device": PHONE, "received_at": time.time()})); recent.note(way.arch, marker.name)

    def slow(*a, **k):
        r = load(*a, **k); cli._seen(marker); return r
    monkeypatch.setattr(recent, "load", slow); way.check(time.time()); assert way.agent.asked == []


@pytest.mark.parametrize("step", ["_transcribe", "playback"])
def test_a_failed_piece_holds_nobody_up(way, monkeypatch, step):
    def fails(*a, **k): raise RuntimeError("no")
    monkeypatch.setattr(*((cli, "_transcribe", fails) if step == "_transcribe" else (playback, "check", fails)))
    with pytest.raises(RuntimeError): cli.transcribe_chunk(way.file, way.args)
    assert not recent.pending(way.arch, PHONE) and not list(way.arch.glob("*.pending")); way.check(time.time() + 1); assert [x["q"] for x in way.agent.asked] == ["go ahead."]


def test_other_devices_do_not_wait(way):
    (way.arch / "omi-other-1.pending").write_text(json.dumps({"device": "omi-other", "received_at": time.time()})); recent.note(way.arch, "omi-other-1.pending")
    assert recent.pending_devices(way.arch) == {"omi-other"}; way.check(time.time() + 1); assert len(way.agent.asked) == 1


# --- the phone calls the first piece the end of the sentence, and he goes on: the next piece is already here, not transcribed yet
@pytest.fixture
def eou(b, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(recent, "pending", REAL_PENDING)
    b.t = time.time() - 2.3; b.wake = b.t + 0.7; b.piece("Hey Bob.", 0.7, preroll=True); b.piece("Go ahead.", 1.5, eou=True); b.marker = b.arch / f"omi-{PHONE}-next.pending"

    def coming(on):
        b.marker.write_text(json.dumps({"device": PHONE, "received_at": time.time()})) if on else b.marker.unlink()
        recent.note(b.arch, b.marker.name, present=on)
    b.coming = coming; return b


def test_the_first_piece_has_the_end_mark_and_more_is_here(eou):
    now = time.time(); eou.coming(True); [eou.check(now + x) for x in (0, 0.3, 0.6)]; assert eou.agent.asked == []
    eou.t = now - 0.1; eou.piece("and start on those 144.", 0.5, eou=True); eou.coming(False); [eou.check(now + x) for x in (0.8, 1.2, 2, 3)]
    assert len(eou.agent.asked) == 1 and "ahead" in eou.agent.asked[0]["q"] and "144" in eou.agent.asked[0]["q"]


def test_nothing_more_is_here(eou):
    eou.check(time.time()); assert [x["q"] for x in eou.agent.asked] == ["Go ahead."]  # as before, without a wait


def test_a_piece_that_never_comes_holds_it_up_a_moment(eou):
    now = time.time(); eou.coming(True); eou.check(now + 0.9); assert eou.agent.asked == []; eou.check(now + 1.7); assert [x["q"] for x in eou.agent.asked] == ["Go ahead."]
