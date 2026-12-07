import json
import threading
import urllib.request

from omi_pipeline import recent as R, ingest

T0 = 1_800_000_000.0


def put(d, i, text, start=None, dev="omi-phone"):
    import datetime as dt
    s = T0 + 10 * i if start is None else start
    name = f"omi-{dev}-{dt.datetime.fromtimestamp(s).strftime('%Y%m%d-%H%M%S')}.chunk.json"
    (d / name).write_text(json.dumps({"device": dev, "start": s, "end": s + 10, "transcript": text}))


def test_query_window_and_wake(tmp_path):
    put(tmp_path, -200, "ancient")
    put(tmp_path, 0, "we talked about the roof repair quote")
    put(tmp_path, 1, "it was 4000 dollars. Hey, Bob, what")
    put(tmp_path, 2, "did the roofer quote?")
    put(tmp_path, 3, "")
    put(tmp_path, 4, "unrelated later")
    r = R.query(tmp_path, {"minutes": "5"}, now=T0 + 60)
    assert [c["text"] for c in r["chunks"]][0].startswith("we talked")
    assert r["lag_s"] == 10.0
    w = r["wake"]
    assert w["question"] == "what did the roofer quote?"
    assert "roof repair" in w["context"] and "4000" in w["context"]
    assert T0 + 10 < w["detected_at"] < T0 + 20


def test_no_wake_and_device_filter(tmp_path):
    put(tmp_path, 0, "hello bobby", dev="a")
    put(tmp_path, 1, "hey bob", dev="b")
    assert R.query(tmp_path, {"minutes": "5", "device": "a"}, now=T0 + 30)["wake"] is None


def test_endpoint_requires_token(tmp_path, monkeypatch):
    arch = tmp_path / "archive"; arch.mkdir()
    monkeypatch.setenv("OMI_ARCHIVE_DIR", str(arch))
    put(arch, 0, "hey bob how are you", start=__import__("time").time() - 20)
    srv = ingest.make_server(tmp_path / "intake", "127.0.0.1", 0, token="tok")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/v1/transcripts/recent?minutes=5"
    try:
        urllib.request.urlopen(url)
        assert False
    except urllib.error.HTTPError as e:
        assert e.code == 401
    r = json.load(urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": "Bearer tok"})))
    assert r["wake"]["question"] == "how are you"
    srv.shutdown()


def test_question_after_bare_wake_and_gap(tmp_path):
    put(tmp_path, 0, "talking. Hey, Bob.")
    put(tmp_path, 0, "what did I say?", start=T0 + 15)   # 5s gap after the bare wake chunk
    w = R.query(tmp_path, {"minutes": "5"}, now=T0 + 60)["wake"]
    assert w["question"] == "what did I say?"


def test_names_cache_relists_on_change(tmp_path):
    from omi_pipeline import recent
    (tmp_path / "a.chunk.json").write_text("{}")
    assert recent.names(tmp_path) == ["a.chunk.json"]
    import os, time
    (tmp_path / "b.pending").write_text("{}")
    st = os.stat(tmp_path)
    os.utime(tmp_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))  # coarse-mtime filesystems
    assert recent.names(tmp_path) == ["a.chunk.json", "b.pending"]


def test_load_uses_ts_index_and_refreshes_on_new_files(tmp_path):
    from omi_pipeline import recent
    import json, os, time as _t
    now = _t.time()

    def put(dev, t, text):
        ts = __import__("datetime").datetime.fromtimestamp(t).strftime("%Y%m%d-%H%M%S")
        (tmp_path / f"omi-{dev}-{ts}.chunk.json").write_text(json.dumps(
            {"device": dev, "start": t, "end": t + 5, "transcript": text}))

    put("phone", now - 7200, "old")
    put("phone", now - 30, "hey bob what time is it")
    put("glass", now - 20, "other")
    got = recent.load(tmp_path, now - 180, now + 60)
    assert [c["text"] for c in got] == ["hey bob what time is it", "other"]
    assert [c["device"] for c in recent.load(tmp_path, now - 180, now + 60, "glass")] == ["glass"]
    put("phone", now - 5, "new")
    st = os.stat(tmp_path)
    os.utime(tmp_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert [c["text"] for c in recent.load(tmp_path, now - 180, now + 60)][-1] == "new"
    (tmp_path / "omi-phone-x.pending").write_text(json.dumps({"device": "phone", "received_at": now}))
    os.utime(tmp_path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000))
    assert recent.pending(tmp_path, "phone", now)
