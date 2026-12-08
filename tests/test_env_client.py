"""Environment updates reject unauthorized or unrelated occupancy."""
import pytest
from afxx import common, deploy_client
from afxx.environment import python as env


@pytest.mark.parametrize("component", [{"afx": "latest"}, {"torch_npu": "latest"}, {"cann": "latest"}])
def test_busy_update_exits_before_locks_or_mutation(cfg, tmp_path, monkeypatch, component):
    details = {"processes": [{"pid": 123, "command": "/venv/bin/python", "paths": ["/venv/bin/python"]}]}
    def busy(*args):
        raise common.WorkflowError("ENVIRONMENT_IN_USE", "installation in use", details)
    monkeypatch.setattr(env.workflow_runtime, "check_idle", busy)
    monkeypatch.setattr(env, "execute_environment", lambda *a: pytest.fail("must not start update"))
    monkeypatch.setattr(deploy_client, "coordinate", lambda *a, **kw: pytest.fail("must not stop client"))
    with pytest.raises(common.WorkflowError) as caught:
        env.execute(cfg, tmp_path, "update", component)
    assert caught.value.code == "ENVIRONMENT_IN_USE"
    report = common.read(tmp_path / "result.json")
    assert report["error_details"] == details
    assert report["state"] == "failed"


@pytest.mark.parametrize("component", [{"afx": "latest"}, {"torch_npu": "latest"}, {"cann": "latest"}, {}])
def test_update_checks_selected_targets_without_client_control(cfg, tmp_path, monkeypatch, component):
    cfg["python_env"] = {"uv_bin": "/uv"}
    paths = []
    monkeypatch.setattr(env.workflow_runtime, "check_idle", lambda path: paths.append(path))
    monkeypatch.setattr(env, "execute_environment", lambda *a: 0)
    monkeypatch.setattr(deploy_client, "coordinate", lambda *a, **kw: pytest.fail("unexpected client control"))
    if not component:
        with pytest.raises(ValueError, match="请指定具体组件"):
            env.execute(cfg, tmp_path, "update", component)
        assert paths == []
        return
    assert env.execute(cfg, tmp_path, "update", component) == 0
    expected = [cfg["runtime"]["venv_dir"]] if component else []
    if "cann" in component:
        expected.append(cfg["runtime"]["install_root"])
    assert paths == expected


@pytest.mark.parametrize('code,message,details', [
    ('ENVIRONMENT_IN_USE', 'installation in use', {'processes': [{'pid': 123, 'command': '/venv/bin/python', 'paths': ['/venv/bin/python']}]}),
    ('ARTIFACT_DOWNLOAD_FAILED', '包下载失败：HTTP 404', {'http_status': 404, 'url': 'https://packages.example/torch.tar.gz'}),
])
def test_worker_preserves_update_error(cfg, tmp_path, monkeypatch, code, message, details):
    import subprocess
    from afxx import jobs, job_view
    from afxx.environment import bootstrap
    job = tmp_path / 'job'
    common.write(job / 'config.yaml', cfg)
    common.write(job / 'request.json', {'command': 'update'})
    monkeypatch.setattr(jobs.workflow_config, 'validate_config', lambda c: c)
    monkeypatch.setattr(bootstrap, 'prepare', lambda *a: '/python')
    def fail(*args, **kwargs):
        common.write(job / 'result.json', {'error_code': code, 'error': message, 'error_details': details})
        raise subprocess.CalledProcessError(2, ['/python'])
    monkeypatch.setattr(common, 'run', fail)
    assert jobs.worker(job) == 1
    status = common.read(job / 'status.json')
    assert status['error_code'] == code
    assert status['error'] == message
    assert job_view.status_view(status)['error_details'] == details
