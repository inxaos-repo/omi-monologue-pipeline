"""bob_voice on real Home Assistant code with a fake omi-ingest. See ../README.md for how to run."""
import time

import homeassistant  # noqa: F401
import pytest
from homeassistant.components import conversation, intent as intent_component
from homeassistant.core import Context
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from custom_components.bob_voice import hear_out


@pytest.fixture
async def agent(hass, omi):
    for c in ("homeassistant", "conversation", "intent"):
        assert await async_setup_component(hass, c, {})
    omi.status, omi.reply = 400, {"error": "empty text"}
    r = await flow(hass, omi)
    assert r["type"] == "create_entry", r
    await hass.async_block_till_done()
    assert hass.states.get("conversation.bob_voice")
    omi.status, omi.reply = 200, {"text": "", "continue": False}
    omi.calls.clear()
    return r["result"]


async def flow(hass, omi):
    return await hass.config_entries.flow.async_init(
        "bob_voice", context={"source": "user"}, data={"url": omi.url + "/", "token": "tok", "device": "voice-pe"})


async def say(hass, text, device_id=None, satellite_id=None):
    r = await conversation.async_converse(hass, text, None, Context(), language="en",
                                          agent_id="conversation.bob_voice", device_id=device_id, satellite_id=satellite_id)
    return r.response.speech.get("plain", {}).get("speech"), r


async def test_answer_and_follow_up(hass, agent, omi):
    omi.reply = {"text": "Rain. Want more?", "continue": True}
    text, r = await say(hass, "what's the weather")
    assert text == "Rain. Want more?" and r.continue_conversation
    body, authz = omi.calls[0]
    assert body["device"] == "voice-pe" and body["text"] == "what's the weather" and body["ha_conversation_id"]
    assert authz == "Bearer tok"


async def test_silent_answer(hass, agent, omi):
    """Never too fast (2026-12-26 11:31: the speaker hung after 17 ms); an answer with words isn't held up."""
    t = time.monotonic(); text, r = await say(hass, "hello")
    assert text == "" and not r.continue_conversation and 0.95 <= time.monotonic() - t < 2
    omi.reply = {"text": "Lima.", "continue": False}
    t = time.monotonic(); assert (await say(hass, "hello"))[0] == "Lima." and time.monotonic() - t < 0.9


async def test_never_mind_is_not_too_fast_either(hass, agent, omi):
    hear_out.gave_up.set(True)
    t = time.monotonic(); text, _ = await say(hass, "could you never mind")
    assert text == "" and not omi.calls and time.monotonic() - t >= 0.95


@pytest.mark.parametrize("status,raw", [(503, None), (401, None), (200, "nope")])
async def test_bob_unreachable(hass, agent, omi, status, raw):
    omi.status, omi.raw = status, raw
    assert (await say(hass, "hello"))[0] == "I can't reach Bob right now."


async def test_timer_stays_on_the_speaker(hass, agent, omi):
    dev = dr.async_get(hass).async_get_or_create(config_entry_id=agent.entry_id, identifiers={("t", "pe")})
    events = []
    intent_component.async_register_timer_handler(hass, dev.id, lambda kind, info: events.append((kind, info.seconds)))
    await say(hass, "set a timer for 5 minutes", dev.id)
    assert events == [(intent_component.TimerEventType.STARTED, 300)] and not omi.calls
    await say(hass, "cancel the timer", dev.id)
    assert events[-1][0] == intent_component.TimerEventType.CANCELLED


@pytest.mark.parametrize("text", ["open the garage door in 5 minutes", "set a timer for 5 minutes to open the garage door",
                                  "open the garage door", "turn on the light", "unlock the front door", "timer light on"])
async def test_nothing_else_runs_in_ha(hass, agent, omi, text):
    hass.states.async_set("cover.garage", "closed", {"device_class": "garage", "friendly_name": "Garage Door"})
    hass.states.async_set("light.light", "off", {"friendly_name": "Light"})
    calls = []
    hass.bus.async_listen("call_service", lambda e: calls.append(e.data))
    omi.reply = {"text": "That needs Damon's OK.", "continue": False}
    assert (await say(hass, text))[0] == "That needs Damon's OK." and calls == [] and len(omi.calls) == 1


@pytest.mark.parametrize("status,body,err", [(401, {"error": "x"}, "invalid_auth"),
                                             (400, {"error": "not a room device"}, "cannot_connect"),
                                             (200, {"text": ""}, "cannot_connect")])
async def test_config_flow_errors(hass, omi, status, body, err):
    for c in ("homeassistant", "conversation"):
        assert await async_setup_component(hass, c, {})
    omi.status, omi.reply = status, body
    assert (await flow(hass, omi))["errors"] == {"base": err}


async def test_names_the_satellite(hass, agent, omi):
    await say(hass, "hello", satellite_id="assist_satellite.pinevoice")
    await say(hass, "hello")
    assert [c[0]["satellite"] for c in omi.calls] == ["assist_satellite.pinevoice", None]


async def test_never_mind_after_half_a_sentence_is_silent(hass, agent, omi):
    from custom_components.bob_voice import hear_out
    assert "conversation.bob_voice" in hear_out.agents
    hear_out.gave_up.set(True)
    assert (await say(hass, "Could you pull up the... never mind."))[0] == "" and not omi.calls
    await say(hass, "hello")
    assert len(omi.calls) == 1  # only that one


async def test_the_hint_never_disturbs(hass, agent, omi):
    from custom_components.bob_voice.conversation import tell_hearing
    tell_hearing(hass, "assist_satellite.p", True)  # this omi-ingest answers 404
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not omi.calls
