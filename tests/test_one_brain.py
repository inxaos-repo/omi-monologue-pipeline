"""One prompt for every speaker, results that come late, and tell_damon. Fakes only."""
import pytest

from omi_pipeline import haact, mode, outreach, responder, room, speak
from test_room import Gateway, env, post, srv  # noqa: F401

PE = "voice-pe"


@pytest.fixture(autouse=True)
def one(monkeypatch, env):  # noqa: F811
    monkeypatch.setenv("OMI_ONE_BRAIN", "*")
    monkeypatch.setattr(outreach, QUIET, lambda *a, **k: False)


QUIET = next(n for n in dir(outreach) if "quiet" in n.lower() and callable(getattr(outreach, n)))


def test_off_unless_named(monkeypatch):
    for v, on in (("", False), ("voice-pe-test", False), ("voice-pe", True), ("*", True)):
        monkeypatch.setenv("OMI_ONE_BRAIN", v)
        assert room.one_brain("voice-pe-t1a2b3c4d") is on


def test_every_speaker_gets_the_same_prompt_but_for_the_facts():
    b = responder.OpenClawAnswer()
    phone, kitchen = b.prompt("Restart Jellyfin", "", "omi-phone"), b.prompt("Restart Jellyfin", "", "kitchen-pi")
    assert phone.replace("omi-phone", "X") == kitchen.replace("kitchen-pi", "X")  # a new speaker needs nothing
    pe = b.prompt("Restart Jellyfin", "", PE)
    assert "everyone in the room" in pe and "Heard by: Damon" in phone
    assert all(p.startswith("[SPOKEN REQUEST]") and "verified: no" in p for p in (phone, pe))


def test_silent_mode_and_test_turns(monkeypatch):
    b = responder.OpenClawAnswer()
    assert "message nobody" in b.prompt("x", "", "voice-pe-test")
    monkeypatch.setattr(mode, "speech_allowed", lambda: False)
    assert "SILENT MODE" in b.prompt("x", "", PE) and "omi-phone" not in b.prompt("x", "", "omi-phone")


def test_a_late_result_goes_to_telegram_when_the_speaker_cannot_announce(srv, env):  # noqa: F811
    code, r = post(f"{srv}/v1/speak?device=voice-pe-t1a2b3c4d", {"text": "Jellyfin is back up."})
    assert code == 200 and r["late"] == "telegram" and env == ["🎙️ (living room speaker) Jellyfin is back up."]


def test_a_late_result_is_announced_once_and_not_over_a_new_question(srv, env, monkeypatch):  # noqa: F811
    calls = []
    monkeypatch.setenv("OMI_ROOM_SATELLITE", "assist_satellite.x")
    monkeypatch.setattr(haact, "_default_call", lambda *a: calls.append(a) or {"ok": True})
    assert post(f"{srv}/v1/speak?device={PE}", {"text": "Done."})[1]["late"] == "speaker"
    assert calls == [("assist_satellite", "announce", {"message": "Done."}, {"entity_id": "assist_satellite.x"})] and env == []
    room._turns[PE] = {"id": "ffffffff", "device": PE, "at": 0, "open": True, "lines": []}
    assert room.late(PE, "Old.") == "telegram" and len(calls) == 1
    room._turns.clear()
    monkeypatch.setattr(haact, "_default_call", lambda *a: {"ok": False})
    assert room.late(PE, "Failed.") == "telegram"


def test_undelivered_is_said_so(srv, monkeypatch):  # noqa: F811
    from omi_pipeline import voiceguard
    monkeypatch.setattr(voiceguard, "telegram_send", lambda t: False)
    assert "NOT delivered" in post(f"{srv}/v1/speak?device={PE}", {"text": "Done."})[1]["message"]


def test_test_speaker_never_announces_or_messages(srv, env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OMI_ROOM_SATELLITE", "assist_satellite.x")
    monkeypatch.setattr(haact, "_default_call", lambda *a: pytest.fail("announced"))
    assert post(f"{srv}/v1/speak?device=voice-pe-test", {"text": "x"})[1]["dropped"] == "late"
    assert post(f"{srv}/v1/tell?device=voice-pe-test", {"text": "x"})[1] == {"ok": True, "sent": False, "test": True}
    assert env == []


def test_tell_reaches_only_damon(srv, env):  # noqa: F811
    assert post(f"{srv}/v1/tell?device=omi-phone", {"text": "Private answer.", "to": "12345"})[1]["sent"]
    assert env == ["🎙️ Private answer."]
    assert post(f"{srv}/v1/tell?device=omi-phone", {"text": " "})[0] == 400
    assert post(f"{srv}/v1/tell?device=omi-phone", {"text": "x"}, tok="bad")[0] == 401


def test_old_behaviour_is_untouched_when_off(srv, env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OMI_ONE_BRAIN", "")
    assert post(f"{srv}/v1/speak?device={PE}", {"text": "x"})[1]["dropped"] == "late" and env == []
    assert responder.OpenClawAnswer().prompt("x", "", PE).startswith("[ROOM SPEAKER REQUEST]")


def test_nothing_reaches_telegram_by_itself(monkeypatch):
    gw = Gateway(monkeypatch, "Lima.")
    room.run(PE, "What is the capital of Peru?", be=gw)
    assert gw.bodies and all(b["deliver"] is False and "to" not in b for b in gw.bodies)
