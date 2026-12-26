"""A question of Bob's at a room speaker: its microphone opens by itself, and a "yes" from the television must not move the garage."""
import time

import pytest
from test_quiet_late import h, srv, OMI, PE, PINE, Agent, ask, env, phone, q, tell, until  # noqa: F401

from omi_pipeline import goon, room


def turn(q, dev, text, reopened, asked=True, woke=True):
    goon._asked.clear(), goon._rooms.clear()
    if asked: room._asked[dev] = {"id": "x", "turn": "x", "text": "Shall I open the garage door?", "at": time.time() - 4, "until": time.time() + 60}
    if woke: room._woke[dev] = time.time() - 1
    room._reopened[dev] = reopened; room.run(dev, text, be=Agent(q)); return f"{dev}-t{room._turns[dev]['id']}"


@pytest.mark.parametrize("dev", [PE, PINE])
@pytest.mark.parametrize("reopened,asked,woke,unsure", [(True, True, True, True), (False, True, False, True), (False, True, True, False), (False, False, True, False)])
def test_who_said_it(q, dev, reopened, asked, woke, unsure):
    a = turn(q, dev, "Open it.", reopened, asked, woke); assert goon.unsure(a) is unsure and goon.unsure(dev) is unsure and goon.unsure("omi-phone") is unsure and goon.unsure(None) is unsure


def test_hey_bob_afterwards_is_free(q):
    old = turn(q, PINE, "Open it.", True); room._reopened[PINE] = False; room._woke[PINE] = time.time() - 1; room._asked.clear(); room.run(PINE, "Open the garage door.", be=Agent(q)); assert goon.unsure(old) and not goon.unsure(f"{PINE}-t{room._turns[PINE]['id']}")


def test_an_address_nobody_knows_any_more(): assert goon.unsure("omi-phone-t00000000")
