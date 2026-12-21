import pytest

from omi_pipeline import ledger, media


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_TELEMETRY_DIR", str(tmp_path / "tel"))
    monkeypatch.setenv("OMI_INTAKE_DIR", str(tmp_path / "intake"))
    ledger.reset()
    yield
    ledger.reset()


def test_duplicate_key_cross_pod():
    a = ledger.admit("omi-wake", "p", "skip this track", key="p:c1:1")
    ledger.reset()  # "other pod": no memory, shared claim dir
    b = ledger.admit("omi-wake", "p", "skip this track", key="p:c1:1")
    assert a["act"] and a["reason"] == "new" and not b["act"] and b["reason"] == "duplicate-key"


def test_two_devices_one_wake_acts_once():
    a = ledger.admit("omi-wake", "pendant", "Hey Bob, skip this track.", key="k1", ts=1000.0)
    ledger.reset()  # second pod/device path: must see the first via the shared ledger file
    b = ledger.admit("omi-wake", "phone", "skip this track", key="k2", ts=1003.0)
    c = ledger.admit("omi-wake", "phone", "skip this track", key="k3", ts=1100.0)
    assert a["act"] and not b["act"] and b["reason"] == "duplicate" and b["ref"] == a["event_id"]
    assert c["act"]  # outside the 20 s window


def test_telegram_dictation_and_continuation():
    s = ledger.admit("omi-segment", "p", "remind me to order more filament tomorrow", ts=2000.0)
    t = ledger.admit("telegram", "tg", "Remind me to order more filament tomorrow", ts=2030.0)
    assert t["act"] and t["reason"] == "dictation" and t["ref"] == s["event_id"] and ledger.shadowed(s["event_id"])
    w = ledger.admit("omi-wake", "p", "what's the weather", key="kw", ts=3000.0)
    f = ledger.admit("telegram", "tg", "and tomorrow?", ts=3050.0)
    assert f["act"] and f["reason"] == "continuation" and f["ref"] == w["event_id"]
    assert [e["reason"] for e in ledger.recent(10)][-2:] == ["new", "continuation"]


def test_already_playing_is_noop(monkeypatch):
    monkeypatch.setenv("OMI_HASS_URL", "http://ha")
    monkeypatch.setenv("OMI_HASS_TOKEN", "t")
    calls = []
    monkeypatch.setattr(media, "_ha", lambda m, p, b=None: calls.append((m, p)) or
                        [{"entity_id": "media_player.spotify_damon", "state": "playing", "attributes": {}}])
    r = media.execute({"cmd": "play"})
    assert r["already"] and r["ok"] and calls == [("GET", "/api/states")]
    ev = ledger.already_done({"event_id": "e1"}, r["already"])
    assert ev["reason"] == "already-done" and ev["ref"] == "e1"


def test_async_writer_and_claim_memory(monkeypatch, tmp_path):
    monkeypatch.setenv("OMI_LEDGER_ASYNC", "1")
    a = ledger.admit("omi-wake", "p", "pause the music", key="ka", ts=5000.0)
    assert [e["event_id"] for e in ledger.recent(5)] == [a["event_id"]]  # recent() flushes the queue
    assert list((tmp_path / "tel").glob("ledger-*.jsonl"))
    assert not ledger.claim("ka")  # in-memory fast reject


def test_shared_file_only_read_after_start(monkeypatch):
    a = ledger.admit("omi-wake", "pendant", "skip this track", key="s1", ts=1000.0)
    ledger.reset()
    monkeypatch.setenv("OMI_LEDGER_SHARED_S", "0")  # long-running pod: memory only
    b = ledger.admit("omi-wake", "phone", "skip this track", key="s2", ts=1003.0)
    assert a["act"] and b["act"]
