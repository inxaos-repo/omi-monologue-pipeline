import json
import os
import time

from omi_pipeline import archive_mover as am


def _f(p, age_days, now):
    p.write_text("x")
    t = now - age_days * 86400
    os.utime(p, (t, t))


def test_moves_old_outputs_keeps_new_and_protected(tmp_path):
    now = time.time()
    a, i = tmp_path / "archive", tmp_path / "intake"
    a.mkdir(); i.mkdir(); (a / "lyrics").mkdir()
    for n in ["omi-x-20261101-000000.chunk.json", "omi-x-20261101-000000.ogg",
              "omi-x-20261101-000000.result.json", "session-x.session.json", "session-x.md",
              "omi-y-20261101-000000.chunk.json", "diarize-usage.json", "a.pending"]:
        _f(a / n, 20, now)
    _f(a / "omi-new.chunk.json", 1, now)
    _f(i / "omi-x-20261101-000000.ogg", 20, now)
    _f(i / "omi-y-20261101-000000.ogg", 20, now)
    _f(i / "speak-playback.jsonl", 20, now)
    (i / ".omi-state.json").write_text(json.dumps({
        "omi-x-20261101-000000.ogg": {"status": "held"},
        "omi-y-20261101-000000.ogg": {"status": "transcribed"}}))
    out = am.run(a, i, 7, batch=2, sleep_s=0, now=now)
    assert out["archive"][0] == 5 and out["intake"][0] == 1
    left = sorted(os.listdir(a))
    assert left == ["a.pending", "diarize-usage.json", "lyrics", "omi-new.chunk.json",
                    "omi-y-20261101-000000.chunk.json"]
    assert sorted(os.listdir(i)) == [".omi-state.json", "omi-y-20261101-000000.ogg", "speak-playback.jsonl"]
    month = time.strftime("%Y-%m", time.localtime(now - 20 * 86400))
    assert (tmp_path / "archive-old" / month / "session-x.md").exists()
    assert (tmp_path / "intake-old" / month / "omi-x-20261101-000000.ogg").exists()
    rows = open(out["manifest"]).read().splitlines()
    assert len(rows) == 6 and all(len(r.split("\t")) == 2 for r in rows)


def test_dry_run_moves_nothing(tmp_path):
    now = time.time()
    a, i = tmp_path / "archive", tmp_path / "intake"
    a.mkdir(); i.mkdir()
    _f(a / "omi-x.chunk.json", 20, now)
    out = am.run(a, i, 7, sleep_s=0, dry_run=True, now=now)
    assert out["archive"][0] == 1 and (a / "omi-x.chunk.json").exists()
    assert not (tmp_path / "archive-old").exists()
