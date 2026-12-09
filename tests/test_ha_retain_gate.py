from omi_pipeline import haact, memory


def test_ha_events_not_retained_by_default(monkeypatch):
    sent = []
    monkeypatch.delenv("OMI_HA_RETAIN", raising=False)
    monkeypatch.setenv("HINDSIGHT_API_KEY", "x")
    monkeypatch.setattr(memory, "retain", lambda b, timeout=0: sent.append(b))
    haact._retain_q[:] = [{"ts": 1.0, "source": "bob_other", "path": "token"}]
    assert haact.flush_retain() == 0 and not sent and not haact._retain_q


def test_ha_retain_opt_in(monkeypatch):
    sent = []
    monkeypatch.setenv("OMI_HA_RETAIN", "1")
    monkeypatch.setenv("HINDSIGHT_API_KEY", "x")
    monkeypatch.setattr(memory, "retain", lambda b, timeout=0: sent.append(b))
    haact._retain_q[:] = [{"ts": 1.0, "source": "bob_other", "path": "token"}]
    assert haact.flush_retain() == 1 and "source:home-assistant" in sent[0][0]["tags"]
