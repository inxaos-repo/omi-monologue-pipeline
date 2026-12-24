"""mcp/bob-actions-mcp over stdio with a fake kubectl."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "mcp" / "bob-actions-mcp"


@pytest.fixture
def call(tmp_path):
    k = tmp_path / "bin" / "kubectl"
    k.parent.mkdir()
    k.write_text(f'''#!/bin/bash
echo "$@" >> {tmp_path}/calls
case "$*" in
 *"get deploy"*) printf 'media Deployment jellyfin 1 1\\nhome-assistant Deployment home-assistant 1 1\\na Deployment twin 1 1\\nb Deployment twin 1 <none>\\n';;
 *" logs "*) echo 'ok password=hunter2 Authorization: Bearer abc.def';;
 *"rollout status"*) echo 'deployment "jellyfin" successfully rolled out';;
esac''')
    k.chmod(0o755)
    share = tmp_path / "share"
    (share / "Manuals").mkdir(parents=True)
    (share / "Manuals" / "Bosch dishwasher.pdf").write_text("x")
    (tmp_path / "c.json").write_text(json.dumps({"kubeconfig": "/k", "roots": [str(share)]}))

    def go(name, env={}, **args):
        r = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}) + "\n",
                           capture_output=True, text=True, timeout=20, env={"PATH": f"{k.parent}:{os.environ['PATH']}", "BOB_ACTIONS_CONFIG": str(tmp_path / "c.json"), **env})
        d = json.loads(r.stdout)["result"]
        return d["content"][0]["text"], d.get("isError", False)
    go.calls = lambda: (tmp_path / "calls").read_text().splitlines() if (tmp_path / "calls").exists() else []
    return go


def test_restart_waits_and_uses_fixed_words(call):
    assert call("app_restart", app="jellyfin") == ('Restarted and ready: deployment "jellyfin" successfully rolled out', False)
    assert any("rollout restart -n media deployment/jellyfin" in c for c in call.calls())


@pytest.mark.parametrize("app", ["home-assistant", "twin", "nope", "x; rm -rf /", "--all", "", "jellyfin -n kube-system"])
def test_core_ambiguous_and_odd_names_restart_nothing(call, app):
    assert call("app_restart", app=app)[1] and not any("restart" in c for c in call.calls())


def test_logs_hide_secrets(call):
    text, err = call("app_logs", app="jellyfin")
    assert not err and "hunter2" not in text and "abc.def" not in text and "ok" in text


def test_files_by_name_only(call):
    text, _ = call("files_find", words="dishwasher bosch")
    assert json.loads(text)["files"][0].endswith("Bosch dishwasher.pdf")
    assert json.loads(call("files_find", words="manuals bosch")[0])["files"]  # folder names count
    assert call("files_find", words="")[1]


def test_unknown_tool_is_an_error(call):
    assert call("app_delete", app="jellyfin")[1]


def test_a_long_search_says_it_is_incomplete(call):
    assert "not complete" in call("files_find", env={"BOB_ACTIONS_FIND_S": "0"}, words="nothing")[0]
