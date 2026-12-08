"""Environment update authorization and client lifecycle boundaries."""
from pathlib import Path
import pytest
from afxx import common
from afxx.environment import update_client as u


@pytest.fixture
def setup(tmp_path, monkeypatch):
    c = {'runtime': {'venv_dir': str(tmp_path/'venv'), 'install_root': str(tmp_path/'cann')}}
    job = tmp_path/'job'
    job.mkdir()
    identity = {'home': str(tmp_path/'home'), 'pid': 42, 'start_time': '123'}
    report = {'client': identity, 'processes': [{'pid': 42, 'command': 'python', 'paths': []}]}
    marker = tmp_path/'environment.json'
    common.write(marker, {'state': 'ready'})
    common.write(job/'request.json', {'client_shutdown': identity})
    monkeypatch.setattr(u.runtime, 'env_manifest_path', lambda c: marker)
    monkeypatch.setattr(u, 'inspect', lambda *a: report)
    monkeypatch.setattr(u.runtime, 'check_idle', lambda *a: None)
    calls = []
    def control(c, action, **kwargs):
        calls.append((action, kwargs))
        return {'state': 'stopped' if action == 'shutdown' else 'idle', 'daemon_running': action == 'start'}
    monkeypatch.setattr(u.launcher, 'control', control)
    return c, job, marker, report, calls


@pytest.mark.parametrize('state,error,expected', [('ready', False, 'restored'), ('ready', True, 'restored'), ('invalid', True, 'held_stopped')])
def test_restore_only_ready_environment(setup, state, error, expected):
    c, job, marker, report, calls = setup
    def work():
        with u.coordinate(c, job, {'afx': 'latest'}):
            assert [a for a, _ in calls] == ['shutdown']
            common.write(marker, {'state': state})
            if error:
                raise ValueError('update failed')
    if error:
        with pytest.raises(ValueError, match='update failed'):
            work()
    else:
        work()
    assert common.read(job/'result.json')['client_coordination']['state'] == expected
    assert [a for a, _ in calls] == (['shutdown', 'start'] if state == 'ready' else ['shutdown'])
    if state == 'ready':
        assert calls[-1][1]['daemon_only'] is True
        assert calls[-1][1]['home'] == report['client']['home']


def test_changed_client_requires_new_approval(setup):
    c, job, marker, report, calls = setup
    common.write(job/'request.json', {'client_shutdown': dict(report['client'], start_time='old')})
    with pytest.raises(common.WorkflowError) as error:
        with u.coordinate(c, job, {'afx': 'latest'}):
            pytest.fail('must not update')
    assert error.value.code == 'CLIENT_SHUTDOWN_CONFIRMATION_REQUIRED'
    assert not calls


def test_residual_process_blocks_update_and_keeps_daemon_stopped(setup, monkeypatch):
    c, job, marker, report, calls = setup
    def busy(*a):
        raise common.WorkflowError('ENVIRONMENT_IN_USE', 'worker survived', {'processes': [{'pid': 42}]})
    monkeypatch.setattr(u.runtime, 'check_idle', busy)
    with pytest.raises(common.WorkflowError, match='环境仍被进程占用'):
        with u.coordinate(c, job, {'afx': 'latest'}):
            pytest.fail('must not update')
    assert [a for a, _ in calls] == ['shutdown']
    assert common.read(job/'result.json')['client_coordination']['reason'] == 'execution_processes_remaining'


def test_restore_failure_is_explicit(setup, monkeypatch):
    c, job, marker, report, calls = setup
    original = u.launcher.control
    def control(c, action, **kwargs):
        if action == 'start':
            raise RuntimeError('startup failed')
        return original(c, action, **kwargs)
    monkeypatch.setattr(u.launcher, 'control', control)
    with pytest.raises(common.WorkflowError) as error:
        with u.coordinate(c, job, {'afx': 'latest'}):
            pass
    assert error.value.code == 'UPDATE_CLIENT_RESTORE_FAILED'
    assert common.read(job/'result.json')['client_coordination']['state'] == 'restore_failed'


def test_unoccupied_environment_does_not_start_client(setup, monkeypatch):
    c, job, marker, report, calls = setup
    monkeypatch.setattr(u, 'inspect', lambda *a: {'client': None, 'processes': []})
    with u.coordinate(c, job, {'afx': 'latest'}):
        pass
    assert not calls


@pytest.mark.parametrize('interactive,answer,authorized,allowed', [(False, '', False, False), (True, 'n', False, False), (True, 'y', False, True), (False, '', True, True)])
def test_confirmation(monkeypatch, interactive, answer, authorized, allowed):
    report = {'client': {'pid': 42}, 'processes': [{'pid': 42, 'command': 'python'}]}
    monkeypatch.setattr(u.sys.stdin, 'isatty', lambda: interactive)
    monkeypatch.setattr('builtins.input', lambda: answer)
    if allowed:
        assert u.confirm(report, authorized) == report['client']
    else:
        with pytest.raises(common.WorkflowError) as error:
            u.confirm(report, authorized)
        assert error.value.data == report


@pytest.mark.parametrize('owned', [True, False])
def test_occupancy_classification(monkeypatch, owned):
    processes = [{'pid': 42, 'command': 'python', 'paths': []}]
    monkeypatch.setattr(u, 'occupants', lambda *a: processes)
    monkeypatch.setattr(u.managed_client, 'selected_client', lambda: {'pid': 42, 'home': '/client', 'supervisor': False})
    monkeypatch.setattr(u, 'belongs', lambda *a: owned)
    monkeypatch.setattr(u.launcher, 'process_identity', lambda pid: '123')
    if owned:
        assert u.inspect({}, {})['client']['start_time'] == '123'
    else:
        with pytest.raises(common.WorkflowError) as error:
            u.inspect({}, {})
        assert error.value.code == 'ENVIRONMENT_IN_USE'
        assert error.value.data['processes'] == processes


def test_process_tree_ownership(tmp_path, monkeypatch):
    original_path = Path
    def path(value):
        value = str(value)
        return original_path(str(tmp_path) + value) if value.startswith('/proc/') else original_path(value)
    monkeypatch.setattr(u, 'Path', path)
    for pid, parent in [(50, 42), (51, 50), (60, 1)]:
        proc = tmp_path/'proc'/str(pid)
        proc.mkdir(parents=True)
        (proc/'stat').write_text(f'{pid} (worker) S {parent}')
    client = {'pid': 42, 'parent': 41, 'home': '/client'}
    assert u.belongs(51, client)
    assert not u.belongs(60, client)
    proc = tmp_path/'proc/41'
    proc.mkdir(parents=True)
    (proc/'cmdline').write_bytes(b'python\0-m\0autofusex.client\0daemon\0supervise\0--data-dir\0/client\0')
    assert u.belongs(41, client)
    (proc/'cmdline').write_bytes(b'bash\0')
    assert not u.belongs(41, client)


def test_cli_stores_specific_approval(monkeypatch, cfg):
    from afxx import cli, jobs
    import sys
    config = dict(cfg, python_env={'uv_bin': '/uv'})
    report = {'client': {'pid': 42, 'home': '/client', 'start_time': '123'}, 'processes': []}
    monkeypatch.setattr(cli.workflow_config, 'config', lambda p: config)
    monkeypatch.setattr(jobs, 'environment_update_check', lambda c, s: report)
    monkeypatch.setattr(jobs, 'local_preflight', lambda *a: None)
    monkeypatch.setattr(jobs, 'submit_environment', lambda c, r, d: {'request': r, 'job': 'ENV-UPDATE-test'})
    monkeypatch.setattr(sys, 'argv', ['afxx', 'env', 'update', '--afx', 'latest', '--stop-client', '--detach'])
    assert cli.main()['request']['client_shutdown'] == report['client']


def test_waits_for_original_process_to_exit(monkeypatch):
    samples = iter([[{'pid': 42}], [{'pid': 42}], []])
    monkeypatch.setattr(u, 'occupants', lambda *a: next(samples))
    monkeypatch.setattr(u.launcher, 'process_identity', lambda pid: 'original')
    waits = []
    monkeypatch.setattr(u.time, 'sleep', lambda seconds: waits.append(seconds))
    u.wait_idle({}, {}, {42: 'original'})
    assert len(waits) == 2


@pytest.mark.parametrize('known,current,timeout', [({42: 'original'}, 'reused', 60), ({}, 'new', 60), ({42: 'original'}, 'original', 0)])
def test_drain_rejects_new_reused_or_timed_out_process(monkeypatch, known, current, timeout):
    monkeypatch.setattr(u, 'occupants', lambda *a: [{'pid': 42}])
    monkeypatch.setattr(u.launcher, 'process_identity', lambda pid: current)
    monkeypatch.setattr(u.time, 'sleep', lambda *a: pytest.fail('must not wait'))
    with pytest.raises(common.WorkflowError) as error:
        u.wait_idle({}, {}, known, timeout=timeout)
    assert error.value.code == 'ENVIRONMENT_IN_USE'
    assert error.value.data['processes'] == [{'pid': 42}]
