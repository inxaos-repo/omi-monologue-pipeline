"""A short question right after the wake word must not cost 15 s of listening. On Home Assistant's own classes."""

import importlib.util
import inspect
import pathlib

from homeassistant.components.assist_pipeline.audio_enhancer import MicroVadSpeexEnhancer
from homeassistant.components.assist_pipeline.vad import VoiceCommandSegmenter

import pytest

spec = importlib.util.spec_from_file_location("listening", pathlib.Path(__file__).parents[1] / "custom_components/bob_voice/listening.py")
listening = importlib.util.module_from_spec(spec)
spec.loader.exec_module(listening)


@pytest.fixture(autouse=True)
def untouched(monkeypatch):
    """Every test starts with Home Assistant's own classes and leaves them so."""
    for cls, name in ((VoiceCommandSegmenter, "process"), (MicroVadSpeexEnhancer, "__init__")):
        monkeypatch.setattr(cls, name, inspect.unwrap(getattr(cls, name)))
    monkeypatch.setattr(VoiceCommandSegmenter, "bob_voice", False, raising=False)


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


def test_nothing_noticed_ends_after_eight_seconds():
    listening.install()
    end, timed_out = ends_after([(20, 0.0)])
    assert 7.95 < end < 8.05 and timed_out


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


@pytest.mark.parametrize("start", [5.5, 6.0, 6.5, 7.0, 7.75, 7.9])
def test_a_late_speaker_is_not_cut_off(start):
    listening.install()
    end, timed_out = ends_after([(start, 0.0), (2, 0.9), (5, 0.0)])
    assert end > start + 2 and not timed_out


def test_hesitant_speech_around_the_limit():
    listening.install()
    end, timed_out = ends_after([(7.8, 0.0), (0.1, 0.9), (0.2, 0.0), (0.1, 0.9), (0.2, 0.0), (1.5, 0.9), (5, 0.0)])
    assert end > 9.5 and not timed_out


def test_new_arguments_reach_home_assistant_unchanged(monkeypatch, caplog):
    seen = []
    monkeypatch.setattr(VoiceCommandSegmenter, "process", lambda self, *a, **k: seen.append((a, k)) or True)
    listening.install()
    seg = VoiceCommandSegmenter()
    assert seg.process(0.01, 0.0, "new", other=1) is True
    assert seg.process(probability=0.0, seconds=0.01) is True  # ours can't count this: Home Assistant's answer counts
    assert seg.process(seconds=0.01) is True
    assert seen == [((0.01, 0.0, "new"), {"other": 1}), ((), {"probability": 0.0, "seconds": 0.01}), ((), {"seconds": 0.01})]
    assert caplog.text.count("can't be measured") == 1


def test_a_class_that_takes_no_extra_fields(monkeypatch, caplog):
    class Slots(VoiceCommandSegmenter):
        def __setattr__(self, name, value):
            if name.startswith("_bob"):
                raise AttributeError(name)
            super().__setattr__(name, value)

    listening.install()
    seg, n = Slots(), 0
    while seg.process(0.01, 0.0):
        n += 1
    assert 14.9 < n / 100 < 15.1 and caplog.text.count("can't be measured") == 1  # Home Assistant's own limit


def test_its_own_error_stays_its_own(monkeypatch):
    def broken(self, *args, **kwargs):
        raise ValueError("theirs")

    monkeypatch.setattr(VoiceCommandSegmenter, "process", broken)
    listening.install()
    with pytest.raises(ValueError, match="theirs"):
        VoiceCommandSegmenter().process(0.01, 0.0)


def test_a_detector_that_changed(monkeypatch, caplog):
    def init(self, *args, **kwargs):
        self.vad = object()

    monkeypatch.setattr(MicroVadSpeexEnhancer, "__init__", init)
    listening.install()
    MicroVadSpeexEnhancer(0, 0, True)
    MicroVadSpeexEnhancer(0, 0, True)
    assert caplog.text.count("can't be warmed up") == 1


def test_a_segmenter_that_looks_different_is_left_alone(monkeypatch, caplog):
    monkeypatch.setattr(VoiceCommandSegmenter, "timeout_seconds", 5.0)
    monkeypatch.setattr(VoiceCommandSegmenter, "__init__", lambda self: self.reset())
    before = VoiceCommandSegmenter.process
    assert not listening.install() and VoiceCommandSegmenter.process is before
    assert "left as it is" in caplog.text
