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
    assert tools["afxx_issue"].inputSchema["properties"]["action"]["enum"] == ["claim", "preview", "release", "submit-verify"]
    assert tools["afxx_verify"].inputSchema["properties"]["action"]["enum"] == ["status", "wait"]
    assert all(command in get_args(m.Command) for command in ("issue submit-verify", "verify status", "verify wait"))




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
    assert status["state"] == "running" and status["awaiting_regression"]
    assert not status["terminal"] and not waiting["terminal"]
    assert status["verification"]["outcome"] == "passed"


def test_verify_tasks_removed_from_cli_and_mcp(monkeypatch, capsys):
    from mcp.server.fastmcp.exceptions import ToolError
    monkeypatch.setattr(sys, "argv", ["afxx", "verify", "tasks", "--issue-id", "F001", "--round-no", "1"])
    assert cli.cli() == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "INVALID_ARGUMENT"
    assert "verify tasks" not in get_args(m.Command)
    server = m.create_server()
    with pytest.raises(ToolError):
        call(server, "afxx_verify", dict(action="tasks", issue_id="F001", round_no=1))
    with pytest.raises(ToolError):
        call(server, "afxx_run", dict(command="verify tasks", arguments=[]))
    schema = {t.name: t for t in asyncio.run(server.list_tools())}["afxx_verify"].inputSchema
    assert not set(schema["properties"]) & {"offset", "limit", "task_id", "result", "status", "function_status", "fail_stage"}


@pytest.mark.parametrize("extra", [["--workflow-id", "F001"], ["--workflow-id=F001"]])
def test_verify_submit_rejects_workflow_id(monkeypatch, extra):
    from afxx import common
    monkeypatch.setattr(sys, "argv", ["afxx", "issue", "submit-verify", "--issue-id", "F001", *extra])
    with pytest.raises(common.WorkflowError, match="unrecognized arguments"):
        cli.parse_arguments()


@pytest.mark.parametrize("action", ["submit", "status", "wait"])
def test_verify_mcp_rejects_removed_workflow_id(monkeypatch, action):
    from mcp.server.fastmcp.exceptions import ToolError
    from afxx import mcp_operations
    monkeypatch.setattr(mcp_operations, "submit", lambda *a: pytest.fail("must not submit"))
    server = m.create_server()
    schema = {t.name: t for t in asyncio.run(server.list_tools())}["afxx_verify"].inputSchema
    assert "workflow_id" not in schema["properties"]
    with pytest.raises(ToolError):
        call(server, "afxx_verify", dict(action=action, issue_id="F001", workflow_id="old"))


def test_verify_submit_removed_from_cli_and_mcp(monkeypatch, capsys):
    from mcp.server.fastmcp.exceptions import ToolError
    monkeypatch.setattr(sys, "argv", ["afxx", "verify", "submit", "--issue-id", "F001"])
    assert cli.cli() == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "INVALID_ARGUMENT"
    assert "verify submit" not in get_args(m.Command)
    server = m.create_server()
    with pytest.raises(ToolError):
        call(server, "afxx_verify", dict(action="submit", issue_id="F001"))
    with pytest.raises(ToolError):
        call(server, "afxx_run", dict(command="verify submit", arguments=["--issue-id", "F001"]))
