"""A pause to think must not end the listening: "Could you pull up the ... Bob Voice Research Plan" (2026-12-25 17:22, a pause of 1.7 s).

At every pause Home Assistant would end the listening, the sound so far is transcribed as always, but the microphone stays open meanwhile. A whole
sentence ends it there: same words, same moment. Half a sentence ("pull up the...") is listened to further, silently, and at the next pause everything is
transcribed again as one piece. It ends when nothing is said for QUIET_S, at "never mind" or "stop", or after MOST_S whatever is heard, so music, a TV
or Bob's own voice can't keep it open.

Only for speakers whose conversation agent is Bob, and only while Home Assistant's own classes look as expected. The sound is kept in memory for this
one turn and goes to the same speech-to-text as always.
"""

import asyncio
import contextvars
import functools
import inspect
import logging
import re

_LOGGER = logging.getLogger(__name__)
QUIET_S = 3.0
MOST_S = 30.0

# the same list as omi-ingest's recent.cut_off(); tests/test_hear_out.py compares the two
_NEVER_LAST = {"the", "a", "an", "to", "of", "for", "by", "with", "into", "from", "my", "and", "or", "but", "at"}
# "What is it for." is finished: after a question word these may be last
_ASKS, _MAY_BE_LAST = re.compile(r"^\W*(?:hey bob\W+)?(?:what|who|where|which|how|when|why)\b", re.I), {"for", "to", "of", "at"}
_GAVE_UP = re.compile(r"(?:\.\.\.|\u2026|[.,!?-])\s*(?:(?:oh|no|ah|uh|um|bob|actually)[\s,.]+)*(?:never\s?mind|forget (?:it|about it|that)|stop|cancel(?: that)?)\W*$", re.I)

agents: set[str] = set()  # Bob's conversation entities
gave_up: contextvars.ContextVar[bool] = contextvars.ContextVar("bob_gave_up", default=False)
_turn: contextvars.ContextVar["_Turn | None"] = contextvars.ContextVar("bob_turn", default=None)


def cut_off(text: str) -> bool:
    """He stopped in the middle of a sentence. A missing full stop alone isn't enough, so a finished command never waits because of it."""
    t = (text or "").strip().rstrip("\"')\u201d\u2019 ")
    if t.endswith(("...", "\u2026")):
        return True
    words = re.findall(r"[\w']+", t.lower())
    return bool(words) and words[-1] in _NEVER_LAST and not t.endswith(("?", "!")) and not (words[-1] in _MAY_BE_LAST and _ASKS.match(t))


def is_given_up(text: str) -> bool:
    """"Could you pull up the... never mind." """
    m = _GAVE_UP.search(text or "")
    return bool(m and m.start() and (m[0].startswith(("...", "\u2026")) or cut_off(text[: m.start()])))


class _Turn:
    """What the detector (it counts the sound) and the transcriber tell each other about one question."""

    def __init__(self, tell) -> None:
        self.tell = tell  # tell(True) = he goes on after a pause
        self.on = False  # the transcriber takes part; without it Home Assistant decides alone
        self.over = False
        self.waiting = False  # half a sentence so far
        self.resumed = False  # and he said something since
        self.quiet = self.total = 0.0
        self.pauses: asyncio.Queue[None] = asyncio.Queue()

    def heard(self, seg, go_on: bool, seconds: float, was_speaking: bool) -> bool:
        """After every 10 ms. False = the listening ends."""
        self.total += seconds
        if self.over or self.total >= MOST_S:
            self.over = True
            return False
        if not go_on:
            if seg.timed_out and not was_speaking and not self.waiting:
                self.over = True  # nothing was ever said
                return False
            self.quiet = 0.0
            self.pauses.put_nowait(None)
            return True
        if seg.in_command:
            self.quiet = 0.0
            if self.waiting and not self.resumed:
                self.resumed = True
                self.tell(True)
        elif self.waiting and seg._speech_seconds_left >= seg.speech_seconds:  # speech that is just starting is never cut off
            self.quiet += seconds
            if self.quiet >= QUIET_S:
                self.over = True
                return False
        return True


async def _one(audio: bytes):
    for i in range(0, len(audio), 32000):
        yield audio[i : i + 32000]


async def _hear_out(turn: _Turn, ask, stream, ok, result_type):
    """ask(stream) -> SpeechResult of Home Assistant's own speech-to-text."""
    buf, live, ended = bytearray(), asyncio.Queue(), asyncio.Event()

    async def read():
        try:
            async for chunk in stream:
                buf.extend(chunk)
                live.put_nowait(chunk)
        finally:
            live.put_nowait(None)
            ended.set()

    async def feed():
        while (chunk := await live.get()) is not None:
            yield chunk

    async def pause() -> bool:
        """True = he paused, False = the listening is over."""
        waits = {asyncio.ensure_future(turn.pauses.get()), asyncio.ensure_future(ended.wait())}
        try:
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for w in waits:
                w.cancel()
        return not ended.is_set()

    async def close():
        """The detector says it at the next chunk; Home Assistant then tells the speaker to stop, before it gets the text."""
        turn.over = True
        try:
            await asyncio.wait_for(ended.wait(), 1)
        except TimeoutError:
            pass

    def good(r) -> bool:
        return r.result == ok and bool((r.text or "").strip())

    turn.on = True
    reader = asyncio.create_task(read())
    first = asyncio.create_task(ask(feed()))
    try:
        wait = asyncio.create_task(pause())
        await asyncio.wait({wait, first}, return_when=asyncio.FIRST_COMPLETED)
        if wait.done() and await wait:
            live.put_nowait(None)  # as if the listening ended here
        wait.cancel()
        mark = len(buf)
        result = await first
        while good(result) and cut_off(result.text) and not is_given_up(result.text) and not ended.is_set():
            turn.waiting = True
            _LOGGER.debug("Half a sentence, listening on")
            paused = await pause()
            if not paused and not turn.resumed:  # paused but not "resumed": he went on and finished while the first half was still being transcribed
                break
            turn.waiting = turn.resumed = False
            turn.quiet = 0.0
            sound, since = bytes(buf), bytes(buf[mark:])
            mark = len(sound)
            try:
                whole = await ask(_one(sound))
                if not good(whole) or len(whole.text.split()) <= len(result.text.split()):  # the new part got lost: on its own then
                    part = await ask(_one(since))
                    if good(part):
                        whole = result_type(f"{result.text.rstrip(' .\u2026')} {part.text.strip()}", ok)
            except Exception as err:  # noqa: BLE001 - the first half is better than no question at all
                _LOGGER.warning("The rest of the sentence can't be transcribed: %r", err)
                break
            result = whole if good(whole) else result
            if not paused:
                break
        if good(result) and is_given_up(result.text):
            gave_up.set(True)
        await close()
        return result
    finally:
        turn.over, turn.on = True, False
        for t in (reader, first):
            t.cancel()
        await asyncio.gather(reader, first, return_exceptions=True)


def install(tell=None) -> bool:
    """Once per start, after listening.install(). False = this Home Assistant looks different: nothing is changed.
    tell(hass, satellite, speaking) lets omi-ingest know that he goes on after a pause."""
    try:
        from homeassistant.components import stt
        from homeassistant.components.assist_pipeline.default_pipeline import _DefaultPipelineProcessor as Processor
        from homeassistant.components.assist_pipeline.vad import VoiceCommandSegmenter as Segmenter

        if getattr(Processor, "bob_voice", False):
            return True
        real_run, real_ask, real_process = Processor.speech_to_text, stt.SpeechToTextEntity.internal_async_process_audio_stream, Segmenter.process
        probe = Segmenter()
        ok, result_type = stt.SpeechResultState.SUCCESS, stt.SpeechResult
        if not (
            inspect.iscoroutinefunction(real_run)
            and inspect.iscoroutinefunction(real_ask)
            and probe._speech_seconds_left <= probe.speech_seconds
            and isinstance(probe.in_command, bool)
            and isinstance(probe.timed_out, bool)
            and result_type("x", ok).text == "x"
        ):
            raise AttributeError("pipeline")
    except Exception as err:  # noqa: BLE001 - never in the way of the voice agent
        _LOGGER.warning("A pause ends the listening, as Home Assistant does it: %s", err)
        return False

    @functools.wraps(real_run)
    async def run(self, *args, **kwargs):
        turn = None
        try:
            gave_up.set(False)
            if self.intent_agent and self.intent_agent.id in agents:
                hass, satellite = self.host.hass, self.host.satellite_id
                turn = _Turn(lambda speaking: tell(hass, satellite, speaking) if tell and satellite else None)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("A pause ends the listening this time: %r", err)
        token = _turn.set(turn)
        try:
            return await real_run(self, *args, **kwargs)
        finally:
            _turn.reset(token)

    @functools.wraps(real_ask)
    async def ask(self, metadata, stream):
        turn = _turn.get()
        if turn is None or turn.on or turn.over:
            return await real_ask(self, metadata, stream)
        return await _hear_out(turn, lambda s: real_ask(self, metadata, s), stream, ok, result_type)

    @functools.wraps(real_process)
    def process(self, *args, **kwargs):
        turn = _turn.get()
        was_speaking = self.in_command
        go_on = real_process(self, *args, **kwargs)
        if turn is None or not turn.on:
            return go_on
        try:
            return turn.heard(self, go_on, float(args[0] if args else kwargs["chunk_seconds"]), was_speaking)
        except Exception as err:  # noqa: BLE001 - its own answer always counts
            _LOGGER.warning("The pause can't be measured: %r", err)
            return go_on

    Processor.speech_to_text, stt.SpeechToTextEntity.internal_async_process_audio_stream, Segmenter.process = run, ask, process
    Processor.bob_voice = True
    return True
