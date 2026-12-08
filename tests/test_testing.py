"""Test workflow contracts without an NPU or installing packages."""
import json
import os
import sys
from pathlib import Path

import pytest

from afxx import cli, common, jobs, run_groups, test_runs, testing
from afxx.environment import runtime


@pytest.mark.parametrize('suite,flag', [('all', []), ('ut', ['-u']), ('st', ['-s'])])
@pytest.mark.parametrize('configured', [None, 5])
def test_script_receives_environment_jobs_and_suite(cfg, tmp_path, monkeypatch, suite, flag, configured):
    directory = Path(cfg['remote']['source_dir'])
    script = directory / 'scripts/test/run_autofuse_test.sh'
    script.parent.mkdir(parents=True)
    script.write_text('''#!/bin/bash
set -e
"$TEST_PYTHON" -c 'import os,sys,json; json.dump({"args":sys.argv[1:],"env":dict(os.environ)},open("observed.json","w"))' "$@"
''')
    job = tmp_path / 'job'; job.mkdir()
    cfg['build']['jobs'] = configured
    cfg['build']['gcc_bin_dir'] = '/opt/gcc/bin'
    monkeypatch.setattr(common, 'capture', lambda *a, **kw: json.dumps(dict(os.environ)))
    env = runtime.environment(cfg)
    env['TEST_PYTHON'] = sys.executable
    monkeypatch.setattr(runtime, 'environment', lambda c: env)
    monkeypatch.setattr(runtime, 'venv_preflight', lambda *a: None)
    monkeypatch.setattr(testing.execution, 'record_environment', lambda *a: None)
    monkeypatch.setattr(testing.source, 'sync_source', lambda *a: (directory, {'base_commit': 'base', 'sha256': 'snapshot'}))
    def detect():
        assert configured is None
        return {'jobs': 17, 'warnings': []}
    monkeypatch.setattr(testing.build_resources, 'detect', detect)
    testing.execute(cfg, job, {'module': 'mlir', 'suite': suite})
    observed = json.loads((directory / 'observed.json').read_text())
    assert observed['args'] == ['-m', 'mlir', '-j', str(configured or 17), *flag]
    for name, expected in {'CC': '/opt/gcc/bin/gcc', 'CXX': '/opt/gcc/bin/g++',
                           'LLD_BIN': cfg['build']['lld_bin'], 'LLVM_BUILD_DIR': cfg['build']['llvm_build_dir'],
                           'ASCEND_HOME_PATH': str(Path(cfg['runtime']['install_root']) / 'cann')}.items():
        assert observed['env'][name] == expected
    report = common.read(job / 'result.json')
    assert report['passed'] is True and report['source']['snapshot_sha256'] == 'snapshot'
    assert not runtime.registry(cfg).with_suffix('.json').exists()
    script.write_text('exit 7\n')
    with pytest.raises(common.WorkflowError) as error:
        testing.execute(cfg, job, {'module': 'mlir', 'suite': suite})
    assert error.value.code == 'TEST_FAILED'
    assert common.read(job / 'result.json')['passed'] is False


def test_missing_script_and_invalid_options(cfg, tmp_path, monkeypatch):
    directory = Path(cfg['remote']['source_dir']); directory.mkdir()
    job = tmp_path / 'job'; job.mkdir()
    monkeypatch.setattr(runtime, 'environment', lambda c: {})
    monkeypatch.setattr(runtime, 'venv_preflight', lambda *a: None)
    monkeypatch.setattr(testing.execution, 'record_environment', lambda *a: None)
    monkeypatch.setattr(testing.source, 'sync_source', lambda *a: (directory, {}))
    for request, code in [({'module': 'mlir', 'suite': 'all'}, 'TEST_SCRIPT_MISSING'),
                          ({'module': 'other', 'suite': 'all'}, 'INVALID_ARGUMENT')]:
        with pytest.raises(common.WorkflowError) as error:
            testing.execute(cfg, job, request)
        assert error.value.code == code


def test_cli_snapshot_and_group_history(cfg, monkeypatch):
    monkeypatch.setattr(cli.workflow_config, 'config', lambda *a: cfg)
    monkeypatch.setattr(jobs, 'local_preflight', lambda *a: None)
    monkeypatch.setattr(sys, 'argv', ['afxx', 'test', '--workflow-id', 'repair', '--suite', 'ut', '--dry-run'])
    result = cli.main()
    local = Path(result['local'])
    assert result['run'] == 1 and result['remote'].endswith('/repair/test/run-1')
    assert (local / 'source.json').exists() and (local / 'snapshot/old.cpp').exists()
    runtime = common.read(local / 'request.json')['runtime']
    assert (Path(cfg['local']['state_dir']) / 'runtimes' / runtime['sha256'] / 'afxx/testing.py').exists()
    assert not (local / 'afxx').exists()
    assert common.read(local / 'request.json')['suite'] == 'ut'
    monkeypatch.setattr(sys, 'argv', ['afxx', 'test', 'status', '--workflow-id', 'repair', '--run', '1'])
    assert cli.main()['state'] == 'prepared'
    monkeypatch.setattr(sys, 'argv', ['afxx', 'test', '--suite', 'ut', 'status', '--workflow-id', 'repair'])
    with pytest.raises(common.WorkflowError, match='不接受执行参数'):
        cli.main()


def test_status_failure_and_full(cfg, monkeypatch):
    monkeypatch.setattr(jobs, 'submit', lambda *a: {'state': 'queued'})
    run_groups.submit(cfg, {'command': 'test'}, 'repair', kind='test')
    monkeypatch.setattr(jobs, 'query_job', lambda *a: {'state': 'failed', 'phase': 'test', 'log': '/job.log',
        'result.json': {'passed': False, 'suite': 'ut', 'build_resources': {'jobs': 4}, 'command': ['bash']}})
    assert test_runs.status(cfg, 'repair')['passed'] is False
    assert 'result' not in test_runs.status(cfg, 'repair')
    assert test_runs.status(cfg, 'repair', full=True)['result']['command'] == ['bash']
    assert test_runs.list_runs(cfg, 'repair')['runs'][0]['run'] == 1


def test_mcp_submit_query_and_argument_validation(monkeypatch):
    from test_mcp_tools import call

    from afxx import mcp_operations as op
    from afxx import mcp_server as m
    seen = []
    monkeypatch.setattr(op, 'submit', lambda *a: seen.append(a) or {'ok': True, 'data': {'operation_id': a[3]}})
    server = m.create_server('/config')
    result = call(server, 'afxx_test', {'workflow_id': 'repair', 'source': '/src', 'suite': 'ut'})
    assert result.structuredContent['data']['workflow_id'] == 'repair'
    args = seen[0][1]
    assert args[:1] == ['test'] and '--detach' in args
    assert args[args.index('--source')+1] == '/src'
    assert args[args.index('--suite')+1] == 'ut'
    async def invoke(args):
        seen.append(args)
        return 0, json.dumps({'ok': True, 'data': {'state': 'success'}})
    monkeypatch.setattr(m, 'invoke', invoke)
    result = call(server, 'afxx_test', {'workflow_id': 'repair', 'action': 'status', 'run': 1, 'full': True})
    assert result.structuredContent['data']['state'] == 'success'
    assert seen[-1][:2] == ['test', 'status']
    for options in ({'run': 1}, {'action': 'list', 'suite': 'ut'}, {'action': 'list', 'full': True}):
        result = call(server, 'afxx_test', {'workflow_id': 'repair', **options})
        assert result.isError


def test_worker_runs_frozen_source_without_install(cfg, monkeypatch):
    import shutil

    local_source = Path(cfg['local']['source_dir'])
    script = local_source / 'scripts/test/run_autofuse_test.sh'
    script.parent.mkdir(parents=True)
    script.write_text('test "$LLD_BIN" = /expected/ld.lld\n')
    data = run_groups.submit(cfg, {'command': 'test', 'module': 'mlir', 'suite': 'all'},
                             'worker-test', True, kind='test')
    remote = Path(data['remote'])
    shutil.copytree(data['local'], remote)
    monkeypatch.setattr(runtime, 'environment', lambda c: dict(os.environ, LLD_BIN='/expected/ld.lld'))
    monkeypatch.setattr(runtime, 'venv_preflight', lambda *a: None)
    monkeypatch.setattr(testing.execution, 'record_environment', lambda *a: None)
    monkeypatch.setattr(testing.build_resources, 'detect', lambda: {'jobs': 2, 'warnings': []})
    monkeypatch.setattr(testing.execution, 'deploy', lambda *a: pytest.fail('must not install'))
    assert jobs.worker(remote) == 0
    assert common.read(remote / 'status.json')['state'] == 'success'
    assert common.read(remote / 'result.json')['passed'] is True
    assert (Path(cfg['remote']['source_dir']) / 'scripts/test/run_autofuse_test.sh').read_text() == script.read_text()


def test_cli_summary_selects_test_run():
    result = cli.response('test', {'workflow_id': 'repair', 'run': 2, 'state': 'queued'})
    assert result['summary']['outcome'] == 'pending'
    assert result['next_query'] == {'command': 'test status', 'arguments': {'workflow_id': 'repair', 'run': 2}}


def test_cli_source_override_and_module_gate(cfg, monkeypatch):
    seen = []
    def config(*args):
        seen.append(args)
        return cfg
    monkeypatch.setattr(cli.workflow_config, 'config', config)
    monkeypatch.setattr(jobs, 'local_preflight', lambda *a: None)
    monkeypatch.setattr(sys, 'argv', ['afxx', 'test', '--source', '/worktree', '--dry-run'])
    cfg['build']['enable_mlir'] = False
    with pytest.raises(common.WorkflowError, match='enable_mlir'):
        cli.main()
    assert seen[-1][1:] == ('full', '/worktree')
