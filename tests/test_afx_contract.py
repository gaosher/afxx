"""Opt-in contracts against an AFX checkout, with disposable local databases."""

from afxx import common as workflow_common

import os
from pathlib import Path
import subprocess
import sys

import pytest
from test_platform_adapter import PACKAGE
from afxx.afx import replay as d
from afxx.afx import platform as p


@pytest.fixture
def afx(monkeypatch, request):
    source = os.environ.get("AFX_SOURCE")
    if not source:
        if request.config.getoption("--require-afx-contracts"):
            pytest.fail("release validation requires AFX_SOURCE pointing to an AFX checkout")
        pytest.skip("set AFX_SOURCE to test against the current AFX implementation")
    source = str(Path(source).resolve())
    assert Path(source, "autofusex").is_dir()
    monkeypatch.syspath_prepend(source)
    monkeypatch.setenv(
        "PYTHONPATH", source + os.pathsep + os.environ.get("PYTHONPATH", "")
    )


@pytest.mark.parametrize("count", range(1, 9))
def test_real_seed_and_saved_result_cli(afx, tmp_path, count):
    from autofusex.workloads.fuzz.generation.sampling import SamplingConfig
    from autofusex.execution.storage import ResultRepository

    seed = SamplingConfig(dynamic_variants=max(2, count)).seed(42, dynamic=count != 1)

    def capture(argv):
        return subprocess.check_output(argv, text=True)

    normalized = d.normalized_seeds(
        capture(d.seed_command(sys.executable, [seed.short]))
    )
    assert normalized == [[str(seed), count]]
    repo = ResultRepository(tmp_path / "results.sqlite")
    for backend in ("cpu", "af-mlir"):
        repo.save(
            dict(
                seed=str(seed),
                workload_id="a" * 64,
                oracle_id="cpu/1",
                backend=backend,
                status="ok",
                shape_results=[
                    dict(
                        shape_index=i,
                        correctness="not_checked" if backend == "cpu" else "pass",
                        performance="not_requested",
                    )
                    for i in range(count)
                ],
            )
        )
    from afxx.afx.fuzz_replay import read_attempt
    attempts = [read_attempt(repo.path, row["id"]) for row in repo.list()["items"]]
    expected = {(str(seed), backend): count for backend in ("cpu", "af-mlir")}
    assert d.summarize(attempts, normalized, expected=expected)["passed"]


def test_numbered_issue_workflow(afx, platform_cfg, candidate, monkeypatch, tmp_path):
    """Exercise the CLI through the v3 service with a temporary platform database."""
    import json
    import afxx.cli
    from afxx import jobs
    from autofusex.server import auth, issues, regression, retests, queries
    from autofusex.server.ingest import Ingestor
    from autofusex.server.store import Store

    store = Store(tmp_path / "numbered-platform")
    auth.add_user(store, "dev", "developer")

    def principal():
        return auth.authenticate(
            store, "Bearer " + auth.issue_token(store, "dev")
        )

    upload = {
        "request_key": "seed-issue",
        "client": {"machine_id": "npu", "npu_arch": "910b"},
        "run": {"run_uuid": "run-0001", "kind": "fuzz"},
        "items": [
            {
                "exec_uuid": "exec-0001",
                "case": {
                    "case_key": "E" + "0" * 25 + "1",
                    "case_source": "nnsmith",
                    "is_dynamic": False,
                    "shape_count": 1,
                    "node_count": 6,
                    "op_types": ["add"],
                    "dtypes": ["float16"],
                    "max_numel": 4096,
                },
                "backend": "af-mlir",
                "npu_arch": "910b",
                "env": {"cann": "9.3"},
                "function_status": "compile_fail",
                "fail_stage": "schedule",
                "log_summary": "schedule failed",
                "log": "schedule failed: test execution log",
                "created_at": 1000,
                "e2e_ns": 10,
            }
        ],
    }
    result = Ingestor(store).upload(
        principal(), upload, json.dumps(upload).encode()
    )
    assert result["results"][0]["status"] == "accepted", result["results"]
    number = issues.list_issues(store)["issues"][0]["issue_id"]
    agent = principal()
    verify_keys = []
    summary_keys = []

    def api(c, method, path, body=None, **opts):
        if method == "GET":
            if path == f"/api/issues/{number}":
                return issues.issue_detail(store, number)
            if path == f"/api/issues/{number}/rounds/1/tasks":
                return retests.round_tasks(store, number, 1)
            if path == f"/api/regression/preview?issue_id={number}":
                return regression.preview(store, number)
            assert path == "/api/executions/exec-0001"
            return queries.execution_detail(store, "exec-0001")
        assert method == "POST"
        if path == "/api/issues/claim":
            assert body["issue_id"] == number
            return issues.claim(store, agent, dict(body))
        if path == f"/api/issues/{number}/renew":
            return issues.renew(store, agent, number, dict(body))
        if path == f"/api/issues/{number}/knowledge":
            assert not opts.get("remote")
            summary_keys.append(body["request_key"])
            value = issues.submit_knowledge(store, agent, number, dict(body))
            if len(summary_keys) == 1:
                raise workflow_common.WorkflowError("PLATFORM_UNAVAILABLE", "summary response lost")
            return value
        assert path == f"/api/issues/{number}/verify" and opts["remote"]
        verify_keys.append(body["request_key"])
        value = issues.verify(store, agent, number, dict(body))
        if len(verify_keys) == 1:
            raise workflow_common.WorkflowError("PLATFORM_UNAVAILABLE", "response lost")
        return value

    monkeypatch.setattr(p, "call", api)
    monkeypatch.setattr(afxx.cli.workflow_config, "config", lambda *args: platform_cfg)

    def cli(command, *args):
        monkeypatch.setattr(
            sys, "argv", ["afxx", *command.split(), *([] if command == "deploy" else ["--issue-id", number]), *args]
        )
        return afxx.cli.main()

    first = cli("issue claim")
    assert (
        cli("issue claim", "--request-key", first["request_key"])["lease_id"]
        == first["lease_id"]
    )
    assert cli("issue preview")["seeds"] == ["E" + "0" * 25 + "1"]
    assert (
        cli("issue preview", "--full")["snapshot"]["cases"][0]["exec_uuid"]
        == "exec-0001"
    )
    assert cli("issue renew")["issue_id"] == number
    monkeypatch.setattr(jobs, "local_preflight", lambda *args: None)
    monkeypatch.setattr(jobs, "submit", lambda c, request, *args: request)
    request = cli("deploy", "--detach")
    assert "issue" not in request
    workflow_common.write(candidate / "request.json", request)

    def remote(c, argv):
        value = p.verify(c, candidate, json.loads(argv[-1]))
        return {"state": "success", "verification": value}

    monkeypatch.setattr(jobs, "remote", remote)
    with pytest.raises(workflow_common.WorkflowError, match="response lost"):
        cli("verify submit", "--job-id", "a" * 32)
    submitted = cli("verify submit", "--job-id", "a" * 32)
    assert submitted["round_no"] == 1 and submitted["response"]["tasks"] == 1
    assert cli("verify submit", "--job-id", "a" * 32) == submitted
    assert len(verify_keys) == 2 and verify_keys[0] == verify_keys[1]

    pending = cli("verify status", "--round-no", "1")
    assert pending["terminal"] is False and pending["verification"]["kind"] == "verify"

    assert cli("issue detail")["issue_id"] == number
    tasks = cli("verify status", "--round-no", "1")["verification"]
    assert len(tasks["tasks"]) == 1 and tasks["tasks"][0]["case_key"] == "E" + "0" * 25 + "1"
    monkeypatch.setattr(sys, "argv", ["afxx", "case", "execution", "--exec-uuid", "exec-0001"])
    execution = afxx.cli.main()
    assert "log" not in execution and execution["log_available"]
    monkeypatch.setattr(sys, "argv", ["afxx", "case", "execution", "--exec-uuid", "exec-0001", "--full"])
    execution = afxx.cli.main()
    assert execution["log"] == "schedule failed: test execution log"
    assert execution["log_truncated"] is False

    # Complete this fixture's verification without regression candidates, then publish via the real service.
    with store.write() as conn:
        conn.execute("UPDATE retest_tasks SET status='done', result='pass' WHERE issue_id=?", (number,))
        retests._maybe_finish(conn, number, 1)
    assert issues.issue_detail(store, number)["status"] == "summarizing"
    summary = tmp_path / "summary.yaml"
    import yaml
    from test_platform_summary import filled_summary
    summary_fields = filled_summary(number)
    summary.write_text(yaml.safe_dump(summary_fields, allow_unicode=True, sort_keys=False))
    with pytest.raises(workflow_common.WorkflowError, match="summary response lost"):
        cli("issue submit-summary", "--summary-file", str(summary), "--request-key", "summary-1")
    assert issues.issue_detail(store, number)["status"] == "resolved"
    published = cli("issue submit-summary", "--summary-file", str(summary), "--request-key", "summary-1")
    assert published["status"] == "resolved" and published["knowledge_id"].startswith("K")
    assert cli("issue submit-summary", "--summary-file", str(summary), "--request-key", "summary-1") == published
    assert summary_keys == ["summary-1", "summary-1"]
    from autofusex.server import knowledge
    with store.connect() as conn:
        saved = knowledge.get(conn, published["knowledge_id"])
    assert saved["body_md"] == summary_fields["body_md"]
    assert saved["evidence"]["fix_ref"] == summary_fields["fix_ref"]




@pytest.mark.parametrize("backends", [["cpu"], ["af-legacy"], ["af-mlir", "af-legacy"]])
def test_batch_replay_command_contract(afx, tmp_path, backends):
    from autofusex.client.modern_cli import parser
    from afxx.afx.fuzz_replay import command
    argv = command(sys.executable, ["seed1", "seed2"], dump=True, backends=backends,
                   database=tmp_path/'results.sqlite', no_upload=True)
    args = parser().parse_args(argv[3:])
    assert args.seeds == ["seed1", "seed2"]
    assert args.backends == backends
    assert args.no_upload and args.dump and not args.wait
    assert args.database == str(tmp_path/'results.sqlite')
    waiting = parser().parse_args(['replay','--request-id','request','--wait','--timeout','60'])
    assert waiting.request_id == 'request' and waiting.wait


def test_managed_client_facade_contract(afx, tmp_path, monkeypatch, capsys):
    import urllib.request

    def unexpected_network(*args, **kwargs):
        pytest.fail("managed client contract must not access the network")

    monkeypatch.setattr(urllib.request, "urlopen", unexpected_network)
    from autofusex.client import modern_cli
    from afxx.afx.launcher import MANAGED_START
    import json
    home = tmp_path / "client"
    home.mkdir()
    token = tmp_path / "token"
    token.write_text("test-secret")
    from autofusex.client import cli as management_cli
    def daemon_main(argv, **kwargs):
        print(json.dumps({"ok": True, "data": modern_cli._legacy(argv)}))
        return 0
    monkeypatch.setattr(management_cli, "main", daemon_main)
    # Intercept the public facade: internal run/_run routing differs between
    # AFX versions. Keep real init and argument parsing, without starting clients.
    original = modern_cli.main
    calls = []
    def run(argv):
        args = modern_cli.parser().parse_args(argv)
        calls.append(args.command)
        if args.command == "init":
            return original(argv)
        data = ({"state": "preparing", "run_id": "r"} if args.command == "start"
                else {"runs": [{"id": "r", "state": "running"}]})
        print(json.dumps({"ok": True, "data": data}))
        return 0
    monkeypatch.setattr(modern_cli, "main", run)
    monkeypatch.setattr(modern_cli, "_legacy", lambda argv: {"runs": [{"id": "r", "state": "running"}]})
    request = dict(home=str(home), token_file=str(token), endpoint="https://example.test", devices=["npu:0"], daemon_only=False)
    monkeypatch.setattr(sys, "argv", ["adapter", json.dumps(request)])
    for _ in range(2):
        exec(compile(MANAGED_START, "managed_adapter", "exec"), {"__name__": "__main__"})
        output = capsys.readouterr().out
        assert "status" in json.loads(output), output
        assert json.loads(output)["status"]["runs"][0]["state"] == "running"
        assert "test-secret" not in output
    assert calls.count("init") == 1
    assert json.loads((home / "client.json").read_text())["platform"]["retest"] is True

    # Existing AFX configuration remains authoritative when workflow settings differ.
    before = len(calls)
    saved = (home / "client.json").read_text()
    request["devices"] = ["npu:1"]
    monkeypatch.setattr(sys, "argv", ["adapter", json.dumps(request)])
    exec(compile(MANAGED_START, "managed_adapter", "exec"), {"__name__": "__main__"})
    assert json.loads(capsys.readouterr().out)["state"] == "running"
    assert len(calls) == before + 1
    assert (home / "client.json").read_text() == saved
    request["devices"] = ["npu:0"]
    monkeypatch.setattr(sys, "argv", ["adapter", json.dumps(request)])
    def failed_run(argv):
        args = modern_cli.parser().parse_args(argv)
        data = ({"state": "preparing", "run_id": "r"} if args.command == "start"
                else {"runs": [{"id": "r", "state": "failed"}]})
        print(json.dumps({"ok": True, "data": data}))
        return 0
    monkeypatch.setattr(modern_cli, "main", failed_run)
    monkeypatch.setattr(modern_cli, "_legacy", lambda argv: {"runs": [{"id": "r", "state": "failed"}]})
    exec(compile(MANAGED_START, "managed_adapter", "exec"), {"__name__": "__main__"})
    assert json.loads(capsys.readouterr().out)["error"] == "PLATFORM_CLIENT_START_FAILED"


def test_batch_private_retest_receipt_contract(afx, tmp_path):
    import json
    from autofusex.client.daemon import Manager
    from autofusex.client.modern_cli import _default_task
    from autofusex.client.replay import submit, status
    from autofusex.execution.scheduling.budgets import Budget, write_policy
    from autofusex.workloads.fuzz.scheduling.ledger import TaskLedger
    from autofusex.workloads.fuzz.generation.sampling import SamplingConfig
    from afxx.afx.fuzz_replay import validate_receipt
    manager = Manager(tmp_path)
    try:
        (tmp_path/'task.json').write_text(json.dumps(_default_task()))
        (tmp_path/'client.json').write_text(json.dumps({'mode':'local'}))
        (tmp_path/'retest/shared').mkdir(parents=True)
        write_policy(TaskLedger(tmp_path/'retest/shared/tasks.sqlite'), Budget(cpu_workers=1,compile_threads=1))
        seeds = [str(SamplingConfig().seed(i)) for i in (3,4)]
        receipt = submit(manager.store,seeds,backends=['cpu'],database=str(tmp_path/'private/results.sqlite'),
                         no_upload=True,dump=True)
        validate_receipt(receipt,[(s,'cpu') for s in seeds])
        assert receipt['queue']==str(tmp_path/'retest/shared/tasks.sqlite')
        assert receipt['database']==str(tmp_path/'private/results.sqlite') and receipt['no_upload']
        assert len(receipt['debug_directories'])==1
        assert status(tmp_path,receipt['request_id'])==receipt
        assert manager.processes == {}
    finally:
        manager.pool.shutdown()


def test_busy_daemon_error_contract(afx, tmp_path, monkeypatch):
    from autofusex.client import cli as afx_cli
    from autofusex.client.daemon import Manager
    from afxx.afx.managed_client import public_command, ClientError
    from types import SimpleNamespace
    def request(home, payload):
        assert payload == {'action': 'shutdown'}
        try:
            Manager.dispatch(SimpleNamespace(active=True, processes={}), payload)
        except Exception as exc:
            # Match daemon Handler's envelope and IPC request's ValueError wrapper.
            raise ValueError(type(exc).__name__ + ': ' + str(exc)) from None
    monkeypatch.setattr(afx_cli, 'request', request)
    with pytest.raises(ClientError) as error:
        public_command(['daemon', 'stop', '--data-dir', str(tmp_path)])
    assert error.value.code == 'ValueError'
    assert str(error.value) == 'ValueError: finish active operations and tasks before stopping daemon'


def test_default_client_start_uses_public_daemon_route(afx, tmp_path, monkeypatch, capsys):
    import json
    from autofusex.client import modern_cli, cli as management_cli
    from afxx.afx import managed_client
    home = tmp_path / "client"
    token = tmp_path / "token"; token.write_text("test-token")
    home.mkdir()
    monkeypatch.setattr(managed_client, 'selected_client', lambda: None)
    original = modern_cli.run
    calls = []
    def run(argv):
        calls.append(argv)
        assert argv[2] == 'init', 'default startup must not start a session'
        return original(argv)
    monkeypatch.setattr(modern_cli, 'run', run)
    daemon_calls = []
    def daemon(argv, **kwargs):
        daemon_calls.append(argv)
        print(json.dumps({'ok': True, 'data': {'pid': 123, 'runs': []}}))
        return 0
    monkeypatch.setattr(management_cli, 'main', daemon)
    settings = dict(home=str(home), token_file=str(token), endpoint='https://example.test')
    result = managed_client.execute(settings, modern_cli.run, managed_client.public_command)
    assert result['daemon_running'] and result['state'] == 'idle'
    assert any(argv[:2] == ['daemon', 'start'] for argv in daemon_calls)
    assert json.loads((home/'client.json').read_text())['platform']['retest'] is True


def test_replace_local_public_cli_preserves_client_state(afx, tmp_path):
    import json
    from autofusex.client.store import Store
    home = tmp_path / 'client'
    store = Store(home)
    retained = {'machine_id':'existing-client', 'fuzz_control':{'state':'running'},
                'retest_control':{'state':'stopped'}, 'upload_cursor':42}
    for key, value in retained.items():
        store.put(key, value)
    store.put('execution_facts', {'old': True})
    with store.connect() as db:
        db.execute("INSERT INTO environments VALUES ('local','local',?,'ready')",
                   (json.dumps({'python':'/old/python', 'env':{'PATH':'/old/bin', 'PYTHONPATH':'/old/cann'}}),))
    manifest = {'python':sys.executable, 'env':{'PATH':os.defpath}}
    path = tmp_path / 'environment.json'
    path.write_text(json.dumps(manifest))
    result = subprocess.run([sys.executable, '-m', 'afx', 'env', 'replace-local', str(path),
                             '--data-dir', str(home)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    selected = json.loads(result.stdout)['data']
    assert selected['python'] == manifest['python'] and selected['env'] == manifest['env']
    assert selected['revision']
    assert store.get('execution_facts') is None
    assert {key: store.get(key) for key in retained} == retained


def test_real_afx_dump_manifest_is_readable(afx, tmp_path):
    import json
    from autofusex.workloads.fuzz.generation.sampling import SamplingConfig
    from autofusex.workloads.fuzz.scheduling.debug import register_case
    home = tmp_path / 'client'
    job = tmp_path / 'job'
    job.mkdir()
    group = 'sample-20261204-153025'
    tasks = [dict(id='task', attempt_id='attempt', execution=json.dumps(dict(dump=True, dump_group=group, backend='af-mlir')))]
    seed = SamplingConfig().seed(42, dynamic=False)
    lease = register_case(home, tasks, str(seed), 'case')
    try:
        root = home / 'debug' / group
        path = root / seed.short / 'af-mlir' / 'attempt-attempt' / 'graph.mlir'
        path.parent.mkdir(parents=True)
        path.write_text('module {}')
        shared = root / seed.short / 'inputs' / 'case' / 'input.json'
        shared.parent.mkdir(parents=True)
        shared.write_text('{}')
        workflow_common.write(job / 'result.json', dict(client_home=str(home), debug_directories=[str(root)], results_dir=str(job)))
        data = d.associate_evidence(d.collect_evidence(job, job, True), [])
        row = next(row for row in data['files'] if row['path'] == str(path))
        assert row['associations'][0]['task_id'] == 'task'
        assert row['associations'][0]['attempt_id'] == 'attempt'
        from afxx.afx.replay import fetch_manifest
        assert fetch_manifest(job, str(path))['files'][0]['size_bytes'] == len('module {}')
        shared_row = next(row for row in data['files'] if row['path'] == str(shared))
        assert shared_row['association_state'] == 'referenced'
        assert shared_row['associations'][0]['task_id'] == 'task'
        assert shared_row['associations'][0]['attempt_id'] == 'attempt'
        assert shared_row['associations'][0]['seed'] == str(seed)
        assert fetch_manifest(job, str(shared))['files'][0]['size_bytes'] == 2
    finally:
        lease.close()


@pytest.mark.parametrize('scope', ['full', 'replay'])
def test_environment_replay_cli_probe_contract(afx, scope):
    from afxx.environment.runtime import dependency_checks
    checks = dict(dependency_checks('autofusex', scope))
    assert 'fuzz-cli' not in checks
    command = checks['replay-cli']
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert '--request-id' in result.stdout and '--no-upload' in result.stdout


def test_env_versions_identity_matches_latest_afx(afx, cfg, monkeypatch, tmp_path):
    """Exercise the real CLI and fingerprint policy; replace only hardware probes."""
    import contextlib
    import hashlib
    import io
    from autofusex.cli import main
    from autofusex.execution import environment
    from autofusex.client import backend_capabilities
    from afxx.environment import runtime

    observed = {'cann': '9.2 / rc', 'autofuse_binary': 'a' * 64, 'codegen_binary': 'b' * 64}
    monkeypatch.setattr(environment, 'collect', lambda *a: observed)
    monkeypatch.setattr(backend_capabilities, 'probe', lambda *a: False)
    home = tmp_path / 'uninitialized'
    def run(argv, **kwargs):
        assert argv[1:] == ['-m', 'afx', 'env', 'versions']
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(['env', 'versions', '--data-dir', str(home)])
        return subprocess.CompletedProcess(argv, code, output.getvalue(), '')
    monkeypatch.setattr(workflow_common, 'run', run)
    versions = runtime.backend_versions(cfg, {})
    first = runtime.af_identity(versions)
    assert first == {'version': '9.2___rc', 'sha256': hashlib.sha256(('a' * 64 + 'b' * 64).encode()).hexdigest()}
    assert versions['af-legacy'] == versions['af-mlir']
    observed['codegen_binary'] = 'c' * 64
    assert runtime.af_identity(runtime.backend_versions(cfg, {})) != first
    del observed['codegen_binary']
    assert runtime.backend_versions(cfg, {}) == {}
    assert not home.exists()
