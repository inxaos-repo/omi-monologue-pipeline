#!/usr/bin/env python3
"""Run before a Home Assistant update: does bob_voice's listening.py still fit the new version?

    uv run --no-project --python 3.14 --with "pymicro-vad<2" --with pyspeex-noise python check_listening.py 2027.1.0 [question.wav]

Fetches that version's three files from GitHub and changes nothing. Take the two packages in the versions the new release asks for (assist_pipeline/manifest.json).
question.wav (16 kHz, mono): a short question with nothing before it; it shows the gain. Exit 0 = fits, 1 = don't update without a look at listening.py.
"""
import importlib.util
import sys
import tempfile
import types
import urllib.request
import wave
from pathlib import Path

B = "homeassistant.components.assist_pipeline"
URL = "https://raw.githubusercontent.com/home-assistant/core/{}/homeassistant/components/assist_pipeline/{}.py"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def ends(seg, parts):
    n = 0
    for seconds, probability in parts:
        for _ in range(round(seconds * 100)):
            n += 1
            if not seg.process(0.01, probability):
                return n / 100
    return None


def main() -> int:
    version, wav = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None
    for n in ("homeassistant", "homeassistant.components", B):
        sys.modules[n] = types.ModuleType(n)
        sys.modules[n].__path__ = []
    with tempfile.TemporaryDirectory() as tmp:
        return check(version, wav, Path(tmp))


# what hear_out.py takes hold of; without one of these a pause ends the listening again, as Home Assistant does it
HOLDS = {"assist_pipeline/default_pipeline": ("class _DefaultPipelineProcessor", "async def speech_to_text(", "internal_async_process_audio_stream", "stt_vad = VoiceCommandSegmenter(",
                                              "if not stt_vad.process(", "self.intent_agent.id", "def satellite_id("),
         "stt/entity": ("async def internal_async_process_audio_stream(",), "stt/models": ("class SpeechResult:",)}


def check(version, wav, d) -> int:
    for f in ("const", "vad", "audio_enhancer"):
        (d / f"{f}.py").write_bytes(urllib.request.urlopen(URL.format(version, f), timeout=20).read())
    load(f"{B}.const", d / "const.py")
    vad, enhancer = load(f"{B}.vad", d / "vad.py"), load(f"{B}.audio_enhancer", d / "audio_enhancer.py")
    listening = load("listening", Path(__file__).parent / "custom_components/bob_voice/listening.py")

    def heard():
        with wave.open(wav) as w:
            b = w.readframes(w.getnframes()) + bytes(32000 * 16)
        e, seg = enhancer.MicroVadSpeexEnhancer(0, 0, True), vad.VoiceCommandSegmenter()
        return next((i / 32000 for i in range(0, len(b) - 319, 320) if not seg.process(0.01, e.enhance_chunk(b[i : i + 320], 0).speech_probability)), None)

    before = heard() if wav else None
    ok = {"it installs": listening.install()}
    if ok["it installs"]:
        S = vad.VoiceCommandSegmenter
        ok["silence ends after 8 s"] = 7.95 < (ends(S(), [(20, 0.0)]) or 0) < 8.05
        ok["a late speaker is not cut off"] = all((ends(S(), [(t, 0.0), (2, 0.9), (5, 0.0)]) or 0) > t + 2 for t in (5.5, 6.5, 7.8))
        ok["a normal request ends normally"] = 2 < (ends(S(), [(0.3, 0.0), (2, 0.9), (5, 0.0)]) or 0) < 3.5
        ok["the detector answers at once"] = enhancer.MicroVadSpeexEnhancer(0, 0, True).vad.Process10ms(bytes(320)) >= 0
        if wav:
            after = heard()
            print(f"a short question: {before} s before, {after} s with bob_voice")
            ok["a short question is noticed"] = after is not None and after < 5
    for f, holds in HOLDS.items():
        text = urllib.request.urlopen(URL.format(version, "x").replace("assist_pipeline/x", f), timeout=20).read().decode()
        ok[f"hearing him out: {f}"] = all(h in text for h in holds)
    for what, good in ok.items():
        print("ok  " if good else "FAIL", what)
    return 0 if all(ok.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
