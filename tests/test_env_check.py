"""Direct environment reports and short environment operation identities."""
import hashlib
import json
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest
from afxx import common, jobs, mcp_operations
from afxx.environment import runtime, snapshot


@pytest.mark.parametrize('passed', [True, False])
def test_report_does_not_write_task_files(monkeypatch, passed):
    monkeypatch.setattr(snapshot, 'capture', lambda c: {'errors': []})
    monkeypatch.setattr(runtime, 'environment', lambda c: {})
    monkeypatch.setattr(common, 'write', lambda *a: pytest.fail('no task files'))
    dependencies = {'passed': passed, 'checks': [{'name': 'torch', 'passed': passed}]}
    monkeypatch.setattr(common, 'capture', lambda *a, **kw: json.dumps(dependencies))
    if passed:
        report = snapshot.inspect_environment({'runtime': {'venv_dir': '/venv'}})
    else:
        with pytest.raises(common.WorkflowError) as error:
            snapshot.inspect_environment({'runtime': {'venv_dir': '/venv'}})
        report = error.value.data
    assert report['dependencies'] == dependencies
    assert 'workflow_id' not in report


def test_remote_adapter_returns_failure_and_cleans_code(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, 'local_preflight', lambda *a: None)
    c = {'connection': {'environment': 'test'}, 'runtime': {
        'venv_dir': str(tmp_path/'venv'), 'install_root': str(tmp_path/'missing')}}
    def capture(argv, **kwargs):
        remote = shlex.split(argv[2])
        remote[0] = sys.executable
        # Execute the actual packaged bootstrap locally, with an isolated temp root.
        import os
        env = dict(os.environ, TMPDIR=str(tmp_path))
        result = subprocess.run(remote, text=True, capture_output=True, env=env, stdin=kwargs["stdin"])
        assert result.returncode == 0, result.stderr
        assert not list(tmp_path.iterdir())
        return result.stdout
    monkeypatch.setattr(common, 'capture', capture)
    with pytest.raises(common.WorkflowError) as error:
        jobs.environment_check(c)
    assert error.value.code == 'ENV_CHECK_FAILED'
    assert error.value.data['errors']


def test_mcp_check_has_no_operation_receipt(monkeypatch):
    from test_mcp_tools import call
    from afxx import mcp_server
    monkeypatch.setattr(mcp_operations, 'submit', lambda *a: pytest.fail('no operation'))
    async def invoke(args):
        assert args == ['env', 'check', '--config', '/config']
        return 0, json.dumps({'ok': True, 'data': {'state': 'success'}, 'error': None})
    monkeypatch.setattr(mcp_server, 'invoke', invoke)
    result = call(mcp_server.create_server('/config'), 'afxx_run', {'command': 'env check'})
    assert result.structuredContent['data'] == {'state': 'success'}


def test_short_id_skips_local_and_remote_collisions(tmp_path, monkeypatch):
    state = tmp_path/'state'
    keys = iter(['a'*12, 'b'*12, 'c'*12])
    monkeypatch.setattr(common, 'timestamp_id', lambda: next(keys))
    common.write(state/'requests'/(common.digest('ENV-INIT-'+'a'*12)+'.json'), {})
    observed = []
    def query(c, argv):
        key = __import__('pathlib').Path(argv[-1]).name
        observed.append(key)
        return {'state': 'success' if key.endswith('b'*12) else 'not_found'}
    monkeypatch.setattr(jobs, 'remote', query)
    monkeypatch.setattr(jobs, 'submit', lambda c,r,key,d: key)
    assert jobs.submit_environment({'local': {'state_dir': str(state)}, 'remote': {'state_dir': '/remote'}}, {'command': 'init'}, False) == 'ENV-INIT-'+'c'*12
    assert observed == ['ENV-INIT-'+'b'*12, 'ENV-INIT-'+'c'*12]


def test_mcp_short_id_collision(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_operations, 'root', lambda: tmp_path)
    monkeypatch.setattr(mcp_operations, '_CHILDREN', [])
    keys = iter(['a'*12, 'b'*12])
    monkeypatch.setattr(common, 'timestamp_id', lambda: next(keys))
    (tmp_path/hashlib.sha256(('ENV-UPDATE-'+'a'*12).encode()).hexdigest()).mkdir()
    monkeypatch.setattr(mcp_operations, 'write', lambda p,v: p.write_text(json.dumps(v)))
    monkeypatch.setattr(mcp_operations.subprocess, 'Popen', lambda *a, **kw: SimpleNamespace(pid=1))
    monkeypatch.setattr(mcp_operations, 'status', lambda key: key)
    assert mcp_operations.submit('env update', [], None, None) == 'ENV-UPDATE-'+'b'*12


@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("full", [False, True])
def test_cli_check_result_view(monkeypatch, failed, full):
    from afxx import cli
    import copy
    report = {"state": "failed" if failed else "success", "captured_at": "now",
              "connection": {"environment": "test"}, "python": {"packages": {"large": {"version": "1", "location": "/venv/site-packages", "source": {"url": "file:///old.whl"}}}},
              "runtime": {"venv_dir": "/venv"}, "cann": {"path": "/cann"}, "af": {"hash": "abc"},
              "errors": [], "dependencies": {"passed": not failed, "checks": [
                  {"name": "pip", "passed": True, "stdout": "success details"},
                  {"name": "torch", "passed": not failed, "stderr": "failure details" if failed else ""}]}}
    original = copy.deepcopy(report)
    monkeypatch.setattr(sys, "argv", ["afxx", "env", "check"] + (["--full"] if full else []))
    monkeypatch.setattr(cli.workflow_config, "config", lambda *a: {})
    def check(c):
        if failed:
            raise common.WorkflowError("ENV_CHECK_FAILED", "torch unavailable", report)
        return report
    monkeypatch.setattr(jobs, "environment_check", check)
    if failed:
        with pytest.raises(common.WorkflowError) as error:
            cli.main()
        assert error.value.code == "ENV_CHECK_FAILED"
        assert str(error.value) == "torch unavailable"
        result = error.value.data
    else:
        result = cli.main()
    if full:
        assert {k: v for k, v in result.items() if k != "python"} == {k: v for k, v in original.items() if k != "python"}
        assert result["python"]["packages"] == {"large": {"version": "1", "location": "location_1"}}
        assert result["python"]["locations"] == {"location_1": "/venv/site-packages"}
    else:
        assert "python" not in result and "runtime" not in result
        assert result["dependencies"]["check_count"] == 2
        assert result["dependencies"]["failed_count"] == int(failed)
        assert "checks" not in result["dependencies"]
        if failed:
            assert result["dependencies"]["failed_checks"] == [report["dependencies"]["checks"][1]]
    assert report == original


def test_check_collection_errors_not_hidden():
    from afxx.query_views import environment_check
    report = {"state": "success", "errors": [{"component": "af", "error": "probe failed"}],
              "dependencies": {"passed": True, "checks": []}}
    result = environment_check(report)
    assert result["collection_error_count"] == 1
    assert result["errors"] == report["errors"]
    assert environment_check(None) is None


def test_mcp_check_full_returns_directly(monkeypatch):
    from test_mcp_tools import call
    from afxx import mcp_server
    monkeypatch.setattr(mcp_operations, 'submit', lambda *a: pytest.fail('no operation'))
    async def invoke(args):
        assert args == ['env', 'check', '--config', '/config', '--full']
        return 0, json.dumps({'ok': True, 'data': {'state': 'success', 'python': {}}, 'error': None})
    monkeypatch.setattr(mcp_server, 'invoke', invoke)
    result = call(mcp_server.create_server('/config'), 'afxx_run', {'command': 'env check', 'arguments': ['--full']})
    assert 'python' in result.structuredContent['data']


def test_update_grouped_paths_keep_legacy_records(cfg):
    from afxx import common
    from pathlib import Path
    cfg['remote']['workspace'] = str(Path(cfg['remote']['state_dir']).parent)
    identity = 'ENV-UPDATE-AFX-012345abcdef'
    relative = common.grouped_path({'command': 'update'}, identity)
    assert relative == 'ENV-UPDATE/AFX-012345abcdef'
    record = Path(cfg['local']['state_dir']) / 'requests' / (common.digest(identity) + '.json')
    common.write(record, {'local_relative': relative, 'remote_relative': relative, 'remote_base': 'workspace'})
    assert common.local_job(cfg, identity) == Path(cfg['local']['state_dir']) / relative
    assert common.remote_job(cfg, identity) == Path(cfg['remote']['workspace']) / relative
    common.write(record, {'remote_relative': identity})
    assert common.remote_job(cfg, identity) == Path(cfg['remote']['state_dir']) / identity
    assert common.local_job(cfg, identity) == Path(cfg['local']['state_dir']) / identity


def test_python_inventory_deduplicates_paths_without_mutating_snapshot():
    from copy import deepcopy
    from afxx.query_views import environment_check
    report = {'python': {'version': '3.11', 'executable': '/venv/bin/python', 'prefix': '/venv', 'packages': {
        'torch': {'version': '2', 'location': '/venv/site-packages', 'source': {'url': 'file:///tmp/old.whl'}},
        'torch_npu': {'version': '2.1', 'location': '/venv/site-packages'},
        'opc': {'version': '1', 'location': '/cann/site-packages'},
        'unknown': {'version': '0'},
    }}, 'af': {'sha256': 'keep'}, 'errors': []}
    original = deepcopy(report)
    result = environment_check(report, full=True)
    python = result['python']
    assert python['package_count'] == 4
    assert len(python['locations']) == 2
    assert python['packages']['torch']['location'] == python['packages']['torch_npu']['location']
    assert python['locations'][python['packages']['opc']['location']] == '/cann/site-packages'
    assert python['packages']['unknown']['location'] is None
    assert all(set(value) == {'version', 'location'} for value in python['packages'].values())
    assert result['af'] == original['af'] and report == original


@pytest.mark.parametrize('failed', [False, True])
@pytest.mark.parametrize('full', [False, True])
def test_cli_package_lookup_retains_provenance_and_health_error(monkeypatch, failed, full):
    from afxx import cli
    package = {'version': '2', 'location': '/venv/site-packages', 'source': {
        'url': 'file:///historical.whl', 'archive_info': {'hashes': {'sha256': 'abc'}}}}
    report = {'state': 'failed' if failed else 'success', 'python': {'packages': {'torch_npu': package, 'other': {'version': '1'}}},
              'errors': [], 'af': {'sha256': 'keep'}, 'dependencies': {'passed': not failed, 'checks': []}}
    monkeypatch.setattr(cli.workflow_config, 'config', lambda *a: {})
    def check(c):
        if failed: raise common.WorkflowError('ENV_CHECK_FAILED', 'dependency error', report)
        return report
    monkeypatch.setattr(jobs, 'environment_check', check)
    monkeypatch.setattr(sys, 'argv', ['afxx', 'env', 'check', '--package', 'Torch-NPU'] + (['--full'] if full else []))
    if failed:
        with pytest.raises(common.WorkflowError) as error: cli.main()
        assert error.value.code == 'ENV_CHECK_FAILED'
        result = error.value.data
    else:
        result = cli.main()
    assert result['python']['packages'] == {'torch_npu': package}
    assert result['python']['package_found'] is True
    assert ('af' in result) == full


def test_python_empty_missing_and_unavailable():
    from afxx.query_views import environment_check
    assert environment_check({'python': {'packages': {}}}, full=True)['python'] == {
        'package_count': 0, 'locations': {}, 'packages': {}}
    result = environment_check({'python': {'packages': {}}}, package='absent')['python']
    assert result['packages'] == {} and result['package_found'] is False
    unavailable = {'errors': [{'component': 'python', 'error': 'unavailable'}]}
    result = environment_check(unavailable, package='torch')
    assert 'python' not in result and result['errors'] == unavailable['errors']


def test_mcp_check_package_routes_directly(monkeypatch):
    from test_mcp_tools import call
    from afxx import mcp_server
    monkeypatch.setattr(mcp_operations, 'submit', lambda *a: pytest.fail('no operation'))
    async def invoke(args):
        assert args == ['env', 'check', '--config', '/config', '--package', 'torch-npu']
        return 0, json.dumps({'ok': True, 'data': {'python': {'package_found': True}}, 'error': None})
    monkeypatch.setattr(mcp_server, 'invoke', invoke)
    result = call(mcp_server.create_server('/config'), 'afxx_run', {'command': 'env check', 'arguments': ['--package', 'torch-npu']})
    assert result.structuredContent['data']['python']['package_found'] is True
