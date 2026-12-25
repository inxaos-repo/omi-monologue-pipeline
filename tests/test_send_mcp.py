"""The omi-speak-mcp tool as a module, with a stand-in for the server."""
import importlib.machinery
import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def mcp_tool(monkeypatch):
    p = str(Path(__file__).resolve().parents[1] / "mcp" / "omi-speak-mcp")
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("omi_speak_mcp_t", importlib.machinery.SourceFileLoader("omi_speak_mcp_t", p))); mod.__loader__.exec_module(mod)
    box = {"r": {}}

    def ingest(*a, **k):
        if isinstance(box["r"], Exception):
            raise box["r"]
        return box["r"]
    monkeypatch.setattr(mod, "_ingest", ingest); return mod, box


def test_the_tool_loads(mcp_tool):
    assert mcp_tool[0].ha_tool("ha_call", {"domain": "a", "service": "b"})[1]
