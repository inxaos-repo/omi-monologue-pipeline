import os
import time

from omi_pipeline import recent


def _bump(d):
    st = os.stat(d)
    os.utime(d, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))


def test_names_throttles_relist_and_note_is_immediate(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_NAMES_SYNC", "1")
    monkeypatch.setenv("OMI_NAMES_REFRESH_S", "3600")
    (tmp_path / "a.chunk.json").write_text("{}")
    assert recent.names(tmp_path) == ["a.chunk.json"]
    (tmp_path / "b.pending").write_text("{}")
    _bump(tmp_path)
    assert recent.names(tmp_path) == ["a.chunk.json"]  # throttled: no relist yet
    recent.note(tmp_path, "b.pending")
    assert recent.names(tmp_path) == ["a.chunk.json", "b.pending"]
    recent.note(tmp_path, "b.pending", present=False)
    assert recent.names(tmp_path) == ["a.chunk.json"]


def test_names_background_relist(tmp_path, monkeypatch):
    monkeypatch.delenv("OMI_NAMES_SYNC", raising=False)
    monkeypatch.setenv("OMI_NAMES_REFRESH_S", "0")
    (tmp_path / "a.chunk.json").write_text("{}")
    assert recent.names(tmp_path) == ["a.chunk.json"]
    (tmp_path / "c.chunk.json").write_text("{}")
    _bump(tmp_path)
    recent.names(tmp_path)  # kicks a background relist, returns the cached list
    for _ in range(200):
        if "c.chunk.json" in recent.names(tmp_path):
            break
        time.sleep(0.01)
    assert recent.names(tmp_path) == ["a.chunk.json", "c.chunk.json"]


def test_finish_stitch_later_rewrites_chunk_json(tmp_path, monkeypatch):
    import json
    from concurrent.futures import ThreadPoolExecutor
    from omi_pipeline import cli

    kicks = []
    monkeypatch.setattr(cli, "_kick", lambda a, t: kicks.append(t))
    audio = tmp_path / "omi-x-20261209-180000.ogg"
    meta = {"device": "x", "transcript": "turn the lights", "wake_stitch_pending": True}
    (tmp_path / f"{audio.stem}.chunk.json").write_text(json.dumps(meta))
    ex = ThreadPoolExecutor(1)
    fut = ex.submit(lambda: {"text": "hey bob turn the lights"})
    cli._finish_stitch_later(fut, ex, tmp_path, audio, meta, "turn the lights", True)
    f = tmp_path / f"{audio.stem}.chunk.json"
    for _ in range(200):
        d = json.loads(f.read_text())
        if "wake_stitch" in d and kicks:
            break
        time.sleep(0.01)
    assert d["wake_stitch"] == {"text": "hey bob turn the lights"}
    assert "wake_stitch_pending" not in d
    assert kicks == [True]
