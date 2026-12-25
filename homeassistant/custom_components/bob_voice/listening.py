"""Home Assistant misses the start of a short question asked right after the wake word, and then listens for 15 s.

Its speech detector gives no result for the first 0.76 s, and wants 0.3 s of speech after that. "What time is it?" is over by then. Measured 2026-12-25.
Two small changes to Home Assistant's own classes, for every speaker, only while they look as expected:
- the detector gets 0.8 s of silence before the real sound, so it hears from the first moment;
- when no speech was noticed for 8 s, listening ends, unless speech is just starting. The sound goes to speech-to-text as always, so nothing that was said is lost.
"""

import functools
import logging

_LOGGER = logging.getLogger(__name__)
WARM_UP_CHUNKS = 80  # of 10 ms
NO_SPEECH_SECONDS = 8.0


def install() -> bool:
    """Once per start. False = this Home Assistant looks different: nothing is changed."""
    try:
        from homeassistant.components.assist_pipeline.audio_enhancer import MicroVadSpeexEnhancer
        from homeassistant.components.assist_pipeline.const import BYTES_PER_CHUNK
        from homeassistant.components.assist_pipeline.vad import VoiceCommandSegmenter

        if getattr(VoiceCommandSegmenter, "bob_voice", False):
            return True
        probe = VoiceCommandSegmenter()
        if not (
            isinstance(probe.in_command, bool)
            and isinstance(probe.timed_out, bool)
            and callable(probe.process)
            and callable(probe.reset)
            and probe.timeout_seconds > NO_SPEECH_SECONDS
            and probe._speech_seconds_left <= probe.speech_seconds
        ):
            raise AttributeError("segmenter")
        silence = bytes(BYTES_PER_CHUNK)
    except Exception as err:  # noqa: BLE001 - never in the way of the voice agent
        _LOGGER.warning("Listening is left as it is: %s", err)
        return False

    real_init, real_process = MicroVadSpeexEnhancer.__init__, VoiceCommandSegmenter.process
    warned: set[str] = set()

    def warn(what: str, err: Exception) -> None:
        if what not in warned:
            warned.add(what)
            _LOGGER.warning("%s, so Home Assistant listens in its own way: %r", what, err)

    @functools.wraps(real_init)
    def init(self, *args, **kwargs) -> None:
        real_init(self, *args, **kwargs)
        try:
            if self.vad is not None:
                for _ in range(WARM_UP_CHUNKS):
                    self.vad.Process10ms(silence)
        except Exception as err:  # noqa: BLE001
            warn("The detector can't be warmed up", err)

    @functools.wraps(real_process)
    def process(self, *args, **kwargs):
        go_on = real_process(self, *args, **kwargs)
        try:
            return _nothing_said(self, go_on, args[0] if args else kwargs["chunk_seconds"])
        except Exception as err:  # noqa: BLE001 - its own answer always counts
            warn("The wait for speech can't be measured", err)
            return go_on

    def _nothing_said(seg, go_on, chunk_seconds):
        if seg.in_command or not go_on:
            seg._bob_waited = 0.0
            return go_on
        seg._bob_waited = getattr(seg, "_bob_waited", 0.0) + float(chunk_seconds)
        if seg._bob_waited < NO_SPEECH_SECONDS or seg._speech_seconds_left < seg.speech_seconds:
            return go_on  # speech that is just starting is never cut off
        seg._bob_waited = 0.0
        seg.timed_out = True
        seg.reset()
        return False

    MicroVadSpeexEnhancer.__init__, VoiceCommandSegmenter.process, VoiceCommandSegmenter.bob_voice = init, process, True
    return True
