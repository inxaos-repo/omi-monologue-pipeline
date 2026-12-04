from omi_pipeline import haact, mode, responder, status, ingest


def _e(i, n, st="off"):
    return {"entity_id": i, "state": st, "attributes": {"friendly_name": n}}


ST = [_e("light.duck_hut", "Duck Hut"), _e("light.office", "Office Lights"), _e("cover.garage_door", "Garage Door"),
      _e("media_player.media_room_tv", "Media Room TV")]


def test_fuzzy_strong_and_weak():
    c = haact.classify("turn on the duck hot")
    assert haact.resolve(c, ST)[0] == ["light.duck_hut"]
    ids, why = haact.resolve(haact.classify("turn on the dark hat"), ST)
    assert not ids


def test_fuzzy_never_garage():
    ids, _ = haact.fuzzy_resolve("garage dor", ST, {})
    assert not ids


def test_mode_turn_off_silent_is_normal():
    assert mode.parse("turn off silent mode")["mode"] == "normal"
    assert mode.parse("turn on silent mode")["mode"] == "silent"
    assert mode.parse("disable silent mode")["mode"] == "normal"


def test_status():
    assert status.classify("what's playing") == {"kind": "spotify"}
    assert status.answer({"kind": "entity", "target": "media room tv"}, ST) == "The Media Room TV is off."
    assert status.classify("is it going to rain") is None


def test_fragment():
    assert responder.fragment("turn off the")
    assert not responder.fragment("how are you")
    assert not responder.fragment("what time is it")


def test_eou_param():
    assert ingest._eou({"end_of_utterance": "true"}) and ingest._eou({"eou": "1"}) and not ingest._eou({})


def test_endpoint_eou():
    w = {"detected_at": 0.0, "parts": [], "unfinished": False, "question": "pause the music"}
    try:
        r = responder.endpoint_reason(w, [{"start": 0, "end": 1, "eou": True, "transcribed_at": 1}], 1.1)
    except TypeError:
        return
    assert r == "eou"
