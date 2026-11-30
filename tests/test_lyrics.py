import datetime as dt
import json

from omi_pipeline import lyrics as L, memory as M, metrics, recent

LY = """[00:01.00] Is this the real life? Is this just fantasy?
[00:05.00] Caught in a landslide, no escape from reality
[00:10.00] Open your eyes, look up to the skies and see
[00:15.00] I'm just a poor boy, I need no sympathy"""
T0 = 1_800_000_000.0


def setup(tmp_path, monkeypatch, lrc=LY):
    L.configure(tmp_path)
    calls = []

    def fake(path, params, timeout=8):
        calls.append(path)
        return {"syncedLyrics": lrc} if path == "/api/get" else []
    monkeypatch.setattr(L, "_lrclib", fake)
    L.record([{"entity_id": "media_player.kitchen_ma", "state": "playing",
               "attributes": {"media_title": "Bohemian Rhapsody", "media_artist": "Queen",
                              "media_album_name": "A Night at the Opera", "mass_player_type": "player"}}], now=T0)
    return calls


def test_history_dedupes_and_prunes(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    st = [{"entity_id": "media_player.kitchen_ma", "state": "playing",
           "attributes": {"media_title": "Bohemian Rhapsody", "media_artist": "Queen"}},
          {"entity_id": "media_player.spotify_damon", "state": "paused", "attributes": {"media_title": "X"}}]
    assert L.record(st, now=T0 + 60) == 0
    h = L.history()
    assert len(h) == 1 and h[0]["last_seen"] == T0 + 60 and h[0]["source"] == "music_assistant"
    L.record([], now=T0 + 3 * 3600)
    assert L.history() == []


def test_whisper_garbled_lyrics_match_and_cache(tmp_path, monkeypatch):
    calls = setup(tmp_path, monkeypatch)
    metrics.reset() if hasattr(metrics, "reset") else None
    m = L.tag("caught in a land slide no escape from reallity open your eyes", T0 + 30, T0 + 40)
    assert m["music"]["title"] == "Bohemian Rhapsody" and m["music"]["score"] >= 0.6
    L.tag("is this the real life is this just fantasy", T0 + 50, T0 + 60)
    assert calls.count("/api/get") == 1  # cached on disk
    assert "omi_lyrics_matched_total" in metrics.render()


def test_speech_and_out_of_window_not_matched(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    assert L.tag("remind me to call the plumber about the kitchen sink tomorrow", T0 + 30, T0 + 40) == {}
    assert L.tag("caught in a landslide no escape from reality", T0 + 3600, T0 + 3610) == {}
    assert L.tag("is this", T0, T0 + 5) == {}


def test_fail_open_on_lrclib_error(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)

    def boom(*a, **k):
        raise OSError("down")
    monkeypatch.setattr(L, "_lrclib", boom)
    assert L.tag("caught in a landslide no escape from reality", T0 + 30, T0 + 40) == {}
    assert not list((tmp_path / "lyrics" / "cache").iterdir())


def test_memory_and_recent_exclude_music(tmp_path, monkeypatch):
    mus = {"title": "Bohemian Rhapsody", "artist": "Queen", "score": 0.9}
    sess = [{"start": T0, "end": T0 + 10, "transcript": "hey bob what time is it", "device": "d"},
            {"start": T0 + 10, "end": T0 + 20, "transcript": "caught in a landslide", "music": mus, "device": "d"},
            {"start": T0 + 20, "end": T0 + 30, "transcript": "open your eyes", "music": mus, "device": "d"}]
    content = M.build_item(sess, "s1")["item"]["content"]
    assert "landslide" not in content and content.count("[music: Bohemian Rhapsody - Queen]") == 1


def test_recent_flags_music_and_skips_it_for_wake(tmp_path):
    mus = {"title": "Bohemian Rhapsody", "artist": "Queen", "score": 0.9}
    rows = [("the roof quote was 4000", None), ("hey bob is this the real life", mus),
            ("hey bob what did the roofer", None), ("quote?", None), ("caught in a landslide", mus)]
    for i, (t, m) in enumerate(rows):
        d = {"device": "p", "start": T0 + 10 * i, "end": T0 + 10 * i + 10, "transcript": t}
        if m:
            d["music"] = m
        (tmp_path / f"omi-p-{dt.datetime.fromtimestamp(T0 + 10 * i).strftime('%Y%m%d-%H%M%S')}.chunk.json").write_text(json.dumps(d))
    r = recent.query(tmp_path, {"minutes": "5"}, now=T0 + 60)
    assert [bool(c["music"]) for c in r["chunks"]] == [False, True, False, False, True]
    assert "landslide" not in r["text"] and "real life" not in r["text"]
    w = r["wake"]
    assert w["question"] == "what did the roofer quote?"
    assert "real life" not in w["context"] and "4000" in w["context"]


def test_diarize_apply_keeps_music_note():
    from omi_pipeline import diarize
    mus = {"title": "Bohemian Rhapsody", "artist": "Queen", "score": 0.9}
    sess = [{"start": T0, "end": T0 + 10, "transcript": "turn it up", "device": "d"},
            {"start": T0 + 10, "end": T0 + 20, "transcript": "caught in a landslide", "music": mus, "device": "d"}]
    rec = M.build_item(sess, "s1")
    assert all("landslide" not in ln["text"] for ln in rec.get("lines", []))
    out = diarize.apply(rec, {"labels": [{"speaker": "damon", "confidence": 0.9}] * len(rec.get("lines", []))})
    assert "[music: Bohemian Rhapsody - Queen]" in out["item"]["content"] and "landslide" not in out["item"]["content"]
