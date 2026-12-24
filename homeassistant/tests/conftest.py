"""A bare in-process Home Assistant core in a temp folder: no server, no devices, no real config."""
import homeassistant  # noqa: F401  (first: it aliases httpx)
import json
import pathlib

import pytest
from aiohttp import web
from homeassistant import auth, bootstrap, config_entries, core, loader

SRC = pathlib.Path(__file__).parents[1] / "custom_components"


@pytest.fixture
async def hass(tmp_path):
    (tmp_path / "custom_components").symlink_to(SRC)
    h = core.HomeAssistant(str(tmp_path))
    loader.async_setup(h)
    h.config_entries = config_entries.ConfigEntries(h, {})
    await bootstrap.async_load_base_functionality(h)
    h.auth = await auth.auth_manager_from_config(h, [], [])
    h.set_state(core.CoreState.running)
    yield h
    await h.async_stop(force=True)


class Omi:
    """Fake omi-ingest text-turn endpoint."""

    def __init__(self):
        self.status, self.reply, self.raw, self.calls = 200, {"text": "", "continue": False}, None, []

    async def handle(self, req):
        self.calls.append((await req.json(), req.headers.get("Authorization")))
        return web.Response(status=self.status, text=self.raw or json.dumps(self.reply), content_type="application/json")


@pytest.fixture
async def omi():
    o = Omi()
    app = web.Application()
    app.router.add_post("/v1/voice/text-turn", o.handle)
    r = web.AppRunner(app)
    await r.setup()
    s = web.TCPSite(r, "127.0.0.1", 0)
    await s.start()
    o.url = f"http://127.0.0.1:{s._server.sockets[0].getsockname()[1]}"
    yield o
    await r.cleanup()
