"""Public verify command migration and read-only query contracts."""
import asyncio
import json
import sys
from typing import get_args

import pytest
from afxx import cli, mcp_server as m
from afxx.afx import platform
from test_mcp_tools import call


@pytest.mark.parametrize("action", ["verify", "status", "verify-check", "wait", "wait-for-verify", "tasks", "regression-preview"])
def test_old_issue_verify_commands_rejected(monkeypatch, capsys, action):
    monkeypatch.setattr(sys, "argv", ["afxx", "issue", action, "--issue-id", "F001"])
    assert cli.cli() == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "INVALID_ARGUMENT"


def test_verify_mcp_inventory():
    tools = {t.name: t for t in asyncio.run(m.create_server().list_tools())}
    assert "afxx_issue_status" not in tools
    assert tools["afxx_issue"].inputSchema["properties"]["action"]["enum"] == ["claim", "preview", "release"]
    assert tools["afxx_verify"].inputSchema["properties"]["action"]["enum"] == ["submit", "status", "wait", "tasks"]
    assert all(command in get_args(m.Command) for command in ("verify submit", "verify status", "verify wait", "verify tasks"))


def test_verify_tasks_typed_filters(monkeypatch):
    seen = []
    async def invoke(args):
        seen.append(args)
        return 0, json.dumps({"ok": True, "data": {}, "error": None})
    monkeypatch.setattr(m, "invoke", invoke)
    value = call(m.create_server("/config"), "afxx_verify", dict(action="tasks", issue_id="MF2768", round_no=2,
                 result="skip", function_status="runtime_fail", fail_stage="fused_kernel", offset=20, limit=10, full=True))
    assert not value.isError
    assert seen[0] == ["verify", "tasks", "--config", "/config", "--issue-id", "MF2768", "--round-no", "2", "--full",
                       "--offset", "20", "--limit", "10", "--result", "skip", "--function-status", "runtime_fail", "--fail-stage", "fused_kernel"]


def test_status_and_wait_agree_on_pending_regression(platform_cfg, monkeypatch):
    detail = {"status": "regressing", "rounds": [dict(round_no=1, kind="verify", finished_at=1,
              outcome="passed", fix_version="v", fix_sha256="a" * 64)]}
    monkeypatch.setattr(platform, "issue_detail", lambda *a: detail)
    monkeypatch.setattr(platform, "issue_tasks", lambda *a: {"tasks": []})
    monkeypatch.setattr(platform, "renew", lambda *a: pytest.fail("must not renew"))
    monkeypatch.setattr(platform, "claimed", lambda *a: pytest.fail("must not read lease"))
    status = platform.poll(platform_cfg, "F001", 1, include_tasks=True)
    waiting = platform.verify_check(platform_cfg, "F001", 1)
    for key in ("state", "phase", "awaiting_regression"):
        assert status[key] == waiting[key]
    assert status["state"] == "passed" and status["awaiting_regression"]
