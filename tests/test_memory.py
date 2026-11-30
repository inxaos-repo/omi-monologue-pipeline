import json

import pytest

from omi_pipeline import memory as M, metrics


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("OMI_DIARIZE_ENABLED", "0")
    monkeypatch.setenv("OMI_TZ", "America/Los_Angeles")
    monkeypatch.setenv("HINDSIGHT_API_KEY", "x")
    metrics.reset()


def sess(tx=("hello", "world"), t0=1_800_000_000.0):
    return [{"name": f"c{i}", "device": "omi-bridge", "start": t0 + 30 * i, "end": t0 + 30 * i + 20,
             "transcript": t} for i, t in enumerate(tx)]


def test_build_item_tags_and_doc_id():
    s = sess()
    s[1]["wake"] = True
    it = M.build_item(s, "sid1")["item"]
    assert it["document_id"] == "omi:sid1"
    assert {"source:omi", "channel:omi-pendant", "speaker:unlabeled", "wake:hey-bob"} <= set(it["tags"])
    assert it["timestamp"].endswith("Z") and "(unlabeled) hello" in it["content"]


def test_enqueue_idempotent_and_send(tmp_path):
    box = M.Outbox(tmp_path)
    assert box.enqueue(sess(), "s1") and not box.enqueue(sess(), "s1")
    got = []
    snd = M.Sender(tmp_path, send=got.append)
    assert snd() and len(got) == 1
    assert (tmp_path / M.SENT / "s1.json").exists()
    assert not box.enqueue(sess(), "s1")  # already sent -> never re-queued
    assert not M.Sender(tmp_path, send=got.append)()


def test_failure_backs_off_and_keeps_item(tmp_path):
    M.Outbox(tmp_path).enqueue(sess(), "s1")
    now = [1000.0]

    def boom(items):
        raise OSError("down")
    snd = M.Sender(tmp_path, send=boom, now=lambda: now[0])
    assert not snd()
    rec = json.loads((tmp_path / M.OUTBOX / "s1.json").read_text())
    assert rec["attempts"] == 1 and rec["next_try"] > now[0]
    assert "omi_memory_failures_total 1" in metrics.render()
    got = []
    snd.send = got.append
    assert not snd()          # still backing off
    now[0] = rec["next_try"] + 1
    assert snd() and got


def test_outbox_bounded_moves_oldest_to_dead(tmp_path):
    box = M.Outbox(tmp_path, max_items=2)
    for i in range(3):
        box.enqueue(sess(), f"s{i}")
    assert len(box.pending()) == 2
    assert len(list((tmp_path / M.DEAD).glob("*.json"))) == 1


def test_empty_session_not_queued(tmp_path):
    assert not M.Outbox(tmp_path).enqueue(sess(tx=("", " ")), "e")
