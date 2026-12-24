"""Calendar on the room speaker. Made-up events, no network."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from omi_pipeline import responder, roomcal, voiceguard

NOW = datetime(2026, 12, 23, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
ICS = """BEGIN:VCALENDAR\r
BEGIN:VEVENT\r
DTSTART:20261225T010000Z\r
DTEND:20261225T050000Z\r
SUMMARY:Dragon night\\, part 2\r
LOCATION:Table 4 https://x.test/j/99?pwd=abc #kitchen\r
DESCRIPTION:door code 4471 biopsy result\r
ORGANIZER;CN=Some One:mailto:a@b.c\r
END:VEVENT\r
BEGIN:VEVENT\r
DTSTART;TZID=America/New_York:20261224T120000\r
DTEND;TZID=America/New_York:20261224T123000\r
SUMMARY:Sync Meeting ID: 812 3456 7890 Passcode: 9xY\r
 z\r
END:VEVENT\r
BEGIN:VEVENT\r
DTSTART:20261226T080000Z\r
DTEND:20261228T080000Z\r
SUMMARY:Grandparents\r
END:VEVENT\r
BEGIN:VEVENT\r
DTSTART:20261222T010000Z\r
DTEND:20261222T020000Z\r
SUMMARY:Over already\r
END:VEVENT\r
BEGIN:VEVENT\r
DTSTART:20261230T200000Z\r
DTEND:20261230T210000Z\r
CLASS:PRIVATE\r
SUMMARY:Secret thing\r
LOCATION:Secret place\r
END:VEVENT\r
BEGIN:VEVENT\r
DTSTART:20261230T200000Z\r
STATUS:CANCELLED\r
SUMMARY:Called off\r
END:VEVENT\r
END:VCALENDAR\r
"""


def test_listing_name_time_place_only():
    n = roomcal.note("What's on my calendar tomorrow?", NOW, lambda: ICS)
    assert "Now: Wednesday, December 23, 10:00 PM" in n
    assert "- Thursday, December 24, 5:00 PM to 9:00 PM: Dragon night, part 2 (place: Table 4)" in n
    assert "- Thursday, December 24, 9:00 AM to 9:30 AM: Sync\n" in n
    assert "- Saturday, December 26, all day until Sunday, December 27: Grandparents" in n
    assert "Wednesday, December 30, 12:00 PM to 1:00 PM: a private event" in n
    for x in ("4471", "biopsy", "http", "pwd", "7890", "9xY", "Some One", "Secret", "Over already", "Called off", "#kitchen"):
        assert x not in n


@pytest.mark.parametrize("q", ["What's on my calendar tomorrow?", "Do I have anything on Friday?", "When is my next appointment?",
                               "Am I free Saturday?", "What's happening this weekend?", "What time is my meeting?",
                               "What are my plans for tonight?", "What does my week look like?"])
def test_calendar_questions(q):
    assert roomcal.note(q, NOW, lambda: ICS) and not voiceguard.room_gated(q)


@pytest.mark.parametrize("q", ["Will it rain tomorrow?", "What's the capital of Peru?", "How many people live there?", "Turn on the lamp"])
def test_other_questions_get_no_calendar(q):
    assert roomcal.note(q, NOW, lambda: pytest.fail("read the calendar")) == ""


@pytest.mark.parametrize("q", ["Add dentist to my calendar on Friday", "Move my meeting to three", "Cancel the appointment tomorrow",
                               "Schedule a haircut for Monday", "Can you put game night on the calendar?", "Delete that event"])
def test_changes_need_an_ok(q):
    assert voiceguard.room_gated(q)


@pytest.mark.parametrize("q", ["Cancel the timer", "Put on some jazz", "Change the lights to blue", "Move the music to the kitchen"])
def test_unrelated_commands_stay_free(q):
    assert not voiceguard.room_gated(q)


def test_unreadable_says_so(monkeypatch):
    def boom():
        raise OSError
    assert "can't be read right now" in roomcal.note("What's on my calendar?", NOW, boom)
    monkeypatch.delenv("OMI_CALENDAR_URL", raising=False)
    assert "can't be read right now" in roomcal.note("What's on my calendar?", NOW)


def test_only_in_the_room_prompt(monkeypatch):
    monkeypatch.setenv("OMI_CALENDAR_URL", "http://x"); monkeypatch.setattr(roomcal, "fetch", lambda: ICS)
    be = responder.OpenClawAnswer.__new__(responder.OpenClawAnswer)
    q = "What's on my calendar this week?"
    assert "Damon's calendar" in be.prompt(q, "", "voice-pe") and "Damon's calendar" not in be.prompt(q, "", "omi-phone")
    assert "sessions_send" in be.prompt(q, "", "voice-pe") and "never use sessions_send" in be.prompt(q, "", "voice-pe-test")
    assert "Room speaker handoff" not in be.prompt(q, "", "voice-pe-test")
