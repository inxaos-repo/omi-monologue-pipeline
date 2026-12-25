"""A short question right after the wake word must not cost 15 s of listening. On Home Assistant's own classes."""

from homeassistant.components.assist_pipeline.audio_enhancer import MicroVadSpeexEnhancer
from homeassistant.components.assist_pipeline.vad import VoiceCommandSegmenter

from custom_components.bob_voice import listening


def ends_after(parts):
    seg, n = VoiceCommandSegmenter(), 0
    for seconds, probability in parts:
        for _ in range(int(seconds * 100)):
            n += 1
            if not seg.process(0.01, probability):
                return n / 100, seg.timed_out
    return None, None


def test_install_twice_is_once():
    assert listening.install()
    first = VoiceCommandSegmenter.process
    assert listening.install() and VoiceCommandSegmenter.process is first


def test_nothing_noticed_ends_after_six_seconds():
    listening.install()
    assert ends_after([(20, 0.0)]) == (6.0, True)


def test_a_pause_before_speaking_is_fine():
    listening.install()
    end, timed_out = ends_after([(5, 0.0), (2, 0.9), (5, 0.0)])
    assert 7.5 < end < 8 and not timed_out


def test_a_long_request_is_not_cut():
    listening.install()
    assert ends_after([(12, 0.9), (3, 0.0)])[0] > 12


def test_the_detector_answers_from_the_first_sound():
    listening.install()
    assert MicroVadSpeexEnhancer(0, 0, True).enhance_chunk(bytes(320), 0).speech_probability is not None
    assert MicroVadSpeexEnhancer(0, 0, True).vad.Process10ms(bytes(320)) >= 0


def test_without_a_detector_nothing_breaks():
    listening.install()
    assert MicroVadSpeexEnhancer(0, 0, False).vad is None
