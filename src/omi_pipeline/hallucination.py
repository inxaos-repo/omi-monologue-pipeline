"""Whisper silence-hallucination filtering.

Whisper invents text ("Thank you.", "Thanks for watching!", "you") on silence.
We (1) enable VAD, (2) drop low-confidence segments, (3) drop segments whose
*entire* text is a known hallucination phrase (optionally repeated).
All thresholds are env-configurable.
"""
from __future__ import annotations

import os
import re
import sys

from . import guests

PHRASES = {
    "thank you", "thank you very much", "thank you so much", "thanks", "thanks for watching",
    "thank you for watching", "thanks for watching and see you next time", "thank you for listening",
    "you", "bye", "bye bye", "goodbye", "subscribe", "please subscribe",
    "please subscribe to my channel", "like and subscribe", "dont forget to subscribe",
    "subtitles by the amaraorg community", "see you next time", "see you in the next video",
    "i'll see you next time",
}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() not in ("0", "false", "no", "off", "")


def vad_enabled() -> bool:
    return _env_bool("OMI_WHISPER_VAD", True)


def vad_parameters() -> dict:
    return {"min_silence_duration_ms": int(_env_float("OMI_VAD_MIN_SILENCE_MS", 500))}


def thresholds() -> dict:
    return {"no_speech": _env_float("OMI_NO_SPEECH_THRESHOLD", 0.6),
            "logprob": _env_float("OMI_LOGPROB_THRESHOLD", -1.0),
            "compression": _env_float("OMI_COMPRESSION_RATIO_THRESHOLD", 2.4)}


def normalize(text: str) -> str:
    t = text.lower().replace("\u2019", "'")
    t = re.sub(r"[^\w\s']", " ", t).replace("'", "")
    return re.sub(r"\s+", " ", t).strip()


_PHRASES_N = {normalize(p) for p in PHRASES}


def is_hallucination_phrase(text: str) -> bool:
    n = normalize(text)
    if not n:
        return True
    if n in _PHRASES_N:
        return True
    # whole text is one phrase repeated ("thank you thank you", "you you you")
    for p in _PHRASES_N:
        if re.fullmatch(rf"(?:{re.escape(p)} ?)+", n):
            return True
    return False


def _get(seg, key, default=None):
    return seg.get(key, default) if isinstance(seg, dict) else getattr(seg, key, default)


def drop_reason(seg, th: dict | None = None) -> str | None:
    th = th or thresholds()
    text = _get(seg, "text", "") or ""
    nsp, lp, cr = _get(seg, "no_speech_prob"), _get(seg, "avg_logprob"), _get(seg, "compression_ratio")
    if nsp is not None and lp is not None and nsp > th["no_speech"] and lp < th["logprob"]:
        return f"no_speech_prob={nsp:.2f} avg_logprob={lp:.2f}"
    if cr is not None and cr > th["compression"]:
        return f"compression_ratio={cr:.2f}"
    if is_hallucination_phrase(text):
        return "hallucination phrase"
    return None


def filter_segments(segs, log=None) -> str:
    """Return joined text of kept segments; logs each dropped segment."""
    log = log or (lambda m: print(f"[omi] {m}", file=sys.stderr))
    th, kept, dropped = thresholds(), [], 0
    for s in segs:
        text = (_get(s, "text", "") or "").strip()
        why = drop_reason(s, th)
        if why:
            dropped += 1
            if text:
                log(f"dropped segment ({why}): {guests.words(text)}")
        else:
            kept.append(text)
    if dropped:
        log(f"hallucination filter: kept {len(kept)} dropped {dropped} segments")
    return " ".join(kept).strip()
