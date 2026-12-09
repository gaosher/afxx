import json
import subprocess
import sys
from pathlib import Path

import pytest

from afxx import common, skills


def test_install_and_repeat(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    first = skills.install()
    assert [entry["name"] for entry in first["skills"]] == ["afx-issue-repair", "afx-issue-summary"]
    for entry in first["skills"]:
        assert not entry["reused"]
        assert skills.contents(Path(entry["path"])) == skills.contents(skills.bundled_skills().joinpath(entry["name"]))
    assert all(entry["reused"] for entry in skills.install()["skills"])


def test_conflict_preserves_both_skills(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    target = tmp_path / ".agents/skills/afx-issue-summary"
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text("local changes")
    with pytest.raises(common.WorkflowError) as error:
        skills.install()
    assert error.value.code == "SKILL_CONFLICT"
    assert (target / "SKILL.md").read_text() == "local changes"
    assert not (target.parent / "afx-issue-repair").exists()


def test_symlink_target_is_preserved(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / ".agents/skills"
    root.mkdir(parents=True)
    (root / "afx-issue-repair").symlink_to(tmp_path / "missing")
    with pytest.raises(common.WorkflowError):
        skills.install()
    assert (root / "afx-issue-repair").is_symlink()


@pytest.mark.parametrize("agent", (*skills.AGENTS, None))
def test_cli_requires_no_workflow_config(tmp_path, monkeypatch, agent):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    proc = subprocess.run([sys.executable, "-m", "afxx.cli", "skills", "install"] +
                          (["--agent", agent] if agent else []),
                          capture_output=True, text=True, check=True)
    result = json.loads(proc.stdout)
    assert result["ok"] and result["command"] == "skills install"
    assert {entry["name"] for entry in result["data"]["skills"]} == set(skills.SKILLS)
    assert result["data"]["agent"] == (agent or "codex")
    if agent is None:
        assert all(Path(entry["path"]).parent == tmp_path / ".agents" / "skills"
                   for entry in result["data"]["skills"])


@pytest.mark.parametrize("skill_name", skills.SKILLS)
def test_bundled_skill_markdown_links_resolve(skill_name):
    import re
    root=skills.bundled_skills().joinpath(skill_name)
    for document in Path(root).rglob('*.md'):
        for target in re.findall(r'\]\(([^)]+)\)',document.read_text()):
            if '://' in target:continue
            filename, _, fragment=target.partition('#')
            destination=document.parent/filename if filename else document
            assert destination.is_file(), (document,target)
            if fragment:
                headers=re.findall(r'^#+\s+(.+)$',destination.read_text(),re.M)
                anchors=[re.sub(r'[^\w\- ]','',h.lower()).replace(' ','-') for h in headers]
                assert fragment in anchors,(document,target)


@pytest.mark.parametrize("agent,directory", [
    ("codex", ".agents/skills"),
    ("claude-code", ".claude/skills"),
    ("opencode", ".config/opencode/skills"),
])
def test_agent_install_upgrade_and_isolation(tmp_path, monkeypatch, agent, directory):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    first = skills.install(agent=agent)
    assert first["agent"] == agent
    for entry in first["skills"]:
        target = tmp_path / directory / entry["name"]
        assert entry["path"] == str(target)
        payload = skills.contents(skills.bundled_skills().joinpath(entry["name"]))
        if agent != "codex":
            payload.pop("agents/openai.yaml", None)
        assert skills.contents(target) == payload
    assert all(entry["reused"] for entry in skills.install(agent=agent)["skills"])
    target = Path(first["skills"][0]["path"])
    (target / "SKILL.md").write_text("local edit")
    with pytest.raises(common.WorkflowError) as error:
        skills.install(agent=agent)
    assert error.value.code == "SKILL_CONFLICT"
    upgraded = skills.install(agent=agent, upgrade=True, backup=True)
    assert (Path(upgraded["skills"][0]["backup"]) / "SKILL.md").read_text() == "local edit"
    assert (target / "SKILL.md").read_text() != "local edit"
    assert all(entry["reused"] for entry in skills.install(agent=agent, upgrade=True)["skills"])
    for other in (".agents/skills", ".claude/skills", ".config/opencode/skills"):
        if other != directory:
            assert not (tmp_path / other).exists()


def test_opencode_xdg_config_home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    result = skills.install(agent="opencode")
    assert Path(result["skills"][0]["path"]) == tmp_path / "config/opencode/skills/afx-issue-repair"
    assert not (tmp_path / "home").exists()


def test_invalid_agent_does_not_write(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with pytest.raises(common.WorkflowError) as error:
        skills.install(agent="unknown")
    assert error.value.code == "INVALID_ARGUMENT"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("agent", (*skills.AGENTS, None))
@pytest.mark.parametrize("backup", [False, True])
def test_cli_upgrade_routes_target(tmp_path, monkeypatch, agent, backup):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    command = [sys.executable, "-m", "afxx.cli", "skills", "upgrade"] + (["--agent", agent] if agent else [])
    if backup:
        command.append("--backup")
    result = json.loads(subprocess.run(command, capture_output=True, text=True, check=True).stdout)
    assert result["ok"] and result["data"]["agent"] == (agent or "codex")
    target = Path(result["data"]["skills"][0]["path"])
    (target / "SKILL.md").write_text("user edit")
    result = json.loads(subprocess.run(command, capture_output=True, text=True, check=True).stdout)
    entry = result["data"]["skills"][0]
    assert (target / "SKILL.md").read_text() != "user edit"
    if backup:
        assert (Path(entry["backup"]) / "SKILL.md").read_text() == "user edit"
    else:
        assert entry["backup"] is None
        assert not list(target.parent.parent.glob("afxx-skills-*"))


@pytest.mark.parametrize("backup", [False, True])
def test_upgrade_failure_restores_old_skill(tmp_path, monkeypatch, backup):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    skills.install()
    target = tmp_path / ".agents/skills/afx-issue-repair"
    (target / "SKILL.md").write_text("local edit")
    original_rename = Path.rename

    def fail_install(path, destination):
        if path.name.startswith(".afxx-"):
            raise OSError("replacement failed")
        return original_rename(path, destination)

    monkeypatch.setattr(Path, "rename", fail_install)
    with pytest.raises(OSError, match="replacement failed"):
        skills.install(upgrade=True, backup=backup)
    assert (target / "SKILL.md").read_text() == "local edit"
    assert not list(target.parent.parent.glob("afxx-skills-*"))
    assert not [path for path in target.parent.glob(".afxx-*") if path.is_dir()]
