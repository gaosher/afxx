import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "skills/afx-issue-repair/scripts/prepare_gitcode_pr.py"
spec = importlib.util.spec_from_file_location("prepare_gitcode_pr", SCRIPT)
pr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.delenv("GITCODE_API_TOKEN", raising=False)
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    return str(tmp_path)


def test_check_missing_does_not_prompt_or_write(repo, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda: pytest.fail("must not prompt"))
    assert pr.prepare(repo, check=True)["status"] == "needs_input"
    assert pr.git(repo, "config", "--local", "--get", "gitcode.token").returncode == 1


def test_existing_credentials_and_precedence(repo, monkeypatch):
    pr.git(repo, "config", "--local", "gitcode.token", "local-test-secret")
    assert pr.prepare(repo) == {"status": "ready", "source": "git_local"}
    monkeypatch.setenv("GITCODE_API_TOKEN", "environment-test-secret")
    assert pr.prepare(repo) == {"status": "ready", "source": "environment"}
    assert pr.prepare(repo, decision="skip")["status"] == "skipped"


def test_decline_does_not_save(repo, monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda: "n")
    monkeypatch.setattr(pr.getpass, "getpass", lambda _: pytest.fail("must not request token"))
    assert pr.prepare(repo)["status"] == "skipped"
    assert pr.git(repo, "config", "--local", "--get", "gitcode.token").returncode == 1


def test_create_saves_locally_without_outputting_secret(repo, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    answers = iter(["", "yes"])
    monkeypatch.setattr("builtins.input", lambda: next(answers))
    monkeypatch.setattr(pr.getpass, "getpass", lambda _: "new-test-secret")
    result = pr.prepare(repo)
    assert result == {"status": "ready", "source": "git_local"}
    assert pr.git(repo, "config", "--local", "--get", "gitcode.token").stdout.strip() == "new-test-secret"
    out = capsys.readouterr()
    assert "new-test-secret" not in out.out + out.err + json.dumps(result)


@pytest.mark.parametrize("token", ["", "   "])
def test_empty_token_is_not_skip(repo, monkeypatch, token):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(pr.getpass, "getpass", lambda _: token)
    assert pr.prepare(repo, decision="create")["status"] == "needs_input"


def test_noninteractive_cli_never_defaults_to_skip(repo):
    result = subprocess.run([sys.executable, str(SCRIPT), "--repo", repo], input="", text=True, capture_output=True)
    assert result.returncode == 2
    assert json.loads(result.stdout)["status"] == "needs_input"


def test_interruption_is_not_decline(repo, monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    def cancelled():
        raise EOFError
    monkeypatch.setattr("builtins.input", cancelled)
    assert pr.prepare(repo) == {"status": "needs_input", "reason": "cancelled"}
