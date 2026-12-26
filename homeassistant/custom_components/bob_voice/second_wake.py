"""A second "Hey Bob" while Home Assistant is still busy with the first question (2026-12-25 21:10:02, PineVoice).

Home Assistant starts the new turn and cancels the old one. The old one's "run end" arrives after that and marks the satellite as idle, so everything the new turn's
microphone sends is thrown away: it "listens" until the next wake word, his request is lost, and the music around it stays down. Seen in Home Assistant 2026.12.3,
components/wyoming/assist_satellite.py. Here the start of a turn says once more that a turn is running.

Only for Wyoming satellites, and only while the class looks as expected.
"""

import functools
import logging

_LOGGER = logging.getLogger(__name__)


def install() -> bool:
    """Once per start. False = this Home Assistant looks different: nothing is changed."""
    try:
        from homeassistant.components.assist_pipeline import PipelineEventType
        from homeassistant.components.wyoming.assist_satellite import WyomingAssistSatellite as Satellite

        if getattr(Satellite, "bob_voice", False):
            return True
        real = Satellite.on_pipeline_event
        names = real.__code__.co_names
        if "_is_pipeline_running" not in names or "_pipeline_ended_event" not in names:
            raise AttributeError("on_pipeline_event")
    except Exception as err:  # noqa: BLE001 - never in the way of the voice agent
        _LOGGER.warning("A second wake word during an answer may be lost, as in Home Assistant itself: %s", err)
        return False

    @functools.wraps(real)
    def on_pipeline_event(self, event) -> None:
        if event.type == PipelineEventType.RUN_START:
            self._is_pipeline_running = True
            self._pipeline_ended_event.clear()
        real(self, event)

    Satellite.on_pipeline_event = on_pipeline_event
    Satellite.bob_voice = True
    return True
