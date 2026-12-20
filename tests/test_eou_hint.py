"""Phone eou hint endpointing + in-process chunk cache (turn 82034d8da2a844dc, 2026-12-20)."""
import datetime as dt
import json

import pytest

from omi_pipeline import recent as R, responder

T0 = 1_800_000_000.0


def _ts(t):
    return dt.datetime.fromtimestamp(t).strftime("%Y%m%d-%H%M%S")


@pytest.fixture(autouse=True)
def _clean():
    R._HINTS.clear(); R._STORED.clear(); R._MEM.clear(); R._DISK.clear()
    yield
    R._HINTS.clear(); R._STORED.clear(); R._MEM.clear(); R._DISK.clear()


def ch(name, text, s, e, turn=True):
    return {"name": name, "device": "d", "start": s, "end": e, "text": text, "transcribed_at": e + 0.5,
            "received_at": e + 0.1, "music": None, "turn": turn, "wake": R.has_wake(text)}


def _wake(cs):
    w = R.find_wake(cs)
    assert w and w.get("question")
    return w


def test_hint_endpoints_after_grace_when_eou_chunk_untranscribed():
    cs = [ch("omi-d-1", "Hey Bob, what time is it in Tokyo?", T0, T0 + 3)]
    R.note_stored("d", "omi-d-1.ogg", 9000, False, at=T0 + 3.1)
    R.note_stored("d", "omi-d-2.ogg", 872, True, at=T0 + 3.4)
    w = _wake(cs)
    assert responder.endpoint_reason(w, cs, T0 + 3.5) != "eou_hint"  # inside the 0.3 s grace
    assert responder.endpoint_reason(w, cs, T0 + 3.8) == "eou_hint"
    assert responder.endpoint_debug(w, cs, T0 + 3.8)["eou_hint_s"] == 0.4


def test_hint_waits_for_earlier_turn_chunk_transcript():
    cs = [ch("omi-d-1", "Hey Bob, what time is it in Tokyo?", T0, T0 + 3)]
    R.note_stored("d", "omi-d-1.ogg", 9000, False, at=T0 + 3.1)
    R.note_stored("d", "omi-d-0.ogg", 9000, False, at=T0 + 3.2)  # e.g. pre-roll, not transcribed
    R.note_stored("d", "omi-d-2.ogg", 872, True, at=T0 + 3.4)
    assert responder.endpoint_reason(_wake(cs), cs, T0 + 4.5) != "eou_hint"


def test_hint_waits_when_eou_chunk_is_big():
    cs = [ch("omi-d-1", "Hey Bob, what time is it in Tokyo?", T0, T0 + 3)]
    R.note_stored("d", "omi-d-1.ogg", 9000, False, at=T0 + 3.1)
    R.note_stored("d", "omi-d-2.ogg", 20000, True, at=T0 + 3.4)
    assert responder.endpoint_reason(_wake(cs), cs, T0 + 4.5) != "eou_hint"


def test_hint_respects_unfinished_shape():
    cs = [ch("omi-d-1", "Hey Bob, what's the name of the", T0, T0 + 3)]
    R.note_stored("d", "omi-d-1.ogg", 9000, False, at=T0 + 3.1)
    R.note_stored("d", "omi-d-2.ogg", 872, True, at=T0 + 3.4)
    assert responder.endpoint_reason(_wake(cs), cs, T0 + 4.0) is None


def test_hint_ignored_when_pending_asr_or_disabled(monkeypatch):
    cs = [ch("omi-d-1", "Hey Bob, what time is it in Tokyo?", T0, T0 + 3)]
    R.note_stored("d", "omi-d-2.ogg", 872, True, at=T0 + 3.4)
    w = _wake(cs)
    w["_pending"] = True
    assert responder.endpoint_reason(w, cs, T0 + 4.0) is None
    w.pop("_pending")
    monkeypatch.setenv("OMI_EOU_HINT", "0")
    assert responder.endpoint_reason(w, cs, T0 + 4.0) != "eou_hint"


def test_old_hint_from_before_wake_is_ignored():
    R.note_stored("d", "omi-d-0.ogg", 872, True, at=T0 - 20)
    cs = [ch("omi-d-1", "Hey Bob, what time is it in Tokyo?", T0, T0 + 3)]
    assert responder.endpoint_reason(_wake(cs), cs, T0 + 4.0) != "eou_hint"


def test_put_is_visible_before_disk_write_and_disk_cache(tmp_path):
    doc = {"start": T0, "end": T0 + 3, "transcript": "Hey Bob, pause my Spotify.", "device": "d", "turn": True}
    R.put(tmp_path, f"omi-d-{_ts(T0)}.chunk.json", doc, at=T0 + 3.5)
    cs = R.load(tmp_path, T0 - 10, T0 + 10, "d")
    assert [c["text"] for c in cs] == ["Hey Bob, pause my Spotify."]
    assert cs[0]["transcribed_at"] == T0 + 3.5
    # disk-only doc: read once, then served from the (mtime, size) cache
    f = tmp_path / f"omi-d-{_ts(T0 + 5)}.chunk.json"
    f.write_text(json.dumps({**doc, "start": T0 + 5, "end": T0 + 6, "transcript": "x."}))
    R._LIST.clear(); R._CHUNKS.clear()
    assert len(R.load(tmp_path, T0 - 10, T0 + 10, "d")) == 2
    assert str(f) in R._DISK
