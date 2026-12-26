"""Home Assistant's own satellite code with a fake speaker and a fake pipeline: "Hey Bob" again while the first question is still being answered."""

import asyncio
import importlib.util
import inspect
import pathlib
import types

import pytest

pytest.importorskip("wyoming")  # Home Assistant's requirement for Wyoming satellites

from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType as T
from homeassistant.components.assist_satellite import entity as sat_entity
from homeassistant.components.wyoming import assist_satellite as wy
from wyoming.audio import AudioChunk
from wyoming.pipeline import PipelineStage, RunPipeline
from wyoming.wake import Detection

spec = importlib.util.spec_from_file_location("second_wake", pathlib.Path(__file__).parents[1] / "custom_components/bob_voice/second_wake.py")
second_wake = importlib.util.module_from_spec(spec)
spec.loader.exec_module(second_wake)
Sat = wy.WyomingAssistSatellite


@pytest.fixture(autouse=True)
def as_shipped(monkeypatch):
    monkeypatch.setattr(Sat, "on_pipeline_event", inspect.unwrap(Sat.on_pipeline_event))
    monkeypatch.setattr(Sat, "bob_voice", False, raising=False)


class Speaker:
    """The PineVoice: what it sends and what it gets."""

    def __init__(self):
        self.out, self.got = asyncio.Queue(), []

    async def read_event(self):
        return await self.out.get()

    async def write_event(self, event):
        self.got.append(event.type)

    def wakes(self):
        self.out.put_nowait(Detection(name="hey_bob", timestamp=1).event())
        self.out.put_nowait(RunPipeline(start_stage=PipelineStage.ASR, end_stage=PipelineStage.TTS).event())

    def says(self, n):
        for _ in range(n):
            self.out.put_nowait(AudioChunk(rate=16000, width=2, channels=1, audio=b"\1\1" * 160).event())


async def scene(monkeypatch, second_after, chunks=30):
    heard, states = [], []

    async def pipeline(hass, *, event_callback, stt_stream, **kw):
        """Listens to `chunks` pieces, then the agent works until it is cancelled."""
        me = len(heard)
        heard.append(0)
        event_callback(PipelineEvent(T.RUN_START, {}))
        try:
            event_callback(PipelineEvent(T.STT_START, {"metadata": {"language": "en"}}))
            async for _ in stt_stream:
                heard[me] += 1
                if heard[me] == chunks:
                    break
            event_callback(PipelineEvent(T.STT_END, {"stt_output": {"text": "x"}}))
            event_callback(PipelineEvent(T.INTENT_START, {}))
            await asyncio.sleep(30)
        finally:
            event_callback(PipelineEvent(T.RUN_END))

    monkeypatch.setattr(sat_entity, "async_pipeline_from_audio_stream", pipeline)
    monkeypatch.setattr(sat_entity.chat_session, "async_get_chat_session", lambda *a, **k: __import__("contextlib").nullcontext(types.SimpleNamespace(conversation_id="c")))
    tasks = set()

    def background(hass, coro, name=None):
        t = asyncio.ensure_future(coro)
        tasks.add(t)
        return t

    entry = types.SimpleNamespace(async_create_background_task=background)
    s = Sat.__new__(Sat)
    s.hass, s.config_entry, s.platform, s.registry_entry = None, entry, types.SimpleNamespace(config_entry=entry), None
    s.device = types.SimpleNamespace(is_muted=False, set_is_active=lambda a: None, noise_suppression_level=0, auto_gain=0, volume_multiplier=1.0)
    s.entity_id, s._client, s.is_running = "assist_satellite.p", Speaker(), True
    s._is_pipeline_running, s._pipeline_error, s._wake_word_detected, s._pipeline_ended_event = False, False, False, asyncio.Event()
    s._chunk_converter = wy.AudioChunkConverter(rate=16000, width=2, channels=1)
    s._pipeline_task = s._extra_system_prompt = s._wake_word_intercept_future = s._ask_question_future = s._conversation_id = None
    s._tts_stream_token, s._is_tts_streaming, s._run_has_tts, s._played_event_received = None, False, False, None
    s.async_set_context = lambda c: None
    s._set_state = lambda st: states.append(str(st))
    s._resolve_pipeline, s._resolve_vad_sensitivity = lambda: None, lambda: 0.7
    monkeypatch.setattr(Sat, "tts_options", None, raising=False)
    monkeypatch.setattr(Sat, "state", property(lambda self: states[-1] if states else None), raising=False)
    loop = asyncio.ensure_future(s._run_pipeline_loop())
    speaker = s._client
    speaker.wakes()
    speaker.says(chunks)
    await asyncio.sleep(second_after)
    speaker.wakes()
    for _ in range(chunks + 10):
        speaker.says(1)
        await asyncio.sleep(0.002)
    await asyncio.sleep(0.05)
    for t in [loop, *tasks]:
        t.cancel()
    await asyncio.gather(loop, *tasks, return_exceptions=True)
    return heard, states


def test_home_assistant_alone_loses_the_second_request(monkeypatch):
    """21:10:02.84 idle, 21:10:02.84 listening, and then nothing for minutes."""
    heard, states = asyncio.run(scene(monkeypatch, 0.05))
    assert heard[0] == 30 and heard[1] < 5 and "listening" in states[3]


@pytest.mark.parametrize("after", [0.05, 0.2])
def test_the_second_request_is_heard(monkeypatch, after):
    assert second_wake.install()
    heard, states = asyncio.run(scene(monkeypatch, after))
    assert heard == [30, 30] and [x.rsplit(".")[-1].lower() for x in states][:5] == ["listening", "processing", "idle", "listening", "processing"]


def test_once_and_only_if_it_looks_as_expected(monkeypatch, caplog):
    assert second_wake.install()
    first = Sat.on_pipeline_event
    assert second_wake.install() and Sat.on_pipeline_event is first
    monkeypatch.setattr(Sat, "bob_voice", False)
    monkeypatch.setattr(Sat, "on_pipeline_event", lambda self, event: None)
    assert not second_wake.install() and "may be lost" in caplog.text
