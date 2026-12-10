from concurrent.futures import ThreadPoolExecutor
import sys
import pytest
from afxx import cli, common, jobs, deploy_runs, replay_runs, run_groups


def test_only_mlir_source_build_requires_toolchain(cfg, monkeypatch):
    cfg["build"].update(enable_mlir=True, llvm_build_dir=None, lld_bin=None)
    monkeypatch.setattr(run_groups, "submit", lambda *args, **kwargs: {"state": "prepared"})
    with pytest.raises(common.WorkflowError, match="build.llvm_build_dir and build.lld_bin"):
        deploy_runs.submit(cfg, {"command": "deploy"}, "repair", True)
    assert deploy_runs.submit(cfg, {"command": "deploy", "ci_package": {"pr": 3175}}, "repair", True)["state"] == "prepared"
    cfg["build"]["enable_mlir"] = False
    assert deploy_runs.submit(cfg, {"command": "deploy"}, "repair", True)["state"] == "prepared"


def test_deploy_rounds_are_isolated_from_replay(cfg, monkeypatch):
    submissions = []
    def submit(c, request, execution, dry):
        submissions.append((execution, request))
        return {"job": execution, "state": "queued"}
    monkeypatch.setattr(jobs, "submit", submit)
    with ThreadPoolExecutor(max_workers=4) as pool:
        values = list(pool.map(lambda n: deploy_runs.submit(cfg, {"command": "deploy", "source": n}, "repair"), range(8)))
    assert sorted(row["run"] for row in values) == list(range(1, 9))
    assert len({execution for execution, _ in submissions}) == 8
    assert {request["source"] for _, request in submissions} == set(range(8))
    assert replay_runs.submit(cfg, {"seeds": ["ABC"], "backends": ["cpu"]}, "repair")["run"] == 1
    assert len(run_groups.load(cfg, "repair", "deploy")["runs"]) == 8
    cfg["connection"]["environment"] = "other"
    with pytest.raises(common.WorkflowError, match="state_dir"):
        deploy_runs.submit(cfg, {"command": "deploy"}, "repair")


def test_uncertain_submission_keeps_round_and_can_query(cfg, monkeypatch):
    def fail(*args):
        raise common.WorkflowError("REMOTE_UNAVAILABLE", "lost")
    monkeypatch.setattr(jobs, "submit", fail)
    with pytest.raises(common.WorkflowError) as error:
        deploy_runs.submit(cfg, {"command": "deploy"}, "repair")
    assert error.value.data == {"workflow_id": "repair", "run": 1, "state": "submission_unknown"}
    monkeypatch.setattr(jobs, "query_job", lambda *a: {"state": "success", "result.json": {"runtime": {"hash": "A"}}})
    shown = deploy_runs.status(cfg, "repair", 1, full=True)
    assert shown["result"]["runtime"]["hash"] == "A"
    assert shown["state"] == "success"
    assert "execution" not in shown


@pytest.mark.parametrize("action", ["list", "status"])
def test_deploy_query_routes(cfg, monkeypatch, action):
    monkeypatch.setattr(cli.workflow_config, "config", lambda *a: cfg)
    monkeypatch.setattr(jobs, "local_preflight", lambda *a: None)
    monkeypatch.setattr(jobs, "submit", lambda *a: {"state": "prepared"})
    deploy_runs.submit(cfg, {"command": "deploy"}, "repair", True)
    monkeypatch.setattr(sys, "argv", ["afxx", "deploy", action, "--workflow-id", "repair"])
    assert cli.main()["workflow_id"] == "repair"
    monkeypatch.setattr(sys, "argv", ["afxx", "deploy", "--ignore-client", action, "--workflow-id", "repair"])
    with pytest.raises(common.WorkflowError, match="不接受执行参数"):
        cli.parse_arguments()


def test_public_receipt_keeps_group_and_run():
    result = cli.response("deploy", {"workflow_id": "repair", "run": 2, "job": "internal", "status": {"job": "internal", "state": "success"}})
    assert result["data"] == {"workflow_id": "repair", "run": 2, "state": "success", "available_details": []}


def test_mcp_deploy_allocates_invocations_for_same_group(monkeypatch):
    from afxx import mcp_server as m, mcp_operations as op
    from test_mcp_tools import call
    calls = []
    def submit(command, args, path, key):
        calls.append((args, key))
        return {"ok": True, "data": {"operation_id": key}}
    monkeypatch.setattr(op, "submit", submit)
    server = m.create_server("/config")
    for _ in range(2):
        result = call(server, "afxx_deploy", {"workflow_id": "repair"})
        assert result.structuredContent["data"]["workflow_id"] == "repair"
    assert calls[0][1] != calls[1][1]
    assert all(args[args.index("--workflow-id") + 1] == "repair" for args, _ in calls)


def test_mcp_verify_current_without_workflow_id(monkeypatch):
    from afxx import mcp_server as m, mcp_operations as op
    from test_mcp_tools import call
    seen = []
    monkeypatch.setattr(op, "submit", lambda *args: seen.append(args) or {"ok": True, "data": {}})
    server = m.create_server("/config")
    result = call(server, "afxx_verify", {"action": "submit", "issue_id": "F152"})
    assert not result.isError
    assert seen[0][1][-2:] == ["--issue-id", "F152"]
    assert "workflow_id" not in result.structuredContent["data"]
    assert "--job-id" not in seen[0][1]
    assert seen[0][3] != "repair"
    result = call(server, "afxx_run", {"command": "verify submit", "workflow_id": "repair", "arguments": ["--issue-id", "F152", "--workflow-id", "other"]})
    assert result.structuredContent["error"]["code"] == "INVALID_ARGUMENT"
    assert len(seen) == 1


def test_grouped_local_and_remote_paths_and_query(cfg, monkeypatch, tmp_path):
    import json
    import shutil
    import subprocess
    from pathlib import Path
    cfg["remote"]["state_dir"] = str(tmp_path / "remote")
    first = deploy_runs.submit(cfg, {"command": "deploy"}, "repair", True)
    second = deploy_runs.submit(cfg, {"command": "deploy"}, "repair", True)
    replay = replay_runs.submit(cfg, {"command": "replay", "seeds": ["ABC"], "backends": ["cpu"]}, "repair", True)
    assert first["remote"].endswith("/repair/deploy/run-1")
    assert second["remote"].endswith("/repair/deploy/run-2")
    assert replay["remote"].endswith("/repair/replay/run-1")
    for data in (first, second, replay):
        remote = Path(data["remote"])
        local = Path(data["local"])
        assert local.relative_to(cfg["local"]["state_dir"]) == remote.relative_to(cfg["remote"]["state_dir"])
        execution = common.execution_id(local)
        assert common.local_job(cfg, execution) == local
        assert not (Path(cfg["local"]["state_dir"]) / execution).exists()
        shutil.copytree(data["local"], remote)
        identity = common.execution_id(remote)
        assert identity != "run-1" and identity != "run-2"
        common.phase(remote, "test")
        assert common.read(remote/"status.json")["job"] == identity
        common.write(remote/"status.json", {"job": identity, "state": "success"})
    monkeypatch.setattr(jobs, "remote", lambda c, argv: json.loads(subprocess.check_output([sys.executable, *argv[1:]], text=True)))
    assert jobs.query_job(cfg, first["job"])["job"] == first["job"]
    assert jobs.query_status(cfg, second["job"])["job_id"] == second["job"]
    # History resolves the saved execution path, not a guessed state_dir/UUID.
    run_groups.update(cfg, "repair", 1, "deploy", dry_run=False)
    assert deploy_runs.status(cfg, "repair", 1)["state"] == "success"


def test_remote_path_collision_is_rejected_before_upload(cfg, monkeypatch, tmp_path):
    import json
    import subprocess
    from pathlib import Path
    cfg["remote"]["state_dir"] = str(tmp_path/"remote")
    path = Path(cfg["remote"]["state_dir"])/"repair"/"deploy"/"run-1"
    common.write(path/"request.json", {"execution_id": "other"})
    monkeypatch.setattr(jobs, "remote", lambda c, argv: json.loads(subprocess.check_output([sys.executable, *argv[1:]], text=True)))
    original_run = common.run
    def run(argv, **kwargs):
        assert argv[0] != "npursync", "must not overwrite existing remote run"
        return original_run(argv, **kwargs)
    monkeypatch.setattr(common, "run", run)
    with pytest.raises(common.WorkflowError) as caught:
        deploy_runs.submit(cfg, {"command": "deploy"}, "repair")
    assert caught.value.code == "REMOTE_PATH_CONFLICT"
    assert common.read(path/"request.json")["execution_id"] == "other"


@pytest.mark.parametrize("group,run", [("../escape", 1), ("repair", 0), ("repair", True)])
def test_grouped_path_rejects_invalid_components(group, run):
    with pytest.raises(common.WorkflowError):
        common.grouped_path({"command": "deploy", "workflow_id": group, "run": run}, "execution")


def test_show_compact_preserves_diagnostics_and_full_details(cfg, monkeypatch):
    import json
    entry = {'execution': 'internal', 'run': 1, 'dry_run': False}
    monkeypatch.setattr(run_groups, 'history_config', lambda c, *a: c)
    monkeypatch.setattr(run_groups, 'select', lambda *a: entry)
    raw = {'state': 'running', 'phase': 'build', 'log': '/remote/job.log',
           'result.json': {'package': '/pkg.run', 'package_sha256': 'abc',
                           'client_coordination': {'state': 'restored', 'before': {'huge': 'x'*10000}}},
           'environment.json': {'python': {'packages': {'large': 'x'*100000}},
                                'dependencies': {'passed': False, 'checks': [{'name': 'torch', 'passed': False, 'stdout': 'x'*10000}]},
                                'errors': [{'component': 'af', 'error': 'failure'*1000}]}}
    monkeypatch.setattr(jobs, 'query_job', lambda *a: raw)
    brief = deploy_runs.status(cfg, 'repair', 1)
    assert brief['phase'] == 'build' and brief['state'] == 'running'
    assert 'environment' not in brief and 'result' not in brief
    assert brief['package'] == '/pkg.run'
    assert brief['dependencies']['failed_checks'] == ['torch']
    assert brief['warnings'][0]['component'] == 'af'
    assert len(json.dumps(brief)) < 2000
    full = deploy_runs.status(cfg, 'repair', 1, full=True)
    assert full['environment'] == raw['environment.json']
    assert full['result'] == raw['result.json']
    assert 'python' in raw['environment.json']


def test_status_full_argument(monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['afxx','deploy','status','--workflow-id','repair','--full'])
    assert cli.parse_arguments().full is True


@pytest.mark.parametrize('kind', ['deploy', 'replay'])
@pytest.mark.parametrize('wait', [False, True])
def test_group_status_resolves_once_without_evidence(cfg, monkeypatch, kind, wait):
    monkeypatch.setattr(run_groups, "history_config", lambda c, *a: c)
    selections=[]
    def select(c, workflow_id, run, selected_kind):
        selections.append((workflow_id,run,selected_kind))
        return {'execution':'internal','run':3,'dry_run':False}
    monkeypatch.setattr(run_groups,'select',select)
    def query(c, execution, **kwargs):
        assert execution == 'internal'
        if wait:
            assert kwargs['download'] is False
        return {'job_id': execution, 'state':'success', 'phase':'done'}
    monkeypatch.setattr(jobs,'query_status',query)
    monkeypatch.setattr(jobs,'wait_status',query)
    monkeypatch.setattr(jobs,'localize_replay',lambda *a:pytest.fail('must not download'))
    result=run_groups.status(cfg,'repair',kind,wait=wait)
    assert selections == [('repair',None,kind)]
    assert result['workflow_id']=='repair' and result['run']==3
    assert result['task_type']==kind and result['state']=='success'
    assert 'job_id' not in result


def test_removed_global_group_status(cfg, monkeypatch):
    monkeypatch.setattr(jobs,'local_preflight',lambda *a:pytest.fail('must not connect'))
    monkeypatch.setattr(sys,'argv',['afxx','status','--workflow-id','repair','--type','deploy','--run','2'])
    with pytest.raises(common.WorkflowError):
        cli.main()


def test_local_directory_collision_preserves_files(cfg):
    from pathlib import Path
    path = Path(cfg["local"]["state_dir"]) / "repair/deploy/run-1"
    common.write(path / "request.json", {"existing": True})
    with pytest.raises(common.WorkflowError) as caught:
        deploy_runs.submit(cfg, {"command": "deploy"}, "repair", True)
    assert caught.value.code == "REQUEST_CONFLICT"
    assert common.read(path / "request.json") == {"existing": True}


def test_old_submission_retains_local_flat_path(cfg):
    from pathlib import Path
    state = Path(cfg["local"]["state_dir"])
    common.write(state / "requests" / (common.digest("old") + ".json"),
                 {"remote_relative": "repair/deploy/run-1"})
    assert common.local_job(cfg, "old") == state / "old"
    assert str(common.remote_job(cfg, "old")).endswith("/repair/deploy/run-1")


def test_grouped_status_cleans_local_snapshot(cfg):
    from pathlib import Path
    data = deploy_runs.submit(cfg, {"command": "deploy"}, "repair", True)
    local = Path(data["local"])
    assert (local / "snapshot").is_dir()
    jobs.cleanup_after_status(cfg, data["job"], {"state": "success"})
    assert not (local / "snapshot").exists()
    assert (local / "request.json").is_file()


@pytest.mark.parametrize("name", ["requests", "issues", "verification", "deploy-groups", "replay-groups", "mcp-operations"])
def test_group_cannot_use_shared_state_directory(name):
    with pytest.raises(common.WorkflowError):
        common.grouped_path({"command": "deploy", "workflow_id": name, "run": 1}, "execution")


def test_deploy_status_uses_compact_group_query(cfg, monkeypatch):
    monkeypatch.setattr(cli.workflow_config, "config", lambda *a: cfg)
    monkeypatch.setattr(jobs, "local_preflight", lambda *a: None)
    def status(c, workflow_id, run, full=False):
        assert (workflow_id, run, full) == ("repair", 2, False)
        return {"workflow_id": workflow_id, "run": run, "state": "running"}
    monkeypatch.setattr(deploy_runs, "status", status)
    monkeypatch.setattr(sys, "argv", ["afxx", "deploy", "status", "--workflow-id", "repair", "--run", "2"])
    assert cli.main()["state"] == "running"


def test_deploy_show_removed(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["afxx", "deploy", "show", "--workflow-id", "repair"])
    with pytest.raises(common.WorkflowError):
        cli.parse_arguments()


def test_automatic_timestamp_group_reservation(cfg, monkeypatch):
    from afxx import run_groups, common
    import re
    assert re.fullmatch(r'[0-9]{8}T[0-9]{12}Z', common.timestamp_id())
    stamps = iter(['20261203T120000000001Z', '20261203T120000000001Z', '20261203T120000000002Z'])
    monkeypatch.setattr(common, 'timestamp_id', lambda: next(stamps))
    first = run_groups.auto_workflow_id(cfg, 'deploy')
    second = run_groups.auto_workflow_id(cfg, 'deploy')
    assert first == 'DEPLOY-20261203T120000000001Z'
    assert second == 'DEPLOY-20261203T120000000002Z'
    assert run_groups.load(cfg, first, 'deploy')['runs'] == []


@pytest.mark.parametrize('kind', ['deploy', 'replay'])
def test_legacy_group_history_and_new_runs_share_identity(cfg, kind):
    submit = deploy_runs.submit if kind == 'deploy' else replay_runs.submit
    first = submit(cfg, {'command': kind, **({'seeds': ['ABC'], 'backends': ['cpu']} if kind == 'replay' else {})}, 'repair', True)
    path = run_groups._path(cfg, 'repair', kind)
    legacy = common.read(path)
    legacy['request_id'] = legacy.pop('workflow_id')
    common.write(path, legacy)
    second = submit(cfg, {'command': kind, **({'seeds': ['ABC'], 'backends': ['cpu']} if kind == 'replay' else {})}, 'repair', True)
    assert (first['run'], second['run'], second['workflow_id']) == (1, 2, 'repair')
    assert run_groups.select(cfg, 'repair', 1, kind)['run'] == 1
    assert 'request_id' not in run_groups.load(cfg, 'repair', kind)
    assert common.grouped_path({'command': kind, 'request_id': 'repair', 'run': 1}, 'legacy-job') == f'repair/{kind}/run-1'
