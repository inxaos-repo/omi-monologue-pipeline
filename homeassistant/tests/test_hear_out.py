"""He may pause in the middle of a sentence. On Home Assistant's own pipeline code, with a fake speech-to-text that knows what was said when.
Sound: every 10 ms chunk holds one number, the piece of speech it belongs to (0 = silence)."""

import asyncio
import importlib.util
import inspect
import pathlib
import re
import types

from homeassistant.components import stt
from homeassistant.components.assist_pipeline import default_pipeline as dp
from homeassistant.components.assist_pipeline.audio_enhancer import EnhancedAudioChunk
from homeassistant.components.assist_pipeline.models import AudioSettings
from homeassistant.components.assist_pipeline.vad import VoiceCommandSegmenter

import pytest

ROOT = pathlib.Path(__file__).parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"custom_components/bob_voice/{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


hear_out, listening = load("hear_out"), load("listening")
BOB = "conversation.bob_voice"
P = dp._DefaultPipelineProcessor


@pytest.fixture(autouse=True)
def installed(monkeypatch):
    for cls, name in ((VoiceCommandSegmenter, "process"), (P, "speech_to_text"), (stt.SpeechToTextEntity, "internal_async_process_audio_stream")):
        monkeypatch.setattr(cls, name, inspect.unwrap(getattr(cls, name)))
    monkeypatch.setattr(VoiceCommandSegmenter, "bob_voice", False, raising=False)
    monkeypatch.setattr(P, "bob_voice", False, raising=False)
    hear_out.agents.clear()
    hear_out.agents.add(BOB)


class Stt(stt.SpeechToTextEntity):
    """Joins the words whose sound it got. `slow` = seconds of sound that go by while it works."""

    entity_id = "stt.fake"
    supported_languages = supported_formats = supported_codecs = supported_bit_rates = supported_sample_rates = supported_channels = []

    def __init__(self, room):
        self.room, self.asked = room, []

    def async_write_ha_state(self):
        pass

    async def async_process_audio_stream(self, metadata, stream):
        got = b""
        async for c in stream:
            got += c
        until = self.room.at + self.room.slow
        while self.room.at < until and not self.room.done:
            await asyncio.sleep(0)
        ids = [i for i in dict.fromkeys(got[::320]) if i]
        text = self.room.transcribe(ids)
        self.asked.append((round(len(got) / 32000, 2), text))
        return stt.SpeechResult(text, stt.SpeechResultState.SUCCESS)


class Room:
    def __init__(self, parts, words, slow=0.4, agent=BOB, whole=None):
        self.parts, self.words, self.slow, self.whole = parts, words, slow, whole
        self.at, self.done, self.events, self.told = 0.0, False, [], []
        self.stt = Stt(self)
        host = types.SimpleNamespace(
            hass=types.SimpleNamespace(async_create_background_task=lambda c, n: c.close()), audio_settings=AudioSettings(is_vad_enabled=True), satellite_id="assist_satellite.p",
            process_event=lambda e: self.events.append((str(e.type), round(self.at, 2))), capture_audio=lambda a: None, start_debug_recording=lambda n: None)
        self.p = P(host)
        self.p.stt_provider, self.p.intent_agent = self.stt, types.SimpleNamespace(id=agent)

    def transcribe(self, ids):
        if self.whole and tuple(ids) in self.whole:
            return self.whole[tuple(ids)]
        return " ".join(self.words[i] for i in ids)

    async def clock(self):
        """The microphone: 10 ms of sound at a time, whatever the others do. 15 rounds of the event loop are far less than 10 ms in real life."""
        n = 0
        for seconds, piece in self.parts:
            for _ in range(round(seconds * 100)):
                for _ in range(15):
                    await asyncio.sleep(0)
                n += 1
                self.at = n / 100
                self.mic.put_nowait(EnhancedAudioChunk(bytes([piece]) * 320, n * 10, 0.95 if piece else 0.0))
        self.done = True
        self.mic.put_nowait(None)

    async def sound(self):
        while (c := await self.mic.get()) is not None:
            yield c

    async def hear(self):
        self.mic = asyncio.Queue()
        clock = asyncio.create_task(self.clock())
        try:
            return await asyncio.wait_for(self.p.speech_to_text(stt.SpeechMetadata("en", "wav", "pcm", 16, 16000, 1), self.sound()), 60)
        finally:
            self.ended = self.at
            clock.cancel()
            await asyncio.gather(clock, return_exceptions=True)


def go(parts, words, install=True, **kw):
    r = Room(parts, words, **kw)
    if install:
        assert listening.install() and hear_out.install(lambda hass, sat, speaking: r.told.append((sat, speaking, round(r.at, 2))))
    try:
        r.text = asyncio.run(r.hear())
    except dp.SpeechToTextError as err:
        r.text = err.code
    return r


PLAN = {1: "Could you pull up the...", 2: "Bob Voice Research Plan."}


def test_the_real_case():
    """2026-12-25 17:22: 2 s of speech, a pause of 1.7 s, and the rest."""
    r = go([(0.3, 0), (2.0, 1), (1.7, 0), (1.6, 2), (20, 0)], PLAN, whole={(1, 2): "Could you pull up the Bob Voice Research Plan?"})
    assert r.text == "Could you pull up the Bob Voice Research Plan?"
    assert r.ended < 5.6 + 0.7 + 0.4 + 0.1
    assert r.told == [("assist_satellite.p", True, pytest.approx(4.3, abs=0.05))]


def test_home_assistant_alone_cuts_it_off():
    r = go([(0.3, 0), (2.0, 1), (1.7, 0), (1.6, 2), (20, 0)], PLAN, install=False)
    assert r.text == "Could you pull up the..."


def test_the_speaker_is_told_to_stop_once_and_before_the_text():
    r = go([(0.3, 0), (2.0, 1), (1.7, 0), (1.6, 2), (20, 0)], PLAN)
    assert [e for e, _ in r.events] == ["stt-start", "stt-vad-start", "stt-vad-end", "stt-end"]


@pytest.mark.parametrize("text", ["Turn on the light.", "What time is it?", "turn on the light", "Turn it on.", "Lower the volume.", "Skip.", "What are you up to?", "Set it to 60"])
@pytest.mark.parametrize("slow", [0.0, 0.4, 1.5])
def test_a_whole_sentence_waits_for_nothing(text, slow):
    parts = [(0.3, 0), (1.5, 1), (20, 0)]
    before = go(parts, {1: text}, install=False, slow=slow)
    after = go(parts, {1: text}, slow=slow)
    assert after.text == text and len(after.stt.asked) == 1
    assert after.ended - before.ended <= 0.03
    assert after.stt.asked[0][0] - before.stt.asked[0][0] <= 0.02


def test_after_three_seconds_of_silence_it_is_over():
    r = go([(0.3, 0), (2.0, 1), (20, 0)], PLAN)
    assert r.text == "Could you pull up the..." and len(r.stt.asked) == 1 and not r.told
    assert 5.6 < r.ended < 6.6


def test_two_pauses():
    r = go([(0.3, 0), (1.5, 1), (2, 0), (1.5, 2), (2, 0), (1.5, 3), (20, 0)], {1: "I want to talk about the...", 2: "plan for my...", 3: "workshop."})
    assert r.text == "I want to talk about the... plan for my... workshop."


@pytest.mark.parametrize("end", ["Never mind.", "never mind", "Stop.", "No, forget it.", "Cancel that."])
def test_never_mind_ends_it_at_once(end):
    parts = [(0.3, 0), (2.0, 1), (1.5, 0), (0.8, 2), (20, 0)]

    async def both():
        r = Room(parts, {1: PLAN[1], 2: end})
        assert listening.install() and hear_out.install()
        r.text = await r.hear()
        return r, hear_out.gave_up.get()
    r, given_up = asyncio.run(both())
    assert given_up and r.ended < 4.6 + 0.7 + 0.4 + 0.3


def test_a_television_cant_keep_it_open():
    r = go([(0.3, 0), (2.0, 1), (1.0, 0), (90, 2)], {1: PLAN[1], 2: "and now the..."})
    assert max(s for s, _ in r.stt.asked) <= hear_out.MOST_S + 0.02 and r.ended <= hear_out.MOST_S + 1  # the last transcription


def test_noise_that_never_makes_a_sentence():
    r = go([(0.3, 0), (2.0, 1)] + [(1.0, 0), (1.0, 2)] * 60, {1: PLAN[1], 2: "the..."})
    assert max(s for s, _ in r.stt.asked) <= hear_out.MOST_S + 0.02 and r.ended <= hear_out.MOST_S + 1  # the last transcription


def test_he_goes_on_while_it_is_still_being_transcribed():
    r = go([(0.3, 0), (2.0, 1), (0.9, 0), (1.6, 2), (20, 0)], PLAN, slow=1.5)
    assert r.text == "Could you pull up the... Bob Voice Research Plan."


@pytest.mark.parametrize("slow", [1.6, 2.5, 4.0])
def test_he_goes_on_and_finishes_while_the_first_half_is_transcribed(slow):
    """Was: only the half went to Bob, from about 1.6 s of transcription time."""
    r = go([(0.3, 0), (2.0, 1), (0.8, 0), (0.7, 2), (30, 0)], PLAN, slow=slow)
    assert r.text == "Could you pull up the... Bob Voice Research Plan."


@pytest.mark.parametrize("fails", [2, 3])
def test_the_second_transcription_fails(fails):
    """Was: the whole question ended in an error. Now the first half is kept."""
    r, n = Room([(0.3, 0), (2.0, 1), (1.7, 0), (1.6, 2), (20, 0)], PLAN, whole={(1, 2): "Could you"}), [0]
    real = r.stt.async_process_audio_stream

    async def flaky(metadata, stream):
        n[0] += 1
        if n[0] == fails:
            raise OSError("gone")
        return await real(metadata, stream)
    r.stt.async_process_audio_stream = flaky
    assert listening.install() and hear_out.install()
    assert asyncio.run(r.hear()) == PLAN[1] and n[0] == fails


def test_the_whole_piece_lost_the_new_part():
    r = go([(0.3, 0), (2.0, 1), (1.7, 0), (1.6, 2), (20, 0)], PLAN, whole={(1, 2): "Could you pull up"})
    assert r.text == "Could you pull up the Bob Voice Research Plan."


def test_a_long_story_without_a_pause():
    """Home Assistant stops after 15 s; in the middle of a sentence it goes on."""
    r = go([(0.3, 0), (14.9, 1), (3.0, 2), (20, 0)], {1: "and then I thought about the...", 2: "garden."})
    assert r.text.endswith("garden.")


def test_nothing_said_is_as_before():
    r = go([(40, 0)], {})
    assert r.text == "stt-no-text-recognized" and 7.9 < r.ended < 8.6


def test_another_agent_is_left_alone():
    r = go([(0.3, 0), (2.0, 1), (1.7, 0), (1.6, 2), (20, 0)], PLAN, agent="conversation.home_assistant")
    assert r.text == PLAN[1] and not r.told


def test_the_speaker_goes_away():
    r = go([(0.3, 0), (2.0, 1), (1.2, 0)], PLAN)
    assert r.text == PLAN[1]


def test_a_failing_transcriber_fails_as_before():
    r = Room([(0.3, 0), (2.0, 1), (20, 0)], PLAN)

    async def broken(metadata, stream):
        raise OSError("gone")
    r.stt.async_process_audio_stream = broken
    assert listening.install() and hear_out.install()
    with pytest.raises(dp.SpeechToTextError, match="Unexpected"):
        asyncio.run(r.hear())


def test_nothing_is_left_running():
    async def main():
        r = Room([(0.3, 0), (2.0, 1), (1.7, 0), (1.6, 2), (20, 0)], PLAN)
        assert listening.install() and hear_out.install()
        await r.hear()
        await asyncio.sleep(0)
        return [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    assert asyncio.run(main()) == []


def test_a_cancelled_turn_leaves_nothing():
    async def main():
        r = Room([(0.3, 0), (2.0, 1), (500, 0)], PLAN, slow=400)
        assert listening.install() and hear_out.install()
        t = asyncio.create_task(r.hear())
        await asyncio.sleep(0.02)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        return [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    assert asyncio.run(main()) == []


def test_a_different_home_assistant_changes_nothing(monkeypatch, caplog):
    monkeypatch.setattr(P, "speech_to_text", lambda self: None)
    before = VoiceCommandSegmenter.process
    assert not hear_out.install() and VoiceCommandSegmenter.process is before and "as Home Assistant does it" in caplog.text


@pytest.mark.parametrize("text,half", [
    ("skip to the...", True), ("Resume my music on the...", True), ("Show me the K2 on...", True), ("you should have a...", True), ("could you pull up the...", True), ("Did you pull up the...", True),
    ("Turn off the", True), ("Tell me about my", True), ("Turn it on.", False), ("Turn on the light", False), ("What's the volume?", False), ("Who is it by?", False), ("Play jazz.", False), ("", False),
    ("What are you waiting for", False), ("What is it for.", False), ("Hey Bob, where is this going to", False), ("What is in the", True), ("What is it for...", True), ("Set a timer for", True), ("Tell me what it is for", True)])
def test_half_a_sentence(text, half):
    assert hear_out.cut_off(text) == half


def test_the_server_uses_the_same_words():
    src = (ROOT.parent / "src/omi_pipeline/recent.py").read_text()
    m = re.search(r"^_NEVER_LAST = (\{.*?\})", src, re.M)
    if not m:
        pytest.skip("this omi-ingest doesn't join pieces yet")
    assert eval(m[1]) == hear_out._NEVER_LAST  # noqa: S307
    m = re.search(r'^_ASKS, _MAY_BE_LAST = re.compile\(r"(.*?)", re.I\), (\{.*?\})$', src, re.M)
    assert m and m[1] == hear_out._ASKS.pattern and eval(m[2]) == hear_out._MAY_BE_LAST  # noqa: S307
