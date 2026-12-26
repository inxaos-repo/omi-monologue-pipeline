"""Wake-turn stitching regression, on synthetic speech (tests/fixtures/wake_stitch_synthetic, see its README).
Per-chunk STT gives 'Hey, Bob.' + 'was my Spotify.' (the 'pause' falls on the chunk boundary) -> agent path.
Whisper on the decoded+joined audio of the first two chunks: 'Hey, Bob, pause my Spotify.'"""
import json
import shutil
import wave
from pathlib import Path

import pytest

from omi_pipeline import recent as R, responder, wakestitch as W

FIX = Path(__file__).parent / "fixtures" / "wake_stitch_synthetic"
STEMS = [f"omi-omi-phone-20260101-1200{s}" for s in ("00", "01", "03", "05", "07", "09")]
STITCHED = "Hey, Bob, pause my Spotify."
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def _metas():
    return {s: json.loads((FIX / f"{s}.chunk.json").read_text()) for s in STEMS}


def replay(tmp_path, monkeypatch, upto=len(STEMS)):
    """Feed the chunks one by one like transcribe_chunk does; whisper stubbed (per-chunk = what it returned for each,
    stitched wav = for the first two joined)."""
    calls = []

    def stt(p: Path) -> str:
        with wave.open(str(p)) as w:
            calls.append(w.getnframes() / w.getframerate())
        return STITCHED

    metas = _metas()
    arch = tmp_path / "archive"
    arch.mkdir()
    for s in STEMS[:upto]:
        shutil.copy(FIX / f"{s}.ogg", arch / f"{s}.ogg")
        meta = {k: v for k, v in metas[s].items() if k != "audio"}
        ws = W.stitch(arch, arch / f"{s}.ogg", meta, stt)
        if ws:
            meta["wake_stitch"] = ws
        (arch / f"{s}.chunk.json").write_text(json.dumps(meta))
    return arch, calls


@needs_ffmpeg
def test_pause_my_spotify_fast_path(tmp_path, monkeypatch):
    monkeypatch.setenv("OMI_MEDIA_CONTROL", "1")
    arch, calls = replay(tmp_path, monkeypatch, upto=2)
    assert len(calls) == 1 and 1.5 < calls[0] < 4.0  # wake chunk (pre-roll trimmed) + 2.06 s chunk
    m = _metas()
    assert not any("pause" in x["transcript"] for x in m.values())  # no piece has the word: only the joined audio can
    cs = R.load(arch, m[STEMS[0]]["start"] - 10, m[STEMS[-1]]["end"] + 10, "omi-phone")
    w = R.find_wake(cs)
    assert w["stitched"] and w["question"] == "pause my Spotify."
    fi = responder.fast_intent(w)
    assert fi and fi["kind"] == "media" and fi["cmd"]["cmd"] == "pause"


@needs_ffmpeg
def test_full_turn_endpoint_uses_stitched(tmp_path, monkeypatch):
    arch, calls = replay(tmp_path, monkeypatch)
    m = _metas()
    cs = R.load(arch, m[STEMS[0]]["start"] - 10, m[STEMS[-1]]["end"] + 10, "omi-phone")
    w = R.find_wake(cs)
    assert w["question"] == "pause my Spotify." and w["question_complete"]
    # stitching stops at wake_max (+slack): the 10 s chunk 120009 is past the cap
    assert len(calls) == 4
    assert all(c < 14.5 for c in calls)


@needs_ffmpeg
def test_decode_pcm_not_naive_concat():
    a = W.decode(FIX / f"{STEMS[0]}.ogg")
    b = W.decode(FIX / f"{STEMS[1]}.ogg")
    assert abs(len(a) / 32000 - 1.38) < 0.15 and abs(len(b) / 32000 - 2.06) < 0.15


def test_no_stitch_without_wake_or_disabled(tmp_path, monkeypatch):
    arch = tmp_path / "a"
    arch.mkdir()
    m = _metas()[STEMS[1]]
    assert W.stitch(arch, arch / f"{STEMS[1]}.ogg", m, lambda p: "x") is None  # no wake chunk before
    monkeypatch.setenv("OMI_WAKE_STITCH", "0")
    assert W.stitch(arch, arch / f"{STEMS[1]}.ogg", m, lambda p: "x") is None


def test_find_wake_ignores_foreign_stitch():
    T = 1_800_000_000.0
    cs = [{"name": "w", "start": T, "end": T + 1, "text": "Hey Bob,", "music": None},
          {"name": "x", "start": T + 1, "end": T + 3, "text": "my Spotify", "music": None,
           "wake_stitch": {"from": "other", "text": "Hey Bob, play jazz."}}]
    for c in cs:
        c["wake"] = R.has_wake(c["text"])
    w = R.find_wake(cs)
    assert w["question"] == "my Spotify" and not w["stitched"]


def _run(tmp_path, *rows):
    for n, start, end, text, extra in rows:
        (tmp_path / f"omi-omi-phone-20261225-1722{n}.chunk.json").write_text(json.dumps({"device": "omi-phone", "start": start, "end": end, "transcript": text, **extra}))


@pytest.mark.parametrize("tagged,half,want", [(False, "could you pull up the...", 4), (True, "could you pull up the...", 4), (False, "What's the time?", 0)])
def test_the_rest_after_a_pause_is_one_piece_with_the_beginning(tmp_path, monkeypatch, tagged, half, want):
    """2026-12-25 17:22, times as recorded: the second piece starts 24 ms before the wake, and was taken for the beginning."""
    T0 = 1798248000.0; wk = {"wake_ms": (T0 + 121.024) * 1000}; monkeypatch.setattr(W, "_audio", lambda a, n, d: Path(n))
    _run(tmp_path, ("00", T0 + 118, T0 + 120.5, "Hey Bob, could you", wk), ("01", T0 + 121, T0 + 123.02, "I'm going to pull up the", {**wk, "wake_stitch": {"from": "x", "text": half}}), ("03", T0 + 123, T0 + 123.2, "", {**wk, "eou": True}))
    monkeypatch.setattr(W, "_prior", lambda *a: sorted(({**json.loads(f.read_text()), "name": f.name[:-11]} for f in tmp_path.glob("*.chunk.json")), key=lambda d: d["start"]))
    got = W.plan(tmp_path, "omi-omi-phone-20261225-172203-2", {"device": "omi-phone", "start": T0 + 123.2, "end": T0 + 133.02, "transcript": "Bob Voice Research Plan.", **(wk if tagged else {})})
    assert len(got or []) == want and (not got or got[0][0].endswith("172200"))
