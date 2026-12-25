"""Home Assistant misses the start of a short question asked right after the wake word, and then listens for 15 s.

Its speech detector gives no result for the first 0.76 s, and wants 0.3 s of speech after that. "What time is it?" is over by then. Measured 2026-12-25.
Two small changes to Home Assistant's own classes, for every speaker, only while they look as expected:
- the detector gets 0.8 s of silence before the real sound, so it hears from the first moment;
- when no speech was noticed for 6 s, listening ends. The sound goes to speech-to-text as always, so nothing that was said is lost.
"""

import logging

_LOGGER = logging.getLogger(__name__)
WARM_UP_CHUNKS = 80  # of 10 ms
NO_SPEECH_SECONDS = 6.0


def install() -> bool:
    """Once per start. False = this Home Assistant looks different: nothing is changed."""
    try:
        from homeassistant.components.assist_pipeline.audio_enhancer import MicroVadSpeexEnhancer
        from homeassistant.components.assist_pipeline.const import BYTES_PER_CHUNK
        from homeassistant.components.assist_pipeline.vad import VoiceCommandSegmenter

        if getattr(VoiceCommandSegmenter, "bob_voice", False):
            return True
        probe = VoiceCommandSegmenter()
        if not (hasattr(probe, "in_command") and hasattr(probe, "timed_out") and callable(probe.process) and probe.timeout_seconds > NO_SPEECH_SECONDS):
            raise AttributeError("segmenter")
    except Exception as err:  # noqa: BLE001 - never in the way of the voice agent
        _LOGGER.warning("Listening is left as it is: %s", err)
        return False

    real_init, real_process = MicroVadSpeexEnhancer.__init__, VoiceCommandSegmenter.process
    silence = bytes(BYTES_PER_CHUNK)

    def init(self, *args, **kwargs) -> None:
        real_init(self, *args, **kwargs)
        try:
            if self.vad is not None:
                for _ in range(WARM_UP_CHUNKS):
                    self.vad.Process10ms(silence)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("No warm-up: %s", err)

    def process(self, chunk_seconds, speech_probability) -> bool:
        go_on = real_process(self, chunk_seconds, speech_probability)
        if self.in_command or not go_on:
            self._bob_waited = 0.0
            return go_on
        self._bob_waited = getattr(self, "_bob_waited", 0.0) + chunk_seconds
        if self._bob_waited < NO_SPEECH_SECONDS:
            return True
        self._bob_waited = 0.0
        self.timed_out = True
        self.reset()
        return False

    MicroVadSpeexEnhancer.__init__, VoiceCommandSegmenter.process, VoiceCommandSegmenter.bob_voice = init, process, True
    return True
