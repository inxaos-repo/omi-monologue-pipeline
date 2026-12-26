"""The conversation agent."""

import asyncio
import logging
import re
import time
from typing import Literal, override

import aiohttp

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_TOKEN, CONF_URL, MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import intent
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import hear_out
from .const import CONF_DEVICE, DOMAIN, HEARING_PATH, PATH, QUIET_END_S, TIMEOUT_S

_LOGGER = logging.getLogger(__name__)
_TIMER_WORD = re.compile(r"\btimers?\b", re.IGNORECASE)
_TIMER_INTENTS = {
    intent.INTENT_START_TIMER,
    intent.INTENT_CANCEL_TIMER,
    intent.INTENT_CANCEL_ALL_TIMERS,
    intent.INTENT_INCREASE_TIMER,
    intent.INTENT_DECREASE_TIMER,
    intent.INTENT_PAUSE_TIMER,
    intent.INTENT_UNPAUSE_TIMER,
    intent.INTENT_TIMER_STATUS,
}


def _not_a_plain_timer(result) -> bool:
    """Filter for HA's own intents: keep timers only, and never a timer that runs a command.

    "Open the garage in five minutes" is a timer intent with a command that HA would run by itself,
    past Bob's approval gate.
    """
    return (
        result.intent.name not in _TIMER_INTENTS
        or "conversation_command" in result.entities
    )


def tell_hearing(hass: HomeAssistant, satellite: str, speaking: bool) -> None:
    """He goes on after a pause: another device that thinks he has finished doesn't talk over him. Never waited for; an older omi-ingest says 404."""
    entry = next(iter(hass.config_entries.async_loaded_entries(DOMAIN)), None)
    if entry is None:
        return

    async def post() -> None:
        try:
            async with async_get_clientsession(hass).post(
                entry.data[CONF_URL].rstrip("/") + HEARING_PATH,
                json={"satellite": satellite, "speaking": speaking},
                headers={"Authorization": f"Bearer {entry.data[CONF_TOKEN]}"},
                timeout=aiohttp.ClientTimeout(total=2),
            ):
                pass
        except (aiohttp.ClientError, TimeoutError):
            _LOGGER.debug("omi-ingest didn't take the hint")

    hass.async_create_background_task(post(), "bob_voice hearing")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the agent entity."""
    async_add_entities([BobConversationEntity(entry)])


class BobConversationEntity(
    conversation.ConversationEntity, conversation.AbstractConversationAgent
):
    """Sends what was said to omi-ingest and returns Bob's answer."""

    _attr_has_entity_name = False
    _attr_name = "Bob voice"

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the agent."""
        self.entry = entry
        self._attr_unique_id = entry.entry_id

    @override
    async def async_added_to_hass(self) -> None:
        """Questions for this agent are heard out."""
        await super().async_added_to_hass()
        hear_out.agents.add(self.entity_id)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Home Assistant decides alone again."""
        hear_out.agents.discard(self.entity_id)
        await super().async_will_remove_from_hass()

    @property
    @override
    def supported_languages(self) -> list[str] | Literal["*"]:
        """Return a list of supported languages."""
        return MATCH_ALL

    @override
    async def async_prepare(self, language: str | None = None) -> None:
        """Load HA's timer sentences ahead of time."""
        await conversation.async_prepare_intents(self.hass, language or "en")

    @override
    async def _async_handle_message(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> conversation.ConversationResult:
        """Answer one sentence. An end without words never comes too fast.

        ESPHome speakers ignore the end of a run while their microphone is still stopping, and then wait for an answer until they are restarted.
        """
        came = time.monotonic()
        result = await self._answer(user_input, chat_log)
        if not result.response.speech.get("plain", {}).get("speech"):
            await asyncio.sleep(max(0.0, QUIET_END_S - (time.monotonic() - came)))
        return result

    async def _answer(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> conversation.ConversationResult:
        """Bob's answer, or Home Assistant's for a timer."""
        if hear_out.gave_up.get():  # "Could you pull up the... never mind."
            hear_out.gave_up.set(False)
            return self._result(user_input, chat_log, "", False)
        # The timers live on the speaker itself, so HA handles those; everything else is Bob's.
        if _TIMER_WORD.search(user_input.text):
            response = await conversation.async_handle_intents(
                self.hass, user_input, chat_log, intent_filter=_not_a_plain_timer
            )
            if response is not None:
                text = response.speech.get("plain", {}).get("speech", "")
                return self._result(user_input, chat_log, text, False, response)
        text, more = await self._ask_bob(
            user_input.text, chat_log.conversation_id, user_input.satellite_id
        )
        return self._result(user_input, chat_log, text, more)

    async def _ask_bob(
        self, text: str, conversation_id: str, satellite_id: str | None
    ) -> tuple[str, bool]:
        """Return (what to say, whether Bob asked something)."""
        data = self.entry.data
        try:
            async with async_get_clientsession(self.hass).post(
                data[CONF_URL].rstrip("/") + PATH,
                json={
                    "device": data[CONF_DEVICE],
                    "text": text[:500],
                    "ha_conversation_id": conversation_id,
                    # omi-ingest turns this into the speaker's own device name
                    "satellite": satellite_id,
                },
                headers={"Authorization": f"Bearer {data[CONF_TOKEN]}"},
                timeout=aiohttp.ClientTimeout(total=TIMEOUT_S),
            ) as resp:
                if resp.status != 200:
                    _LOGGER.error("omi-ingest answered HTTP %s", resp.status)
                    return "I can't reach Bob right now.", False
                reply = await resp.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            _LOGGER.error("omi-ingest unreachable: %s", type(err).__name__)
            return "I can't reach Bob right now.", False
        return str(reply.get("text") or ""), bool(reply.get("continue"))

    def _result(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
        text: str,
        more: bool,
        response: intent.IntentResponse | None = None,
    ) -> conversation.ConversationResult:
        """Build the result; empty text makes HA stay quiet."""
        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(agent_id=user_input.agent_id, content=text)
        )
        if response is None:
            response = intent.IntentResponse(language=user_input.language)
            response.async_set_speech(text)
        return conversation.ConversationResult(
            response=response,
            conversation_id=chat_log.conversation_id,
            continue_conversation=more,
        )
