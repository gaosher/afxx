import subprocess
import sys
from pathlib import Path

import pytest

from afxx import cli, common, testdev


def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def make_repo(tmp_path):
    repo = tmp_path / "test-dev"
    base = repo / "smoke-testing" / "cann-ge"
    (base / "config").mkdir(parents=True)
    (base / "libs").mkdir(parents=True)
    (base / "config" / "xman.ini").write_text("[COMMON]\nservice_under_test = AutoFuse\n", encoding="utf-8")
    (base / "libs" / "__init__.py").write_text("", encoding="utf-8")
    (base / "xfusion_fmk.py").write_text(
        "import os, sys\nprint('fake-runner', sys.argv[1:])\nprint('cwd', os.getcwd())\n",
        encoding="utf-8",
    )
    cases = {
        "feat_tf/tc_af_tf_0001.py": "import tensorflow as tf\nprint(tf)\n",
        "feat_torch/tc_af_torch_0001.py": "import torch\nprint(torch)\n",
        "feat_unknown/tc_af_unknown_0001.py": "print('unknown')\n",
    }
    for relative, source in cases.items():
        path = base / "feature" / "AutoFuse" / "iter1" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init")
    _git(repo, "branch", "-M", "main")
    return repo


def test_classify_source_by_imports():
    assert testdev.classify_source("import tensorflow as tf\n")[0] == "TF"
    assert testdev.classify_source("from tensorflow.python import ops\n")[0] == "TF"
    assert testdev.classify_source("import torch\n")[0] == "PyTorch"
    assert testdev.classify_source("import torch_npu\n")[0] == "PyTorch"
    assert testdev.classify_source("import tensorflow\nimport torch\n")[0] == "UNKNOWN"
    assert testdev.classify_source("print('no imports')\n")[0] == "UNKNOWN"


def test_sync_list_and_classify(tmp_path):
    repo = make_repo(tmp_path)
    cache = tmp_path / "cache"
    result = testdev.sync(repo=str(repo), ref="main", cache_dir=str(cache), suite="AutoFuse")
    assert result["case_count"] == 3
    cases = testdev.list_cases(cache, result["commit"], suite="AutoFuse")
    by_name = {item["case"]: item for item in cases}
    assert set(by_name) == {"tc_af_tf_0001", "tc_af_torch_0001", "tc_af_unknown_0001"}
    assert testdev.classify_case(cache, result["commit"], by_name["tc_af_tf_0001"]["path"])[0] == "TF"
    assert testdev.classify_case(cache, result["commit"], by_name["tc_af_torch_0001"]["path"])[0] == "PyTorch"
    assert testdev.classify_case(cache, result["commit"], by_name["tc_af_unknown_0001"]["path"])[0] == "UNKNOWN"


def test_run_unknown_requires_framework_and_dispatches_profile(tmp_path):
    repo = make_repo(tmp_path)
    cache = tmp_path / "cache"
    testdev.sync(repo=str(repo), ref="main", cache_dir=str(cache), suite="AutoFuse")
    with pytest.raises(common.WorkflowError) as error:
        testdev.run_case(cache_dir=cache, case="tc_af_unknown_0001", interactive=False)
    assert error.value.code == "FRAMEWORK_REQUIRED"
    plan = testdev.run_case(
        cache_dir=cache, case="tc_af_unknown_0001", framework="tf",
        env_root=tmp_path / "envs", dry_run=True,
    )
    assert plan["framework"] == "TF"
    assert plan["profile"] == "tf"
    assert plan["python"].endswith("/envs/tf/venv/bin/python")
    plan = testdev.run_case(
        cache_dir=cache, case="tc_af_torch_0001",
        env_root=tmp_path / "envs", dry_run=True,
    )
    assert plan["framework"] == "PyTorch"
    assert plan["profile"] == "inductor"


def test_run_materializes_and_executes(tmp_path):
    repo = make_repo(tmp_path)
    cache = tmp_path / "cache"
    testdev.sync(repo=str(repo), ref="main", cache_dir=str(cache), suite="AutoFuse")
    work = tmp_path / "work"
    result = testdev.run_case(
        cache_dir=cache, case="tc_af_torch_0001", python=sys.executable, work_dir=work,
    )
    assert result["framework"] == "PyTorch"
    assert result["returncode"] == 0
    assert "fake-runner" in Path(result["log"]).read_text(encoding="utf-8")
    assert "service_under_test = AutoFuse" in (work / "smoke-testing/cann-ge/config/xman.ini").read_text(encoding="utf-8")


def test_cli_testdev_list(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cache = tmp_path / "cache"
    testdev.sync(repo=str(repo), ref="main", cache_dir=str(cache), suite="AutoFuse")
    monkeypatch.setattr(sys, "argv", ["afxx", "testdev", "list", "--cache-dir", str(cache), "--classify"])
    data = cli.main()
    assert data["total"] == 3
    assert {item["framework"] for item in data["cases"]} == {"TF", "PyTorch", "UNKNOWN"}


def test_work_claims_platform_task_uses_task_framework(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cache = tmp_path / "cache"
    testdev.sync(repo=str(repo), ref="main", cache_dir=str(cache), suite="AutoFuse")
    calls = []
    def fake_call(c, method, path, body=None):
        calls.append((method, path, body))
        if path == "/api/testdev/tasks/claim":
            return {"tasks": [{
                "task_id": 7,
                "case_path": "smoke-testing/cann-ge/feature/AutoFuse/iter1/feat_unknown/tc_af_unknown_0001.py",
                "framework": "TF",
                "source_commit": testdev._commit(cache),
            }]}
        return {"run": {"run_id": 1}, "tasks": []}
    monkeypatch.setattr(testdev, "work", testdev.work)
    from afxx.afx import platform
    monkeypatch.setattr(platform, "call", fake_call)
    result = testdev.work({"platform": {}}, cache_dir=cache, env_root=tmp_path / "envs", machine_id="m1", dry_run=True)
    assert result["claimed"] == 1
    assert result["results"][0]["framework"] == "TF"
    assert result["results"][0]["result"]["profile"] == "tf"
    assert calls[0][2] == {"machine_id": "m1", "limit": 10}
    assert calls[1][1] == "/api/testdev/tasks/7/complete"
    assert calls[1][2]["result"] == "pass"
