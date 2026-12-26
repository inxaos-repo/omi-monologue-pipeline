"""2026-12-25 17:22: "Hey Bob, could you pull up the [1.7 s] Bob Voice Research Plan." The phone said "Hang on, digging." into it, the room speaker "Sorry, I missed
the end of that.", and the rest was never joined. Pieces, texts and times as recorded; what a newer app sends is derived from the same recording."""
import json
import threading
import time

import pytest

from omi_pipeline import duck, ledger, recent, responder, room, turns
from test_room import env  # noqa: F401

PHONE, PINE = "omi-phone", "pinevoice"
T0 = 1798248000.0
WAKE = 121.024


def stem(t):
    return f"omi-{PHONE}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(T0 + t))}"


@pytest.fixture
def phone(tmp_path, monkeypatch, env):  # noqa: F811
    arch = tmp_path / "archive"; arch.mkdir()
    for k, v in {"OMI_TELEMETRY_DIR": tmp_path / "tel", "OMI_INTAKE_DIR": tmp_path / "in", "OMI_ANSWER": "1", "OMI_TELEGRAM_GATE": "0", "OMI_LEDGER_ASYNC": "0"}.items():
        monkeypatch.setenv(k, str(v))
    monkeypatch.setattr(responder, "enabled", lambda: True); monkeypatch.setattr(responder.followup, "enabled", lambda: False)
    ledger.reset(); turns.reset(); room.reset()
    for d in (responder._done, responder._acked, responder._inflight, responder._first, responder._empty, responder._hearing):
        d.clear()
    b = type("B", (), {"pieces": [], "handled": [], "said": [], "at": 0.0, "events": []})()
    monkeypatch.setattr(responder, "handle", lambda d, w, be=None: b.handled.append((round(b.at, 2), d, w["question"])) or {"kind": "status"})
    monkeypatch.setattr(responder, "_say", lambda d, t, src=None: b.said.append((round(b.at, 2), d, t)))
    monkeypatch.setattr(duck, "on_turn_end", lambda d: None); monkeypatch.setattr(room, "listening_elsewhere", lambda: None)
    pend = [False]; monkeypatch.setattr(recent, "pending", lambda *a, **k: pend[0])

    def play(until):
        """Every quarter second, as the ticker and the kicks do it."""
        while b.at < until:
            b.at = round(b.at + 0.25, 2)
            for p in [p for p in b.pieces if p["done"] <= b.at]:
                b.pieces.remove(p); fn = f"{p['stem']}.chunk.json"; (arch / fn).write_text(json.dumps(p["d"])); recent.note(arch, fn)
            pend[0] = any(p["got"] <= b.at < p["done"] for p in b.pieces)
            for e in [e for e in b.events if e[0] <= b.at]:
                b.events.remove(e); e[1]()
            monkeypatch.setattr(time, "time", lambda: T0 + b.at)
            responder.check(arch, now=T0 + b.at)
            for th in threading.enumerate():
                if th.name.startswith("heybob-omi"): th.join(2)

    def piece(start, end, text, got, done, n="", st=None, turn=True, **k):
        d = {"device": PHONE, "start": T0 + start, "end": T0 + end, "transcript": text, "received_at": T0 + got, **({"turn": True, "wake_ms": int((T0 + WAKE) * 1000)} if turn else {}), **k}
        if st: d["wake_stitch"] = {"from": stem(st[0]), "text": st[1]}
        b.pieces.append({"stem": stem(start) + n, "d": d, "got": got, "done": done})
    b.play, b.piece = play, piece; b.at = 119.0
    yield b
    monkeypatch.undo(); ledger.reset(); turns.reset(); room.reset(); responder._hearing.clear()


def the_first_part(b):
    b.piece(118.0, 120.5, "Hey Bob, could you", 120.405, 120.96, preroll=True)
    b.piece(121.0, 123.02, "I'm going to pull up the", 122.47, 124.0, preroll=False, st=(118.0, "Hey Bob, could you pull up the..."))
    b.piece(123.0, 123.2, "", 123.633, 125.62, "-1", preroll=False, eou=True, st=(121.0, "I'm going to pull up the"))


WHOLE = "could you pull up the Bob Voice Research Plan."


def test_the_real_case_with_the_app_he_has_now(phone):
    """The rest comes 10 s later with the ordinary recording. Late, but whole, and nothing is said into it."""
    the_first_part(phone); phone.piece(123.2, 133.02, "Bob Voice Research Plan.", 133.086, 134.93, "-2", turn=False, st=(121.0, "Let's do pull up the Bob Voice Research Plan."))
    phone.play(150); assert [h[2] for h in phone.handled] == [WHOLE] and phone.said == [] and phone.handled[0][0] <= 135.25


def test_the_real_case_with_the_app_that_listens_on(phone):
    the_first_part(phone); phone.piece(123.2, 127.0, "Bob Voice Research Plan.", 127.2, 128.0, "-2", preroll=False, eou=True)
    phone.piece(127.0, 130.0, "", 130.2, 130.5, "-3", preroll=False)
    phone.play(150); assert [h[2] for h in phone.handled] == [WHOLE] and phone.said == [] and phone.handled[0][0] <= 128.25


def test_both_devices_as_at_1722(phone):
    """The room speaker comes with its half at 17:22:03.28: it leaves it to the phone, which still hears him."""
    out = []; the_first_part(phone); phone.piece(123.2, 127.0, "Bob Voice Research Plan.", 127.2, 128.0, "-2", preroll=False, eou=True)
    phone.events.append((123.28, lambda: out.append(room.run(PINE, "Did you pull up the..."))))
    phone.play(150); assert out[0]["text"] == "" and out[0]["kind"] == "left" and [h[1:] for h in phone.handled] == [(PHONE, WHOLE)] and phone.said == []


def test_the_room_speaker_hears_it_whole(phone):
    """bob_voice 1.3: it answers, and the phone, with its half, says nothing."""
    the_first_part(phone); phone.events.append((126.9, lambda: room.run(PINE, "Could you pull up the Bob Voice Research Plan?", wait=0)))
    phone.play(150); assert [h[1] for h in phone.handled] == [PINE] and phone.said == []


def test_the_phone_is_quiet_while_the_room_speaker_hears_him(phone, monkeypatch):
    monkeypatch.setattr(room, "speakers", lambda: {PINE: {"satellite": "assist_satellite.p", "name": "Loft"}})
    phone.piece(118.0, 120.5, "Hey Bob.", 120.4, 120.9, preroll=True); phone.piece(121.0, 123.2, "Tell me about my day.", 123.4, 123.9, preroll=False, eou=True)
    phone.events.append((123.0, lambda: room.on_hearing("assist_satellite.p", True))); phone.events.append((128.0, lambda: room.on_hearing("assist_satellite.p", False)))
    phone.play(127.75); assert phone.handled == [] and phone.said == []; phone.play(135); assert [h[2] for h in phone.handled] == ["Tell me about my day."]


def test_sorry_only_after_real_silence(phone):
    the_first_part(phone); phone.piece(123.2, 126.3, "", 126.5, 126.9, "-2", preroll=False); phone.play(150)
    assert phone.said == [] and len(phone.handled) == 1 and 126.75 <= phone.handled[0][0] <= 127.25 and responder.fragment(phone.handled[0][2])


def test_without_another_piece_it_ends_too(phone):
    the_first_part(phone); phone.play(160); assert len(phone.handled) == 1 and phone.handled[0][0] <= 136.25


@pytest.mark.parametrize("end", ["Never mind.", "No, forget it.", "Stop."])
def test_never_mind(phone, end):
    the_first_part(phone); phone.piece(123.2, 125.5, end, 125.7, 126.0, "-2", preroll=False, eou=True); phone.play(150)
    assert phone.handled == [] and phone.said == [] and [t["closed"] for t in turns.recent(5)] == ["dropped: he gave up"]


@pytest.mark.parametrize("half,rest,want", [
    ("Skip to the...", "next song.", "Skip to the next song."), ("Resume my music on the...", "receiver downstairs.", "Resume my music on the receiver downstairs."), ("Show me the K2 on...", "Ecaz.", "Show me the K2 on Ecaz."),
    ("you should have a...", "list of open items.", "you should have a list of open items."), ("could you pull up the...", "Bob Voice Research Plan.", WHOLE)])
def test_the_five_that_were_cut_off(phone, half, rest, want):
    phone.piece(118.0, 120.5, "Hey Bob.", 120.4, 120.9, preroll=True); phone.piece(121.0, 123.2, half, 123.4, 123.9, preroll=False, eou=True, st=(118.0, f"Hey Bob. {half}"))
    phone.piece(123.2, 126.5, rest, 126.7, 127.2, "-2", preroll=False, eou=True); phone.play(150)
    assert [h[2] for h in phone.handled] == [want] and phone.said == []


@pytest.mark.parametrize("q", ["What's next on my calendar?", "Pause my music.", "Turn on the light.", "Tell me about Rome.", "turn it on", "Turn on the light", "tell me about the history of Rome"])
def test_a_whole_sentence_doesnt_wait(phone, q, monkeypatch):
    def once():
        phone.piece(118.0, 120.5, "Hey Bob.", 120.4, 120.9, preroll=True); phone.piece(121.0, 123.2, q, 123.4, 123.9, preroll=False, eou=True); phone.play(130); return phone.handled[-1][0]
    assert once() <= (124.0 if q[-1] in ".?" or q[:4].lower() == "turn" else 125.0)


def test_what_he_says_afterwards_to_someone_else_is_no_second_question(phone):
    """The app that listens on sends the next sentence soon: the question has been answered already."""
    phone.piece(118.0, 120.5, "Hey Bob.", 120.4, 120.9, preroll=True); phone.piece(121.0, 123.2, "What's next on my calendar?", 123.4, 123.9, preroll=False, eou=True)
    phone.piece(123.2, 127.5, "Did you feed the dog?", 127.7, 128.1, "-2", preroll=False, eou=True); phone.play(150); assert len(phone.handled) == 1


def test_the_music_stays_down_while_the_phone_listens(phone):
    the_first_part(phone); phone.play(126); assert duck._talking(PHONE) and responder.still_hearing() == PHONE
    phone.play(160); assert not duck._talking(PHONE)


def test_the_hint_of_a_speaker_that_went_away_ends(monkeypatch):
    monkeypatch.setattr(room, "speakers", lambda: {PINE: {"satellite": "assist_satellite.p"}}); room.on_hearing("assist_satellite.p", True); assert room.speaking() == PINE and room.speaking(time.time() + 16) is None
    room.on_satellite({"entity_id": "assist_satellite.p", "new_state": {"state": "idle"}, "old_state": {"state": "listening"}}); assert room.speaking() is None
    room.on_hearing("assist_satellite.unknown", True); assert room.speaking() is None


@pytest.mark.parametrize("text,cut,up", [("Could you pull up the... never mind.", False, True), ("Tell me about my, uh, never mind", False, True), ("Tell me about the, never mind.", False, True), ("What's playing? Stop.", False, False),
                                         ("Stop.", False, False), ("Never mind.", False, False), ("Turn off the", True, False), ("Turn it on", False, False), ("", False, False), ("What are you waiting for", False, False), ("What is in the", True, False), ("Set a timer for", True, False)])
def test_words(text, cut, up):
    assert recent.cut_off(text) == cut and recent.gave_up(text) == up
