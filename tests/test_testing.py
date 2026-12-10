"""Test workflow contracts without an NPU or installing packages."""
import json
import os
import sys
from pathlib import Path

import pytest

from afxx import cli, common, jobs, run_groups, test_runs, testing
from afxx.environment import runtime


@pytest.mark.parametrize('module,suite,flags', [
    ('mlir', 'all', []), ('mlir', 'ut', ['-u']), ('mlir', 'st', ['-s']),
    ('all', 'all', ['-u', '-s']), ('framework', 'st', ['-s']),
    ('autofuse_utils', 'all', ['-u']), ('e2e', 'all', ['-s']),
])
@pytest.mark.parametrize('configured', [None, 5])
def test_script_receives_environment_jobs_and_suite(cfg, tmp_path, monkeypatch, module, suite, flags, configured):
    directory = Path(cfg['remote']['source_dir'])
    script = directory / 'scripts/test/run_autofuse_test.sh'
    script.parent.mkdir(parents=True)
    script.write_text('''#!/bin/bash
set -e
"$TEST_PYTHON" -c 'import os,sys,json; json.dump({"args":sys.argv[1:],"env":dict(os.environ)},open("observed.json","w"))' "$@"
''')
    job = tmp_path / 'job'; job.mkdir()
    # Exercise the opposite deployment mode to verify the test owns its toolchain selection.
    cfg['build']['enable_mlir'] = module != 'mlir'
    cfg['build']['jobs'] = configured
    cfg['build']['gcc_bin_dir'] = '/opt/gcc/bin'
    monkeypatch.setattr(common, 'capture', lambda *a, **kw: json.dumps(dict(os.environ)))
    monkeypatch.setenv('TEST_PYTHON', sys.executable)
    monkeypatch.setenv('LLVM_BUILD_DIR', '/inherited/llvm')
    monkeypatch.setenv('LLD_BIN', '/inherited/ld.lld')
    monkeypatch.setattr(runtime, 'venv_preflight', lambda *a: None)
    monkeypatch.setattr(testing.execution, 'record_environment', lambda *a: None)
    monkeypatch.setattr(testing.source, 'sync_source', lambda *a: (directory, {'base_commit': 'base', 'sha256': 'snapshot'}))
    def detect():
        assert configured is None
        return {'jobs': 17, 'warnings': []}
    monkeypatch.setattr(testing.build_resources, 'detect', detect)
    testing.execute(cfg, job, {'module': module, 'suite': suite})
    observed = json.loads((directory / 'observed.json').read_text())
    assert observed['args'] == ['-m', module, '-j', str(configured or 17), *flags]
    assert observed['env']['CC'] == '/opt/gcc/bin/gcc'
    assert observed['env']['CXX'] == '/opt/gcc/bin/g++'
    assert observed['env']['ASCEND_HOME_PATH'] == str(Path(cfg['runtime']['install_root']) / 'cann')
    if module == 'mlir':
        assert observed['env']['LLD_BIN'] == cfg['build']['lld_bin']
        assert observed['env']['LLVM_BUILD_DIR'] == cfg['build']['llvm_build_dir']
    else:
        assert 'LLD_BIN' not in observed['env'] and 'LLVM_BUILD_DIR' not in observed['env']
    report = common.read(job / 'result.json')
    assert report['passed'] is True and report['source']['snapshot_sha256'] == 'snapshot'
    assert report['module'] == module and report['suite'] == suite
    assert not runtime.registry(cfg).with_suffix('.json').exists()
    script.write_text('exit 7\n')
    with pytest.raises(common.WorkflowError) as error:
        testing.execute(cfg, job, {'module': module, 'suite': suite})
    assert error.value.code == 'TEST_FAILED'
    assert common.read(job / 'result.json')['passed'] is False


def test_missing_script_and_invalid_options(cfg, tmp_path, monkeypatch):
    directory = Path(cfg['remote']['source_dir']); directory.mkdir()
    job = tmp_path / 'job'; job.mkdir()
    monkeypatch.setattr(runtime, 'environment', lambda c, **kw: {})
    monkeypatch.setattr(runtime, 'venv_preflight', lambda *a: None)
    monkeypatch.setattr(testing.execution, 'record_environment', lambda *a: None)
    monkeypatch.setattr(testing.source, 'sync_source', lambda *a: (directory, {}))
    for request, code in [({'module': 'mlir', 'suite': 'all'}, 'TEST_SCRIPT_MISSING'),
                          ({'module': 'other', 'suite': 'all'}, 'INVALID_ARGUMENT'),
                          ({'module': 'e2e', 'suite': 'ut'}, 'INVALID_ARGUMENT'),
                          ({'module': 'autofuse_utils', 'suite': 'st'}, 'INVALID_ARGUMENT')]:
        with pytest.raises(common.WorkflowError) as error:
            testing.execute(cfg, job, request)
        assert error.value.code == code


def test_cli_snapshot_and_group_history(cfg, monkeypatch):
    monkeypatch.setattr(cli.workflow_config, 'config', lambda *a: cfg)
    monkeypatch.setattr(jobs, 'local_preflight', lambda *a: None)
    monkeypatch.setattr(sys, 'argv', ['afxx', 'test', '--workflow-id', 'repair', '--module', 'mlir', '--suite', 'ut', '--dry-run'])
    result = cli.main()
    local = Path(result['local'])
    assert result['run'] == 1 and result['remote'].endswith('/repair/test/run-1')
    assert (local / 'source.json').exists() and (local / 'snapshot/old.cpp').exists()
    runtime = common.read(local / 'request.json')['runtime']
    assert (Path(cfg['local']['state_dir']) / 'runtimes' / runtime['sha256'] / 'afxx/testing.py').exists()
    assert not (local / 'afxx').exists()
    assert common.read(local / 'request.json')['suite'] == 'ut'
    assert common.read(local / 'request.json')['module'] == 'mlir'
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
    from mcp.server.fastmcp.exceptions import ToolError
    from test_mcp_tools import call

    from afxx import mcp_operations as op
    from afxx import mcp_server as m
    seen = []
    monkeypatch.setattr(op, 'submit', lambda *a: seen.append(a) or {'ok': True, 'data': {'operation_id': a[3]}})
    server = m.create_server('/config')
    result = call(server, 'afxx_test', {'workflow_id': 'repair', 'source': '/src', 'module': 'framework', 'suite': 'ut'})
    assert result.structuredContent['data']['workflow_id'] == 'repair'
    args = seen[0][1]
    assert args[:1] == ['test'] and '--detach' in args
    assert args[args.index('--source')+1] == '/src'
    assert args[args.index('--module')+1] == 'framework'
    assert args[args.index('--suite')+1] == 'ut'
    async def invoke(args):
        seen.append(args)
        return 0, json.dumps({'ok': True, 'data': {'state': 'success'}})
    monkeypatch.setattr(m, 'invoke', invoke)
    result = call(server, 'afxx_test', {'workflow_id': 'repair', 'action': 'status', 'run': 1, 'full': True})
    assert result.structuredContent['data']['state'] == 'success'
    assert seen[-1][:2] == ['test', 'status']
    for options in ({}, {'run': 1}, {'action': 'list', 'suite': 'ut'}, {'action': 'list', 'full': True}):
        result = call(server, 'afxx_test', {'workflow_id': 'repair', **options})
        assert result.isError
    assert len(seen) == 2
    with pytest.raises(ToolError, match='literal_error'):
        call(server, 'afxx_test', {'workflow_id': 'repair', 'module': 'other'})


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
    monkeypatch.setattr(runtime, 'environment', lambda c, **kw: dict(os.environ, LLD_BIN='/expected/ld.lld'))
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
    cfg['build']['enable_mlir'] = False
    monkeypatch.setattr(sys, 'argv', ['afxx', 'test', '--source', '/worktree', '--dry-run'])
    with pytest.raises(common.WorkflowError, match='test requires --module'):
        cli.main()
    assert seen == []
    monkeypatch.setattr(sys, 'argv', ['afxx', 'test', '--source', '/worktree', '--module', 'all', '--dry-run'])
    local = Path(cli.main()['local'])
    assert common.read(local / 'request.json')['module'] == 'all'
    assert seen[-1][1:] == ('full', '/worktree')
    monkeypatch.setattr(sys, 'argv', ['afxx', 'test', '--source', '/worktree', '--module', 'mlir', '--dry-run'])
    local = Path(cli.main()['local'])
    assert common.read(local / 'request.json')['module'] == 'mlir'
    cfg['build']['lld_bin'] = None
    with pytest.raises(common.WorkflowError, match='build.llvm_build_dir and build.lld_bin'):
        cli.main()
    monkeypatch.setattr(sys, 'argv', ['afxx', 'test', '--module', 'e2e', '--suite', 'ut', '--dry-run'])
    with pytest.raises(common.WorkflowError, match='does not support suite=ut'):
        cli.main()
