"""What was done for the first part is told to the agent, and a skip, a volume step or a toggle isn't done twice for one sentence. A real second "skip" always is."""
import time

import pytest

from omi_pipeline import goon, haact, media
from test_goes_on import FIRST, MORE, PHONE, PINE, b  # noqa: F401
from test_room import env  # noqa: F401

MA, RX = "media_player.ma", "media_player.rx"


@pytest.fixture
def h(b, monkeypatch):  # noqa: F811
    b.sent = []; b.t = time.time() - 12
    monkeypatch.setenv("OMI_HASS_URL", "http://ha"); monkeypatch.setenv("OMI_HASS_TOKEN", "t"); monkeypatch.setattr(haact, "states", lambda *a, **k: []); monkeypatch.setattr(media, "agent_volume", lambda *a, **k: None)
    monkeypatch.setattr(haact, "_default_call", lambda d, s, data, t: b.sent.append(s) or {}); return b


def agent(service, ent=MA, device=PHONE, domain="media_player", **data):
    return haact.call(domain, service, data, entities=[ent], path="agent", agent="voice", device=device)


def test_the_agents_own_actions_are_in_the_note(h):
    h.wakes(); h.says(FIRST); agent("turn_on", "light.loft", domain="light", brightness_pct=20); agent("volume_set", RX, volume_level=0.5); h.says(MORE); p = h.agent.asked[1]["prompt"]
    assert "light.turn_on on light.loft" in p and "media_player.volume_set on media_player.rx (volume 50%)" in p


def test_nothing_done_nothing_said(h):
    h.wakes(); h.says(FIRST); h.says(MORE); assert "Carried out" not in h.agent.asked[1]["prompt"]


def test_actions_from_before_or_from_elsewhere_are_not(h):
    agent("turn_on", "light.old", domain="light"); goon._done[-1]["t"] -= 60; h.wakes(); h.says(FIRST); agent("turn_on", "light.other", device="voice-pe", domain="light"); h.says(MORE); p = h.agent.asked[1]["prompt"]; assert "light.old" not in p and "light.other" not in p


@pytest.mark.parametrize("service,domain,ent", [("media_next_track", "media_player", MA), ("media_previous_track", "media_player", MA), ("volume_up", "media_player", RX), ("volume_down", "media_player", RX), ("toggle", "light", "light.loft"), ("media_play_pause", "media_player", MA)])
def test_a_step_is_not_done_twice(h, service, domain, ent):
    h.wakes(); h.says(FIRST); assert agent(service, ent, domain=domain)["ok"]; h.says(MORE); r = agent(service, ent, domain=domain)
    assert r["already"] and "NOT SENT" in r["error"] and h.sent == [service]
    assert agent(service, ent, domain=domain)["ok"] and h.sent == [service] * 2  # it insists: he did ask for more


def test_a_skip_by_the_quick_command_counts_too(h):
    h.wakes(); h.says(FIRST); haact.call("media_player", "media_next_track", {}, entities=[MA], path="fast", device=PHONE); h.says(MORE); assert agent("media_next_track")["already"]


@pytest.mark.parametrize("more", ["And skip the next one too.", "And then skip once more.", "And do that twice."])
def test_he_asks_for_it_again_in_the_same_sentence(h, more):
    h.wakes(); h.says(FIRST); agent("media_next_track"); h.says(more); assert agent("media_next_track")["ok"]


def test_a_second_skip_with_a_wake_word(h):
    h.wakes(); h.says(FIRST); agent("media_next_track"); h.says(MORE); h.wakes(); h.says("Please skip this one for me."); assert agent("media_next_track")["ok"] and h.sent == ["media_next_track"] * 2


def test_two_skips_by_voice(h):
    for _ in range(3): haact.call("media_player", "media_next_track", {}, entities=[MA], path="fast", device=PHONE)
    assert len(h.sent) == 3


def test_steps_in_a_row_for_one_question(h):
    """No second part: "ten steps louder" may be ten calls."""
    h.wakes(); h.says(FIRST); [agent("volume_up", RX) for _ in range(10)]; assert len(h.sent) == 10


def test_a_volume_of_another_level(h):
    h.wakes(); h.says(FIRST); agent("volume_set", RX, volume_level=.5); h.says(MORE); assert agent("volume_set", RX, volume_level=.6)["already"]


def test_a_volume_he_corrects(h):
    h.wakes(); h.says(FIRST); agent("volume_set", RX, volume_level=.5); h.says("But not so loud."); assert agent("volume_set", RX, volume_level=.4)["ok"]


@pytest.mark.parametrize("what", ["other player", "other action", "main", "late"])
def test_what_is_not_the_same(h, monkeypatch, what):
    h.wakes(); h.says(FIRST); agent("media_next_track"); h.says(MORE)
    if what == "other player": assert agent("media_next_track", RX)["ok"]
    if what == "other action": assert agent("media_pause")["ok"]
    if what == "main": assert haact.call("media_player", "media_next_track", {}, entities=[MA], path="agent", agent="main")["ok"]
    if what == "late": monkeypatch.setenv("OMI_SAME_S", "0"); time.sleep(0.05); assert agent("media_next_track")["ok"]


def test_a_failed_one_may_be_tried_again(h, monkeypatch):
    h.wakes(); h.says(FIRST); real = haact._default_call
    monkeypatch.setattr(haact, "_default_call", lambda *a: (_ for _ in ()).throw(RuntimeError("refused"))); assert not agent("media_next_track")["ok"]; monkeypatch.setattr(haact, "_default_call", real); h.says(MORE); assert agent("media_next_track")["ok"]
