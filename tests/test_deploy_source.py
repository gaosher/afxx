import sys
import pytest
from afxx import cli, common, config, jobs


def test_source_override_is_frozen_without_editing_config(cfg, tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    common.write(path, cfg)
    original = path.read_bytes()
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    monkeypatch.setattr(sys, "argv", ["afxx", "deploy", "--config", str(path), "--source", str(worktree), "--dry-run"])
    monkeypatch.setattr(jobs, "local_preflight", lambda *a: None)
    seen=[]
    def submit(c, request, key, dry):
        seen.append(c)
        common.write(tmp_path / "frozen.yaml", c)
        return {"job":"dry", "dry_run":True}
    monkeypatch.setattr(jobs, "submit", submit)
    cli.main()
    assert seen[0]["local"]["source_dir"] == str(worktree.resolve())
    assert common.read(tmp_path / "frozen.yaml")["local"]["source_dir"] == str(worktree.resolve())
    assert path.read_bytes() == original
    assert config.config(path)["local"]["source_dir"] == cfg["local"]["source_dir"]
    with pytest.raises(ValueError):
        config.config(path, "full", str(tmp_path / "missing"))


def test_mcp_source_forwarding(monkeypatch):
    from afxx import mcp_server as m, mcp_operations as op
    from test_mcp_tools import call
    seen=[]
    monkeypatch.setattr(op, "submit", lambda command, args, path, key: seen.append(args) or {"ok":True,"data":{}})
    result=call(m.create_server(), "afxx_deploy", {"workflow_id":"F001", "source":"/tmp/worktree"})
    assert not result.isError
    assert seen[0][seen[0].index("--source")+1] == "/tmp/worktree"
