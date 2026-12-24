from __future__ import annotations

import json
from pathlib import Path

import pytest

from afxx import bundle, config
from afxx.environment import agent_cli


def _settings(root):
    return {"enabled": True, "root": str(root), "provider": "cannbot", "model": None,
            "timeout_seconds": 300, "cannbot_version": "1.2.3", "codex_version": "0.167.2",
            "npm_registry": None}


def _package(root, name, version):
    package = root / "node_modules" / Path(name) / "package.json"
    package.parent.mkdir(parents=True, exist_ok=True)
    package.write_text(json.dumps({"name": name, "version": version}))
    binary_name = "cannbot" if name == "cannbot" else "codex"
    binary = root / "node_modules" / ".bin" / binary_name
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_text("#!/bin/sh\nexit 0\n")
    binary.chmod(0o700)


def test_agent_cli_template_is_framework_independent(tmp_path):
    output = tmp_path / "config.yaml"
    config.write_template(tmp_path, output, environment="test", afxx_root="/mnt/work", mlir=False)
    c = config.config(output)
    assert c["agent_cli"]["enabled"] is True
    assert c["agent_cli"]["root"] == "/mnt/work/agent-cli"
    assert c["agent_cli"]["provider"] == "cannbot"
    assert c["agent_cli"]["cannbot_version"] == "1.2.3"
    assert c["agent_cli"]["codex_version"] == "0.167.2"


def test_install_both_clis_and_switch_provider_without_reinstall(tmp_path, monkeypatch):
    root = tmp_path / "agent-cli"
    home = tmp_path / "home"
    job = tmp_path / "job"
    job.mkdir()
    monkeypatch.setattr(agent_cli.Path, "home", lambda: home)
    monkeypatch.setattr(agent_cli.shutil, "which", lambda name: "/usr/bin/" + name)
    calls = []

    def fake_npm(argv, **kwargs):
        calls.append(argv)
        _package(root, "cannbot", "1.2.3")
        _package(root, "@openai/codex", "0.167.2")

    monkeypatch.setattr(agent_cli.common, "run", fake_npm)
    monkeypatch.setattr(agent_cli.common, "capture", lambda argv, **kwargs:
                        "cannbot 1.2.3" if "cannbot" in argv[0] else "codex-cli 0.167.2")
    c = {"agent_cli": _settings(root)}
    first = agent_cli.install(c, job)
    assert first["state"] == "ready"
    assert first["provider"] == "cannbot"
    assert len(calls) == 1
    assert "cannbot@1.2.3" in calls[0]
    assert "@openai/codex@0.167.2" in calls[0]
    assert "--omit=optional" in calls[0]
    assert any(item.startswith("@cannbot-release/linux-") for item in calls[0])
    assert any(item.startswith("@openai/codex-linux-") and "@npm:@openai/codex@" in item for item in calls[0])
    saved = json.loads((home / ".local/share/autofusex/agent.json").read_text())
    assert saved["provider"] == "cannbot"
    assert saved["model"] == "cannbot/auto"
    assert saved["command"] == [str(root / "node_modules/.bin/cannbot")]

    second = agent_cli.install(c, job)
    assert second["state"] == "ready" and len(calls) == 1
    c["agent_cli"]["provider"] = "codex"
    selected = agent_cli.install(c, job)
    assert selected["provider"] == "codex" and len(calls) == 1
    saved = json.loads((home / ".local/share/autofusex/agent.json").read_text())
    assert saved["provider"] == "codex" and saved["model"] == "default"
    assert saved["command"] == [str(root / "node_modules/.bin/codex")]
    assert json.loads((root / "agent-cli.json").read_text())["state"] == "ready"


def test_agent_cli_absent_disabled_and_missing_node(tmp_path, monkeypatch):
    job = tmp_path / "job"
    job.mkdir()
    assert agent_cli.install({}, job)["state"] == "skipped"
    c = {"agent_cli": dict(_settings(tmp_path / "cli"), enabled=False)}
    assert agent_cli.install(c, job)["state"] == "skipped"
    c["agent_cli"]["enabled"] = True
    monkeypatch.setattr(agent_cli.shutil, "which", lambda name: None)
    with pytest.raises(Exception) as error:
        agent_cli.install(c, job)
    assert getattr(error.value, "code", None) == "DEPENDENCY_MISSING"


def test_agent_cli_only_update_does_not_touch_framework(tmp_path, monkeypatch):
    from afxx.environment import python, update_client
    job = tmp_path / "job"
    job.mkdir()
    # The selection returns before reading any framework manifest.
    assert python.update({}, job, {"agent_cli": True}) is None
    monkeypatch.setattr(update_client.runtime, "check_idle", lambda path: (_ for _ in ()).throw(AssertionError(path)))
    assert update_client.occupants({}, {"agent_cli": True}) == []


def test_agent_cli_module_is_in_frozen_runtime_bundle(cfg):
    receipt = bundle.prepare(cfg)
    directory = Path(cfg["local"]["state_dir"]) / "runtimes" / receipt["sha256"]
    manifest = json.loads((directory / "runtime.json").read_text())
    assert "afxx/environment/agent_cli.py" in manifest["files"]
    assert (directory / "afxx/environment/agent_cli.py").is_file()
