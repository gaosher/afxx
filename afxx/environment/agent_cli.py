#!/usr/bin/env python3
"""Install and inspect CANNBot/Codex CLIs independently of any AI framework."""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import shutil

from afxx import common

PACKAGES = {
    "cannbot": {"package": "cannbot", "version_key": "cannbot_version", "binary": "cannbot"},
    "codex": {"package": "@openai/codex", "version_key": "codex_version", "binary": "codex"},
}


def _npm_environment(root: Path) -> dict[str, str]:
    env = dict(os.environ)
    for key in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "PIP_TARGET", "PIP_PREFIX", "PIP_USER"):
        env.pop(key, None)
    env["npm_config_cache"] = str(root / "npm-cache")
    return env


def _binary(root: Path, name: str) -> Path:
    return root / "node_modules" / ".bin" / name


def _installed(root: Path, settings: dict) -> bool:
    path = root / "agent-cli.json"
    if not path.is_file():
        return False
    try:
        report = common.read(path)
    except (OSError, ValueError):
        return False
    if report.get("state") != "ready":
        return False
    for name, item in PACKAGES.items():
        binary = _binary(root, item["binary"])
        package_json = root / "node_modules" / Path(item["package"]) / "package.json"
        try:
            package_version = common.read(package_json)["version"]
        except (OSError, ValueError, KeyError):
            return False
        if (not binary.is_file()
                or package_version != settings[item["version_key"]]
                or report.get("packages", {}).get(name, {}).get("version") != settings[item["version_key"]]
                or not common.inside(binary.resolve(), root.resolve())):
            return False
    return True


def _platform_packages(settings: dict) -> list[str]:
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x64", "amd64": "x64"}.get(
        platform.machine().lower())
    common.require_code(bool(arch), "INVALID_ARGUMENT",
                        "unsupported Agent CLI platform: " + platform.machine())
    cannbot = settings["cannbot_version"]
    codex = settings["codex_version"]
    return [
        f"@cannbot-release/linux-{arch}@{cannbot}",
        f"@openai/codex-linux-{arch}@npm:@openai/codex@{codex}-linux-{arch}",
    ]


def _write_agent_config(settings: dict, root: Path) -> Path:
    provider = settings["provider"]
    binary = _binary(root, PACKAGES[provider]["binary"])
    client_home = Path.home() / ".local" / "share" / "autofusex"
    path = client_home / "agent.json"
    current = common.read(path) if path.is_file() else {}
    common.require(isinstance(current, dict), "existing agent.json must contain an object")
    current.update({
        "enabled": True,
        "provider": provider,
        "command": [str(binary.resolve())],
        "model": settings.get("model") or ("cannbot/auto" if provider == "cannbot" else "default"),
        "timeout_seconds": settings["timeout_seconds"],
        "probe_model": True,
    })
    common.write(path, current)
    return path


def inspect(c) -> dict:
    """Inspect installed CLIs without npm writes or a paid model request."""
    settings = c.get("agent_cli")
    if not settings:
        return {"state": "skipped", "reason": "agent_cli 配置缺失"}
    if not settings["enabled"]:
        return {"state": "skipped", "reason": "agent_cli.enabled=false"}
    root = Path(settings["root"]).resolve()
    result = {"state": "not_installed", "root": str(root), "packages": {}, "errors": []}
    env = _npm_environment(root)
    for name, item in PACKAGES.items():
        binary = _binary(root, item["binary"])
        package_json = root / "node_modules" / Path(item["package"]) / "package.json"
        report = {"binary": str(binary), "expected_version": settings[item["version_key"]],
                  "installed": False}
        try:
            report["version"] = common.read(package_json)["version"]
            common.require(report["version"] == settings[item["version_key"]],
                           name + " 版本与配置不一致")
            common.require(binary.is_file() and common.inside(binary.resolve(), root),
                           name + " CLI 二进制不存在或越出安装目录")
            report["cli_version"] = common.capture([str(binary), "--version"], env=env).strip().splitlines()[0]
            report["installed"] = True
        except Exception as error:
            result["errors"].append({"package": name, "error": str(error)[:500]})
        result["packages"][name] = report
    result["state"] = "ready" if all(item["installed"] for item in result["packages"].values()) else "invalid"
    result["agent_config"] = str(Path.home() / ".local" / "share" / "autofusex" / "agent.json")
    result["provider"] = settings["provider"]
    return result


def install(c, job) -> dict:
    settings = c.get("agent_cli")
    if not settings or not settings["enabled"]:
        return {"state": "skipped"}
    common.phase(job, "agent_cli")
    root = Path(settings["root"]).resolve()
    common.require(not root.is_symlink(), "agent_cli.root must not be a symbolic link")
    npm, node = shutil.which("npm"), shutil.which("node")
    common.require_code(npm and node, "DEPENDENCY_MISSING", "Agent CLI 安装需要远端 node 和 npm")
    if not _installed(root, settings):
        root.mkdir(parents=True, exist_ok=True)
        package_json = root / "package.json"
        if not package_json.exists():
            package_json.write_text(json.dumps({"name": "afxx-agent-cli", "private": True}) + "\n")
        argv = [npm, "install", "--prefix", str(root), "--omit=optional", "--no-audit", "--no-fund", "--save-exact"]
        if settings.get("npm_registry"):
            argv.append("--registry=" + settings["npm_registry"])
        argv.extend(PACKAGES[name]["package"] + "@" + settings[PACKAGES[name]["version_key"]]
                    for name in PACKAGES)
        argv.extend(_platform_packages(settings))
        common.run(argv, env=_npm_environment(root))
    report = inspect(c)
    common.require(all(item["installed"] for item in report["packages"].values()),
                   "CANNBot/Codex CLI 安装或版本校验失败")
    config_path = _write_agent_config(settings, root)
    report.update(state="ready", agent_config=str(config_path), provider=settings["provider"])
    common.write(root / "agent-cli.json", report)
    common.update_record(Path(job) / "result.json", agent_cli=report)
    return report
