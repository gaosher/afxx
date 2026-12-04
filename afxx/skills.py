"""Install bundled skills for local agents without workflow configuration."""
import os
import shutil
import tempfile
from importlib.resources import files
from pathlib import Path

from afxx import common

AGENTS = ("codex", "claude-code", "opencode")

SKILLS = ("afx-issue-repair", "afx-issue-summary")


def bundled_skills():
    root = files("afxx").joinpath("bundled_skills")
    if root.is_dir():
        return root
    # Editable/source installs share the repository's single skill source.
    root = Path(__file__).resolve().parent.parent / "skills"
    common.require_code(root.is_dir(), "SKILLS_NOT_PACKAGED", "AFXX skill resources are missing; reinstall afxx")
    return root


def contents(root):
    result = {}
    for child in root.iterdir():
        common.require_code(not (isinstance(child, Path) and child.is_symlink()),
                            "SKILL_CONFLICT", f"Skill contains a symbolic link: {child}")
        if child.is_dir():
            result.update({child.name + "/" + key: value for key, value in contents(child).items()})
        else:
            result[child.name] = child.read_bytes()
    return result


def install(*, upgrade=False, agent="codex", backup=False):
    common.require_code(agent in AGENTS, "INVALID_ARGUMENT", f"Unsupported skill agent: {agent}")
    source = bundled_skills()
    if agent == "opencode":
        config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config").expanduser()
        destination = config_home / "opencode" / "skills"
    else:
        destination = Path.home() / (".claude" if agent == "claude-code" else ".agents") / "skills"
    destination.mkdir(parents=True, exist_ok=True)
    with common.lock(destination / ".afxx-install.lock"):
        payloads = {name: contents(source.joinpath(name)) for name in SKILLS}
        if agent != "codex":
            for payload in payloads.values():
                payload.pop("agents/openai.yaml", None)
        for name, payload in payloads.items():
            target = destination / name
            common.require_code(not target.is_symlink(), "SKILL_CONFLICT", f"Skill target is a symbolic link: {target}")
            if target.exists():
                common.require_code(target.is_dir() and (upgrade or contents(target) == payload),
                                    "SKILL_CONFLICT", f"Existing skill differs: {target}; move it aside before reinstalling")
        installed = []
        for name, payload in payloads.items():
            target = destination / name
            reused = target.exists() and contents(target) == payload
            backup_path = None
            backup_root = None
            if not reused:
                staging = Path(tempfile.mkdtemp(prefix=".afxx-", dir=destination))
                try:
                    for relative, content in payload.items():
                        path = staging / relative
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(content)
                    if target.exists():
                        backup_root = Path(tempfile.mkdtemp(prefix='afxx-skills-', dir=destination.parent))
                        backup_path = backup_root / name
                        target.rename(backup_path)
                    try:
                        staging.rename(target)
                    except BaseException:
                        if backup_path is not None:
                            backup_path.rename(target)
                            backup_root.rmdir()
                        raise
                    if backup_root is not None and not backup:
                        shutil.rmtree(backup_root)
                        backup_path = None
                finally:
                    if staging.exists():
                        shutil.rmtree(staging)
            installed.append({"name": name, "path": str(target), "reused": reused, "backup": str(backup_path) if backup_path else None})
    return {"agent": agent, "skills": installed}
