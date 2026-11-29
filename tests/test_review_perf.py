import json
import time

from omi_pipeline import review


def _mk(archive, i, text):
    (archive / f"omi-x-20261101-0800{i:02d}.result.json").write_text(
        json.dumps({"audio": f"omi-x-20261101-0800{i:02d}.ogg", "transcript": text, "status": "published"}))


def test_index_caches_json_and_picks_up_changes(tmp_path, monkeypatch):
    intake, archive = tmp_path / "in", tmp_path / "ar"
    intake.mkdir(); archive.mkdir()
    for i in range(5):
        _mk(archive, i, f"t{i}")
    idx = review.RecordIndex(intake, archive)
    calls = []
    orig = review._read_json
    idx._json.fn = lambda p: (calls.append(p), orig(p))[1]
    recs, _ = idx.scan()
    assert len(recs) == 5 and len(calls) == 5
    calls.clear()
    idx.scan()
    assert calls == []  # unchanged files not re-read
    time.sleep(0.01)
    _mk(archive, 2, "changed text longer")
    _mk(archive, 9, "new")
    recs, _ = idx.scan()
    assert len(calls) == 2 and len(recs) == 6
    assert any(r["transcript"] == "changed text longer" for r in recs)
    (archive / "omi-x-20261101-080009.result.json").unlink()
    assert len(idx.scan()[0]) == 5


def test_background_index_and_pagination(tmp_path):
    intake, archive = tmp_path / "in", tmp_path / "ar"
    intake.mkdir(); archive.mkdir()
    for i in range(30):
        _mk(archive, i, f"word{i}")
    bi = review.BackgroundIndex(intake, archive, interval=3600)
    recs, sess = bi.get(wait=5)
    assert len(recs) == 30 and sess == {}
    page = review.render_page(recs, limit=10)
    assert "30 of 30 recordings (showing 1-10)" in page and "offset=10" in page
    assert "word29" in page and "word5<" not in page
    page2 = review.render_page(recs, limit=10, offset=20)
    assert "word5<" in page2 and "older recordings" not in page2
    assert "word7" in review.render_page(recs, q="word7", limit=10)


def test_index_cache_persists_across_restarts(tmp_path):
    intake, archive = tmp_path / "in", tmp_path / "ar"
    intake.mkdir(); archive.mkdir()
    for i in range(4):
        _mk(archive, i, f"t{i}")
    cf = tmp_path / "cache.pkl"
    a = review.RecordIndex(intake, archive, cf)
    a.scan(); a.save_cache()
    assert cf.exists()
    b = review.RecordIndex(intake, archive, cf)
    calls = []
    b._json.fn = lambda p: calls.append(p)
    recs, _ = b.scan()
    assert calls == [] and len(recs) == 4


def test_warmup_answers_immediately(tmp_path, monkeypatch):
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer
    intake, archive = tmp_path / "in", tmp_path / "ar"
    intake.mkdir(); archive.mkdir()
    gate = threading.Event()
    orig = review.RecordIndex.scan
    monkeypatch.setattr(review.RecordIndex, "scan", lambda self: (gate.wait(10), orig(self))[1])
    monkeypatch.setenv("OMI_REVIEW_REQUIRE_SSO", "0")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), review.make_review_handler(intake, archive, cache_file=None))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        t = time.monotonic()
        r = urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/review", timeout=5)
        assert r.status == 200 and b"Indexing" in r.read()
        assert time.monotonic() - t < 2
    finally:
        gate.set(); srv.shutdown()


def test_review_runs_in_subprocess(tmp_path, monkeypatch):
    import urllib.request
    monkeypatch.setenv("OMI_REVIEW_REQUIRE_SSO", "0")
    monkeypatch.setenv("OMI_REVIEW_CACHE", "")
    intake, archive = tmp_path / "in", tmp_path / "ar"
    intake.mkdir(); archive.mkdir()
    _mk(archive, 1, "hello")
    rp = review.serve_review_background(intake, archive, "127.0.0.1", 0)
    try:
        assert rp.proc.pid != __import__("os").getpid()
        body = b""
        for _ in range(50):
            body = urllib.request.urlopen(f"http://127.0.0.1:{rp.server_address[1]}/review", timeout=5).read()
            if b"hello" in body:
                break
            time.sleep(0.1)
        assert b"hello" in body
    finally:
        rp.shutdown()
