import pytest

from omi_pipeline import musicmove

DS = "The Downstairs | Music Assistant"
CASES = [
    ("Move my music to the downstairs.", DS),
    ("move my music to downstairs", DS),
    ("Put the music on the downstairs!", DS),
    ("Send my Spotify to the whole house", "Whole House | Music Assistant"),
    ("switch it to the bedroom speakers", "Bedroom Speakers | Music Assistant"),
    ("Take this song to the bedroom.", "Bedroom Speakers | Music Assistant"),
    ("play my music in the loft", "Onkyo TX-NR686 ED2853"),
    ("Play the music on the patio", "House and Patio | Music Assistant"),
    ("move the music to house and patio", "House and Patio | Music Assistant"),
    ("Hey Bob, move this music to the media room.", "Media Room"),
    ("MOVE MY MUSIC TO THE LOFT?", "Onkyo TX-NR686 ED2853"),
    ("put spotify in the media room", "Media Room"),
    ("move the music to the loft", "Onkyo TX-NR686 ED2853"),
]


@pytest.mark.parametrize("text,src", CASES)
def test_wordings(text, src):
    r = musicmove.classify(text)
    assert r and r["source"] == src, text


@pytest.mark.parametrize("text", [
    "Move my music to the down",      # ASR-truncated: no guessing, falls through to the agent
    "move my music to the",
    "move my music to the garage",
    "what music is playing downstairs",
])
def test_no_act(text):
    assert musicmove.classify(text) is None


def test_wake_preroll_detected_at_and_endpoint():
    """Turn 4306eaaae43d4679: 'Hey, Bob.' alone in a 9 s pre-roll chunk must not anchor detection at
    the chunk start (that made wake_max fire immediately -> endpoint_reason 'max')."""
    from omi_pipeline import recent, responder

    def ch(n, s, e, t):
        return {"name": n, "device": "omi-phone", "start": s, "end": e, "text": t,
                "wake": bool(recent.WAKE_RE.search(t)), "transcribed_at": e + 0.5}
    cs = [ch("a", 262.0, 270.92, "Hey, Bob."), ch("b", 271.0, 273.08, "Move my music to the downstairs."),
          ch("c", 273.0, 275.04, "and use the kitchen"), ch("d", 275.0, 277.08, "presence and serve."),
          ch("e", 278.0, 280.12, "")]
    w = recent.find_wake(cs)
    assert w["detected_at"] > 269.5
    assert responder.endpoint_reason(w, cs, 281.0) == "silence"
    fi = responder.fast_intent(w)
    assert fi and fi["kind"] == "music_move" and fi["cmd"]["source"] == "The Downstairs | Music Assistant"


def test_looks_like_move_and_targets():
    assert musicmove.looks_like_move("Move my music to the down")
    assert musicmove.looks_like_move("can you put spotify on in the garage")
    assert not musicmove.looks_like_move("what's the weather tomorrow")
    assert "downstairs" in musicmove.target_names()
    assert musicmove.target(musicmove._clean("The Downstairs."))["source"] == DS
