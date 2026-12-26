"""2026-12-24 15:10: a question 3 s after an answer was refused by the gateway, and the backup answer knew no calendar."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from omi_pipeline import responder

BUSY = (409, {"ok": False, "error": "hook agent run was rejected because the target session changed"})
SAID = (409, {"ok": False, "error": 'Session "agent:voice:hook:voice:room" changed while starting work. Retry.'})


@pytest.fixture
def gateway(monkeypatch):
    todo, got = [], []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def do_POST(self):
            got.append((self.headers["Idempotency-Key"], json.loads(self.rfile.read(int(self.headers["content-length"])))))
            code, body = todo.pop(0)
            d = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code); self.send_header("content-length", str(len(d))); self.end_headers(); self.wfile.write(d)
    s = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    monkeypatch.setenv("OMI_OPENCLAW_HOOK_URL", f"http://127.0.0.1:{s.server_address[1]}"); monkeypatch.setenv("OMI_OPENCLAW_HOOK_TOKEN", "x")
    slept = []
    monkeypatch.setattr(responder.time, "sleep", slept.append)

    def ask(*answers):
        todo[:] = answers; got.clear(); slept.clear()
        b = responder.OpenClawAnswer(fallback=type("F", (), {"answer": lambda *a: "Backup."})())
        return b.answer("What's on my calendar?", "", "omi-phone"), list(got), list(slept)
    yield ask
    s.shutdown()


@pytest.mark.parametrize("no", [BUSY, SAID])
def test_a_refusal_before_the_start_is_asked_once_more(gateway, no, capsys):
    r, got, slept = gateway(no, (200, {"ok": True}))
    assert r is None and slept == [0.5] and len(got) == 2 and got[0][1] == got[1][1]
    assert "asking once more" in capsys.readouterr().out


def test_only_once(gateway, capsys):
    r, got, _ = gateway(BUSY, BUSY)
    out = capsys.readouterr().out
    assert r == "Backup." and len(got) == 2 and "backup answer" in out and "calendar" not in out


@pytest.mark.parametrize("no", [(409, {"ok": False, "error": "something else"}), (409, b"not json"), (409, b""), (409, b"[]"), (502, BUSY[1]), (503, {"ok": False, "error": "hook agent run did not start before admission timeout"}),
                                (500, SAID[1]), (400, SAID[1]), (200, {"ok": False, "error": "no"})])
def test_nothing_else_is_repeated(gateway, no):
    r, got, slept = gateway(no, (200, {"ok": True}))
    assert r == "Backup." and len(got) == 1 and slept == []


def test_a_timeout_is_not_repeated(gateway, monkeypatch):
    n = []

    def slow(*a, **k):
        n.append(1); raise TimeoutError("timed out")
    monkeypatch.setattr(responder.urllib.request, "urlopen", slow)
    assert gateway()[0] == "Backup." and n == [1]
