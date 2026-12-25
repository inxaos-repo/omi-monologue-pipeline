"""2026-12-25 15:03: the music went downstairs, and the agent took "spoken" in the result for something he had already heard."""
import json
import threading
import urllib.request

import pytest

from omi_pipeline import ingest, musicmove


def test_the_agent_reads_that_nothing_was_said():
    r = musicmove.for_agent({"ok": True, "handled": True, "spoken": "Music moved downstairs.", "source": "x"}, True)
    assert r["say"] == "Music moved downstairs." and "NOT SAID YET" in r["note"] and not {"spoken", "handled"} & set(r) and r["ok"] and r["source"] == "x"


@pytest.mark.parametrize("r,aloud", [({"ok": True, "spoken": "Moved."}, False), ({"ok": False, "error": "no"}, True)])
def test_otherwise_it_stays(r, aloud):
    assert musicmove.for_agent(r, aloud) == r  # bob-music reads "spoken", and has no speaker


@pytest.mark.parametrize("ok", [True, False])
def test_over_http(monkeypatch, tmp_path, ok):
    monkeypatch.setattr(musicmove, "execute", lambda *a, **k: {"ok": ok, "handled": True, "spoken": "Line."})
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ingest.make_handler(tmp_path, "t")); threading.Thread(target=srv.serve_forever, daemon=True).start()
    def go(body):
        q = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}/v1/ha/music_move", json.dumps(body).encode(), {"Authorization": "Bearer t", "Content-Type": "application/json"}); return json.loads(urllib.request.urlopen(q, timeout=5).read())
    try:
        a, b = go({"target": "downstairs", "device": "voice-pe#1"}), go({"target": "downstairs"})
    finally:
        srv.shutdown()
    assert a["say"] == "Line." and "spoken" not in a and a["ok"] == ok and b["spoken"] == "Line." and "say" not in b
