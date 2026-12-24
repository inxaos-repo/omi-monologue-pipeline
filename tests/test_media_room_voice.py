from omi_pipeline import haact, musicmove


def S(eid, name, state="on", aliases=None, area=None):
    s = {"entity_id": eid, "state": state, "attributes": {"friendly_name": name}}
    if aliases is not None:
        s["_aliases"] = aliases
        s["_area"] = area
    return s


STATES = [
    S("media_player.onkyo_tx_nr686_ed2853_2", "Onkyo TX-NR686 ED2853", "unavailable", [], None),
    S("media_player.onkyo_tx_nr686_ed2853_3", "Onkyo receiver", "unavailable", [], None),
    S("media_player.media_room_2", "Media Room", "on", ["media room receiver", "yamaha", "media room yamaha",
                                                       "Media Room Receiver"], "Media Room"),
    S("media_player.tx_nr686", "TX-NR686", "on", ["Loft Receiver"], "Loft"),
    S("media_player.media_room_tv", "Media Room TV", "on", [], "Media Room"),
    S("media_player.media_room_tv_2", "Media Room TV", "unavailable", [], "Media Room"),
    S("light.office", "Office", "off", [], "Office"),
]


def test_alias_resolves_media_room_receiver():
    ents, why = haact.resolve({"action": "turn_off", "target": "media room receiver"}, STATES)
    assert ents == ["media_player.media_room_2"], why
    ents, _ = haact.resolve({"action": "turn_off", "target": "loft receiver"}, STATES)
    assert ents == ["media_player.tx_nr686"]


def test_multi_target_carries_room():
    cmd = haact.classify("turn off the media room TV and the receiver")
    assert cmd["targets"] == ["the media room tv", "the receiver"] or cmd["targets"][1].endswith("receiver")
    res, why = haact.resolve_all(cmd, STATES)
    assert why is None
    assert [e for _, es in res for e in es] == ["media_player.media_room_tv", "media_player.media_room_2"]


def test_multi_fast_calls_per_domain(monkeypatch):
    monkeypatch.setattr(haact, "write", lambda rec: rec)
    monkeypatch.setattr(haact, "configured", lambda: True)
    calls = []
    cmd = haact.classify("turn off the media room tv and the receiver")
    r = haact.fast(cmd, device="d", turn_id="T", transcript="x", st=STATES,
                   caller=lambda d, s, data, t: calls.append((d, s, t)) or {"context": {"id": "c"}})
    assert r["handled"] and r["ok"]
    assert calls == [("media_player", "turn_off",
                      {"entity_id": ["media_player.media_room_tv", "media_player.media_room_2"]})]


def test_search_prefers_available_and_alias(monkeypatch):
    monkeypatch.setattr(haact, "states", lambda: STATES)
    r = haact.search("media room receiver")
    assert r[0]["entity_id"] == "media_player.media_room_2"
    r = haact.search("receiver")
    assert r[-1]["state"] == "unavailable" and r[0]["state"] != "unavailable"


def test_musicmove_classify():
    assert musicmove.classify("play in the media room")["source"] == "Media Room"
    assert musicmove.classify("hey bob, move the music to the loft")["volume"] == ("media_player.tx_nr686", 0.7125)
    assert musicmove.classify("move the music to the whole house")["source"] == "Whole House | Music Assistant"
    assert musicmove.classify("switch the music to downstairs")["source"] == "The Downstairs | Music Assistant"
    assert musicmove.classify("play it on the bedroom speakers")["source"] == "Bedroom Speakers | Music Assistant"
    assert musicmove.classify("move the music to the patio")["source"] == "House and Patio | Music Assistant"
    assert musicmove.classify("play some jazz") is None
    assert musicmove.classify("turn off the media room tv") is None


def test_musicmove_execute_loft_volume_after_play(monkeypatch):
    monkeypatch.setattr(haact, "write", lambda rec: rec)
    monkeypatch.setattr(haact, "configured", lambda: True)
    st = {"state": "playing", "attributes": {"source": "Media Room", "volume_level": 0.5,
                                             "source_list": ["Media Room", "Onkyo TX-NR686 ED2853"]}}
    calls = []

    def caller(d, s, data, t):
        calls.append(s)
        if s == "select_source":
            st["attributes"]["source"] = data["source"]
        if s == "media_play":
            st["state"], st["attributes"]["volume_level"] = "playing", 0.9  # Spotify resets it
        if s == "volume_set":
            assert data == {"volume_level": 0.5}  # as it was, not the usual 0.7125
            st["attributes"]["volume_level"] = 0.5
        return {"context": {"id": "c"}}
    r = musicmove.execute(musicmove.classify("move the music to the loft"), caller=caller,
                          get_state=lambda e: st, sleep=lambda s: None)
    assert r["ok"], r
    assert calls == ["media_pause", "select_source", "media_play", "volume_set"]


def test_musicmove_source_not_taken(monkeypatch):
    monkeypatch.setattr(haact, "write", lambda rec: rec)
    monkeypatch.setattr(haact, "configured", lambda: True)
    st = {"state": "paused", "attributes": {"source": "Pixel", "source_list": ["Media Room"]}}
    calls = []
    r = musicmove.execute(musicmove.classify("play in the media room"),
                          caller=lambda d, s, data, t: calls.append(s) or {},
                          get_state=lambda e: st, sleep=lambda s: None)
    assert not r["ok"] and calls == ["select_source"]


def test_dry_run_calls_nothing(monkeypatch):
    monkeypatch.setattr(haact, "call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("called")))
    r = haact.dry_run("turn off the media room tv and the receiver", st=STATES)
    assert [x["entities"] for x in r["resolved"]] == [["media_player.media_room_tv"], ["media_player.media_room_2"]]
    assert haact.dry_run("play in the media room")["kind"] == "music_move"
