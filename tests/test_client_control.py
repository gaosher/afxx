import json
from pathlib import Path

import pytest

from afxx.afx import managed_client as m
from afxx.afx import launcher
from afxx import cli


@pytest.fixture
def client(tmp_path, monkeypatch):
    token = tmp_path / 'token'
    token.write_text('secret-token')
    home = tmp_path / 'client'
    home.mkdir()
    (home/'config.json').write_text(json.dumps({'source_id':'stable-identity'}))
    (home/'client.json').write_text(json.dumps(dict(mode='managed', endpoint='https://example.test', devices=['npu:0'], token='secret-token')))
    settings = dict(home=str(home), token_file=str(token), endpoint='https://example.test', devices=['npu:0'], timeout=5)
    monkeypatch.setattr(m, 'live_clients', lambda: [])
    monkeypatch.setattr(m, 'alive', lambda pid: False)
    monkeypatch.setattr(m.time, 'sleep', lambda seconds: None)
    return settings


class Daemon:
    def __init__(self, state=None):
        self.state = state
        self.calls = []
        self.draining = 0

    def run(self, argv):
        action = argv[2]
        self.calls.append(action)
        if action == 'stop':
            self.state = 'draining'
            self.draining = 2
        elif action == 'start':
            self.state = 'running'
            return {'state':'running', 'run_ids':['run']}

    def legacy(self, argv):
        self.calls.append('daemon-' + argv[1])
        if argv[1] == 'start':
            self.state = self.state or 'idle'
            return {'started': True}
        if argv[1] == 'stop':
            assert self.state == 'idle'
            self.state = None
            return {'stopping':True}
        if self.state is None:
            raise FileNotFoundError()
        if self.state == 'draining':
            self.draining -= 1
            if self.draining == 0:
                self.state = 'idle'
        return dict(pid=99999999, runs=[] if self.state=='idle' else [dict(id='run',state=self.state)], active_operation=None)


@pytest.mark.parametrize('initial,expected', [(None,'stopped'),('idle','idle'),('running','running'),('draining','draining')])
def test_status_never_starts(client, initial, expected):
    d = Daemon(initial)
    d.draining = 3
    result = m.execute(dict(client, action='status'), d.run, d.legacy)
    assert result['state'] == expected
    assert result['machine_id'] == 'stable-identity'
    assert d.calls == ['daemon-status']
    assert 'secret-token' not in json.dumps(result)


@pytest.mark.parametrize('action', ['stop', 'restart'])
def test_lifecycle_delegates_once_and_returns_afx_receipt(client, action):
    d = Daemon('running')
    before = (Path(client['home'])/'client.json').read_text()
    calls = []
    receipt = {'stopping': True} if action == 'stop' else {'run_ids': ['new-run']}
    def public(argv):
        calls.append(argv)
        return receipt
    result = m.execute(dict(client, action=action), public, d.legacy)
    assert result is receipt
    assert calls == [['--data-dir', client['home'], action]]
    assert d.calls == ['daemon-status']
    assert (Path(client['home'])/'client.json').read_text() == before


@pytest.mark.parametrize('action', ['stop', 'restart'])
def test_lifecycle_preserves_afx_errors_without_retry(client, action):
    d = Daemon('running')
    calls = []
    def public(argv):
        calls.append(argv)
        raise m.ClientError('ValueError', 'finish active operations and tasks before stopping daemon')
    with pytest.raises(m.ClientError, match='finish active operations') as error:
        m.execute(dict(client, action=action), public, d.legacy)
    assert error.value.code == 'ValueError'
    assert len(calls) == 1
    assert d.calls == ['daemon-status']


def test_stop_without_daemon_is_idempotent(client):
    d = Daemon()
    assert m.execute(dict(client, action='stop'), d.run, d.legacy)['state'] == 'stopped'
    assert d.calls == ['daemon-status']


def test_restart_without_daemon_reports_error(client):
    d = Daemon()
    with pytest.raises(m.ClientError) as error:
        m.execute(dict(client, action='restart'), d.run, d.legacy)
    assert error.value.code == 'PLATFORM_CLIENT_NOT_RUNNING'
    assert 'start' not in d.calls


def test_deploy_shutdown_drains_and_confirms_exit(client):
    d = Daemon('running')
    assert m.execute(dict(client, action='shutdown'), d.run, d.legacy)['state'] == 'stopped'
    assert d.calls.index('stop') < d.calls.index('daemon-stop')


def test_deploy_shutdown_timeout_does_not_kill(client, monkeypatch):
    d = Daemon('running')
    ticks = iter([0, 10])
    monkeypatch.setattr(m.time, 'monotonic', lambda: next(ticks))
    with pytest.raises(m.ClientError) as error:
        m.execute(dict(client, action='shutdown', timeout=1), d.run, d.legacy)
    assert error.value.code == 'PLATFORM_CLIENT_TIMEOUT'
    assert 'daemon-stop' not in d.calls


@pytest.mark.parametrize('action', ['start', 'stop', 'shutdown', 'restart', 'status'])
def test_multiple_clients_fail_before_actions(client, monkeypatch, action):
    monkeypatch.setattr(m, 'live_clients', lambda: [{'pid':1}, {'pid':2}])
    d = Daemon()
    with pytest.raises(m.ClientError) as error:
        m.execute(dict(client, action=action), d.run, d.legacy)
    assert error.value.code == 'PLATFORM_CLIENT_CONFLICT'
    assert not d.calls


def test_status_without_credentials_or_cann(platform_cfg, monkeypatch):
    monkeypatch.setattr(launcher,'selected_client',lambda: None)
    monkeypatch.setattr(launcher.runtime,'environment',lambda c: pytest.fail('must not load CANN'))
    monkeypatch.setattr(launcher.w,'capture',lambda *a,**kw: '{"state":"uninitialized"}')
    home=Path(platform_cfg['remote']['state_dir']).parent/'afx-client'
    monkeypatch.setattr(launcher,'client_home',lambda c:home)
    assert launcher.control(platform_cfg,'status')['state']=='stopped'
    assert not home.exists()


@pytest.mark.parametrize('action', ['start','status','stop','shutdown','restart'])
def test_cli_client_dispatch(platform_cfg, monkeypatch, action):
    monkeypatch.setattr(cli.sys,'argv',['afxx','client',*action.split('-'),'--timeout','20'])
    monkeypatch.setattr(cli.workflow_config,'config',lambda p: platform_cfg)
    monkeypatch.setattr(cli.workflow_jobs,'client_control',lambda c,a,t: {'action':a,'timeout':t})
    assert cli.main()=={'action':action,'timeout':20}
    assert cli.response('client-'+action, {})['command']=='client '+action


def test_home_uses_remote_afx_resolver(platform_cfg, monkeypatch):
    calls=[]
    monkeypatch.setattr(launcher.w,'capture',lambda argv,**kw: calls.append(argv) or '"/home/developer/.local/share/autofusex"')
    assert str(launcher.client_home(platform_cfg))=='/home/developer/.local/share/autofusex'
    assert 'data_home()' in calls[0][-1]
    assert platform_cfg['remote']['state_dir'] not in calls[0][-1]


def test_existing_client_uses_saved_credential(client):
    d=Daemon('running')
    result=m.execute(dict(client,action='start',token_file=None),d.run,d.legacy)
    assert result['state']=='running'
    assert 'init' not in d.calls


def test_uninitialized_status_does_not_create_home(client):
    missing=Path(client['home'])/'absent'
    d=Daemon()
    assert m.execute(dict(client,home=str(missing),action='status'),d.run,d.legacy)['state']=='uninitialized'
    assert not missing.exists()


def test_process_discovery_counts_supervisor_and_child_once(tmp_path, monkeypatch):
    root = tmp_path/'proc'
    root.mkdir()
    def process(pid, parent, action, home='/live', legacy=False):
        p = root/str(pid)
        p.mkdir()
        args = ['python', '-m', 'afx'] + (['platform', 'client', 'run'] if legacy else ['daemon', action])
        (p/'cmdline').write_bytes(('\0'.join(args)+'\0').encode())
        (p/'environ').write_text('AUTOFUSEX_HOME='+home+'\0')
        (p/'stat').write_text(f'{pid} (python) S {parent} 0 0')
    process(10, 1, 'supervise')
    process(11, 10, 'run')
    monkeypatch.setattr(m, 'Path', lambda value: root if value == '/proc' else Path(value))
    monkeypatch.setattr(m, 'alive', lambda pid: True)
    clients = m.live_clients()
    assert [c['pid'] for c in clients] == [11]
    process(12, 1, 'run')
    assert len(m.live_clients()) == 2  # Same home does not make two daemons one client.
    with pytest.raises(m.ClientError, match='multiple live'):
        m.selected_client()


def test_unknown_or_legacy_client_fails_closed(monkeypatch):
    for client in ({'legacy': True, 'home': '/live'}, {'legacy': False, 'home': None}):
        monkeypatch.setattr(m, 'live_clients', lambda: [client])
        with pytest.raises(m.ClientError) as error:
            m.selected_client()
        assert error.value.code == 'PLATFORM_CLIENT_UNTRACKED'


def test_modern_process_discovery_includes_bootstrap_excludes_workers(tmp_path,monkeypatch):
    root=tmp_path/'proc';root.mkdir()
    bootstrap=('import sys; sys.path.insert(0, sys.argv[1]); '
               'from autofusex.client.supervisor import run; raise SystemExit(run(sys.argv[2], sys.argv[3]))')
    def process(pid,parent,args):
        p=root/str(pid);p.mkdir()
        (p/'cmdline').write_bytes(('\0'.join(args)+'\0').encode())
        (p/'stat').write_text(f'{pid} (python) S {parent} 0 0')
        (p/'environ').write_text('')
    process(10,1,['python','-I','-c',bootstrap,'/live/supervisor/v2','/live','/venv/bin/python'])
    process(11,10,['python','-m','autofusex.client','daemon','run','--data-dir','/live'])
    for pid,module in [(12,'autofusex.client.task_worker'),(13,'autofusex.workloads.fuzz.scheduling.stage_worker')]:
        process(pid,11,['python','-m',module,'/live/spec.json','8'])
    process(14,1,['python','-m','autofusex.client','daemon','status','--data-dir','/live'])
    monkeypatch.setattr(m,'Path',lambda value:root if value=='/proc' else Path(value))
    monkeypatch.setattr(m,'alive',lambda pid:True)
    assert [c['pid'] for c in m.live_clients()]==[11]
    assert m.selected_client()['home']=='/live'
    monkeypatch.setattr(m,'alive',lambda pid:int(pid)!=11)
    assert [c['pid'] for c in m.live_clients()]==[10]  # supervised restart gap is not stopped
    monkeypatch.setattr(m,'alive',lambda pid:True)
    process(15,1,['python','-m','autofusex.client','daemon','run','--data-dir','/live'])
    with pytest.raises(m.ClientError,match='multiple live'):m.selected_client()


def test_supervisor_recognition_is_exact():
    assert m.client_command(['python','-c','print("autofusex.client.supervisor")']) is None
    assert m.client_command(['python','-m','autofusex.client.task_worker','daemon','run']) is None
    assert m.client_command(['python','-m','autofusex.client','daemon','stop']) is None
    assert m.client_command(['python','-m']) is None


def test_daemon_only_restore_does_not_start_fuzz(client):
    d = Daemon()
    original = d.legacy
    def legacy(argv):
        if argv[:2] == ['daemon', 'start']:
            d.calls.append('daemon-start')
            d.state = 'idle'
            return {}
        return original(argv)
    result = m.execute(dict(client, action='start', daemon_only=True), d.run, legacy)
    assert result['state'] == 'idle'
    assert 'start' not in d.calls


def test_status_inspection_uses_public_env_command(client):
    calls = []
    manifest = {'id': 'local', 'env': {'ASCEND_HOME_PATH': '/cann'}}
    def public(argv):
        calls.append(argv)
        assert argv[-2:] == ['--data-dir', client['home']]
        if argv[:2] == ['daemon', 'status']:
            return dict(pid=99999999, runs=[dict(id='run', state='running')])
        if argv[:3] == ['env', 'status', 'local']:
            return manifest
        if argv[:3] == ['task', 'inspect', 'run']:
            return {'spec': {'environment': {'id': 'local'}}}
        pytest.fail('unexpected public AFX command: ' + repr(argv))
    result = m.execute(dict(client, action='status', inspect=True), public, public)
    assert result['execution_environment'] == manifest
    assert len(result['active_runs']) == 1
    assert [a[:2] for a in calls] == [['daemon', 'status'], ['env', 'status'], ['task', 'inspect']]


@pytest.mark.parametrize('rollback', [False, True])
def test_launcher_restart_environment_source(cfg, tmp_path, monkeypatch, rollback):
    home = tmp_path/'home'; home.mkdir()
    (home/'client.json').write_text('{}')
    monkeypatch.setattr(launcher, 'selected_client', lambda: None)
    target = {'ASCEND_HOME_PATH':'/target/cann', 'LD_LIBRARY_PATH':'/target/lib'}
    previous = {'ASCEND_HOME_PATH':'/previous/cann', 'LD_LIBRARY_PATH':'/previous/lib'}
    def environment(c, *, clean=False):
        assert clean
        assert not rollback
        return dict(target)
    monkeypatch.setattr(launcher.runtime, 'environment', environment)
    def capture(argv, **kwargs):
        expected = previous if rollback else target
        assert kwargs['env']['ASCEND_HOME_PATH'] == expected['ASCEND_HOME_PATH']
        assert kwargs['env']['LD_LIBRARY_PATH'] == expected['LD_LIBRARY_PATH']
        assert kwargs['env']['AUTOFUSEX_HOME'] == str(home)
        return json.dumps({'state':'idle', 'daemon_running':True})
    monkeypatch.setattr(launcher.w, 'capture', capture)
    result = launcher.control(cfg, 'start', home=home, daemon_only=True,
                              environment_override=previous if rollback else None)
    assert result['state'] == 'idle'


@pytest.mark.parametrize('code', ['ConnectionResetError', 'EOFError', 'JSONDecodeError', 'ConnectionRefusedError'])
def test_deploy_shutdown_status_disconnect_waits_for_process_exit(client, monkeypatch, code):
    d = Daemon('running')
    original = d.legacy
    stopping = False
    probes = iter([True, False, False])
    def legacy(argv):
        nonlocal stopping
        if argv[1] == 'stop':
            stopping = True
            return {'stopping': True}
        if stopping:
            raise m.ClientError(code, 'socket closed')
        return original(argv)
    monkeypatch.setattr(m, 'alive', lambda pid: next(probes, False) if stopping else True)
    sleeps = []
    monkeypatch.setattr(m.time, 'sleep', sleeps.append)
    assert m.execute(dict(client, action='shutdown'), d.run, legacy)['state'] == 'stopped'
    assert sleeps


def test_deploy_shutdown_preserves_non_transport_status_error(client):
    d = Daemon('running')
    original = d.legacy
    def legacy(argv):
        if 'stop' in d.calls:
            raise m.ClientError('PermissionError', 'access denied')
        return original(argv)
    with pytest.raises(m.ClientError, match='access denied') as error:
        m.execute(dict(client, action='shutdown'), d.run, legacy)
    assert error.value.code == 'PermissionError'


def test_public_command_preserves_error_code_and_message(monkeypatch):
    import sys
    import types
    def main(argv):
        print(json.dumps({'ok':False,'error':{'code':'PermissionError','message':'access denied'}}))
        return 2
    monkeypatch.setitem(sys.modules, 'autofusex', types.ModuleType('autofusex'))
    module = types.ModuleType('autofusex.cli')
    module.main = main
    monkeypatch.setitem(sys.modules, 'autofusex.cli', module)
    with pytest.raises(m.ClientError, match='access denied') as error:
        m.public_command(['daemon','stop'])
    assert error.value.code == 'PermissionError'


def test_deploy_shutdown_does_not_hide_daemon_stop_error(client):
    d = Daemon('running')
    original = d.legacy
    def legacy(argv):
        if argv[1] == 'stop':
            raise m.ClientError('ValueError', 'invalid configuration')
        return original(argv)
    with pytest.raises(m.ClientError, match='invalid configuration'):
        m.execute(dict(client, action='shutdown'), d.run, legacy)


def test_deploy_shutdown_disconnect_with_live_process_times_out(client, monkeypatch):
    d = Daemon('running')
    original = d.legacy
    def legacy(argv):
        if 'stop' in d.calls:
            raise m.ClientError('EOFError', 'socket closed')
        return original(argv)
    monkeypatch.setattr(m, 'alive', lambda pid: True)
    ticks = iter([0, 10])
    monkeypatch.setattr(m.time, 'monotonic', lambda: next(ticks))
    with pytest.raises(m.ClientError) as error:
        m.execute(dict(client, action='shutdown', timeout=1), d.run, legacy)
    assert error.value.code == 'PLATFORM_CLIENT_TIMEOUT'


@pytest.mark.parametrize("prefix", ["", "ValueError: "])
def test_deploy_shutdown_retries_explicit_busy_daemon(client, prefix):
    d = Daemon('running')
    original = d.legacy
    attempts = []
    def legacy(argv):
        if argv[1] == 'stop':
            attempts.append(True)
            if len(attempts) == 1:
                raise m.ClientError('ValueError', prefix + 'finish active operations and tasks before stopping daemon')
        return original(argv)
    assert m.execute(dict(client, action='shutdown'), d.run, legacy)['state'] == 'stopped'
    assert len(attempts) == 2


@pytest.mark.parametrize('initial', [None, 'idle', 'running'])
def test_default_start_does_not_submit_fuzz(client, initial):
    d = Daemon(initial)
    result = m.execute(dict(client, action='start'), d.run, d.legacy)
    assert result['daemon_running']
    assert result['state'] == ('running' if initial == 'running' else 'idle')
    assert 'start' not in d.calls and 'stop' not in d.calls


def test_explicit_session_restore_preserves_previous_behavior(client):
    d = Daemon()
    result = m.execute(dict(client, action='start', daemon_only=False), d.run, d.legacy)
    assert result['state'] == 'running'
    assert 'start' in d.calls


def test_live_daemon_missing_endpoint_has_context(client, monkeypatch):
    resident = dict(pid=123, home=client["home"], legacy=False)
    monkeypatch.setattr(m, "selected_client", lambda: resident)
    def unavailable(argv):
        raise m.ClientError("FileNotFoundError", "missing")
    with pytest.raises(m.ClientError) as exc:
        m.execute(dict(client, action="status"), unavailable, unavailable)
    assert exc.value.code == "PLATFORM_CLIENT_ENDPOINT_UNAVAILABLE"
    assert '123' in str(exc.value) and 'manager-start.log' in str(exc.value)
    assert client["home"] in str(exc.value)


def test_client_view_hides_history_without_mutating_internal_state():
    from afxx import query_views
    raw = {"state": "running", "runs": [{"id": "active", "state": "running", "spec": "large"},
           {"id": "old", "state": "stopped", "cleanup": {"bytes": 123}},
           {"id": "broken", "state": "interrupted"}]}
    assert query_views.client(raw)["runs"] == [{"id": "active", "state": "running"}]
    assert query_views.client(raw, full=True) is raw
    assert len(raw["runs"]) == 3



@pytest.mark.parametrize('workload', ['fuzz', 'retest'])
@pytest.mark.parametrize('action,desired', [('start','running'),('stop','stopped'),('status',None)])
def test_platform_workload_targets_advertised_identity(client, workload, action, desired):
    import sqlite3
    home = Path(client['home'])
    with sqlite3.connect(home/'manager.sqlite') as db:
        db.execute('CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT)')
        db.execute('INSERT INTO metadata VALUES (?,?)', ('machine_id',json.dumps('actual-id')))
    class API:
        calls = []
        def call(self, method, path, body=None, **kwargs):
            self.calls.append((method,path,body))
            if method == 'GET':
                return {'clients': [
                    {'client_id':1,'machine_id':'stable-identity','client_home':str(home)},
                    {'client_id':2,'machine_id':'actual-id','client_home':str(home),'online':True,
                     'workload_states':{'fuzz':{'state':'stopped'},'retest':{'state':'running'}}}]}
            return dict(body,request_id='platform-control')
    api = API()
    result = m.platform_workload(home, workload+'-'+action, 30, api=api)
    assert result['client_id'] == 2
    assert 'home' not in result and 'log' not in result  # Added once by the launcher.
    assert result['state'] == ('stopped' if workload == 'fuzz' else 'running')
    if desired:
        assert api.calls[1][1] == '/api/clients/daemon'
        body = api.calls[1][2]
        assert body['client_id'] == 2 and body['workload'] == workload and body['state'] == desired
        assert body['request_key']
        assert result['command_state'] == 'accepted'
    else:
        assert len(api.calls) == 1 and 'command_state' not in result


def test_workload_missing_identity_does_not_submit(client):
    class API:
        def call(self,*a,**kw): pytest.fail('must not submit without advertised identity')
    with pytest.raises(m.ClientError) as error:
        m.platform_workload(Path(client['home']), 'fuzz-start', 30, api=API())
    assert error.value.code == 'PLATFORM_CLIENT_IDENTITY_UNAVAILABLE'


@pytest.mark.parametrize('action', ['fuzz-start','fuzz-stop','fuzz-status','retest-start','retest-stop','retest-status'])
def test_cli_workload_control(platform_cfg, monkeypatch, action):
    monkeypatch.setattr(cli.sys,'argv',['afxx','client',*action.split('-'),'--timeout','20'])
    monkeypatch.setattr(cli.workflow_config,'config',lambda p:platform_cfg)
    monkeypatch.setattr(cli.workflow_jobs,'client_control',lambda c,a,t: {'action':a})
    assert cli.main() == {'action':action}


def test_workload_needs_live_client(client):
    d = Daemon(None)
    with pytest.raises(m.ClientError) as error:
        m.execute(dict(client, action='retest-start'),d.run,d.legacy)
    assert error.value.code == 'PLATFORM_CLIENT_NOT_RUNNING'
    assert 'daemon-start' not in d.calls


@pytest.mark.parametrize('matches', [0,2])
def test_workload_ambiguous_platform_identity_never_posts(client, matches):
    import sqlite3
    home=Path(client['home'])
    with sqlite3.connect(home/'manager.sqlite') as db:
        db.execute('CREATE TABLE metadata(key TEXT,value TEXT)')
        db.execute('INSERT INTO metadata VALUES (?,?)',('machine_id',json.dumps('actual')))
    class API:
        def call(self,method,path,body=None,**kw):
            assert method == 'GET'
            return {'clients':[{'machine_id':'actual','client_home':str(home)}]*matches}
    with pytest.raises(m.ClientError) as error:
        m.platform_workload(home,'retest-stop',30,api=API())
    assert error.value.code == 'PLATFORM_CLIENT_IDENTITY_UNAVAILABLE'


@pytest.mark.parametrize('workload', ['fuzz','retest'])
@pytest.mark.parametrize('action', ['start','stop','status'])
def test_nested_client_response_name(workload, action):
    assert cli.response('client-'+workload+'-'+action, {})['command'] == 'client '+workload+' '+action


@pytest.mark.parametrize('old', ['fuzz-start','retest-stop'])
def test_flat_workload_command_removed(monkeypatch, old):
    monkeypatch.setattr(cli.sys,'argv',['afxx','client',old])
    with pytest.raises(cli.workflow_common.WorkflowError): cli.parse_arguments()


@pytest.mark.parametrize('initial', ['idle', 'running'])
def test_restart_replaces_local_only_after_shutdown(client, initial):
    daemon = Daemon(initial)
    manifest = {'python': '/new/venv/bin/python', 'env': {'PATH': '/new/venv/bin:/usr/bin',
                'ASCEND_HOME_PATH': '/new/Ascend/cann'}}
    registered = {}
    original = (Path(client['home']) / 'client.json').read_text()
    def run(argv):
        if argv[2:4] == ['env', 'replace-local']:
            assert daemon.state is None
            daemon.calls.append('replace-local')
            registered.update(json.loads(Path(argv[4]).read_text()), revision='new-revision')
            return registered.copy()
        return daemon.run(argv)
    def legacy(argv):
        if argv[:3] == ['env', 'status', 'local']:
            return registered.copy()
        return daemon.legacy(argv)
    result = m.execute(dict(client, action='restart', local_environment=manifest), run, legacy)
    assert result['state'] == initial
    assert result['execution_environment_revision'] == 'new-revision'
    assert daemon.calls.index('daemon-stop') < daemon.calls.index('replace-local')
    assert (Path(client['home']) / 'client.json').read_text() == original
    assert registered['env'] == manifest['env']


def test_replace_local_busy_never_starts_daemon(client):
    daemon = Daemon()
    def run(argv):
        assert argv[2:4] == ['env', 'replace-local']
        raise m.ClientError('environment_in_use', 'execution processes are still running')
    with pytest.raises(m.ClientError, match='execution processes') as error:
        m.execute(dict(client, action='start', local_environment={'python':'/new/python', 'env':{'PATH':'/bin'}}), run, daemon.legacy)
    assert error.value.code == 'environment_in_use'
    assert 'daemon-start' not in daemon.calls


def test_start_detects_changed_registration(client):
    daemon = Daemon()
    manifest = {'python':'/new/python', 'env':{'PATH':'/bin'}}
    def run(argv):
        return dict(manifest, revision='new')
    def legacy(argv):
        if argv[:2] == ['env', 'status']:
            return dict(manifest, revision='changed')
        return daemon.legacy(argv)
    with pytest.raises(m.ClientError, match='changed during client startup'):
        m.execute(dict(client, action='start', local_environment=manifest), run, legacy)


def test_clean_execution_environment_drops_previous_root(cfg, monkeypatch):
    from afxx.environment import runtime
    monkeypatch.setenv('PATH', '/old/venv/bin:/old/cann/bin:/usr/bin')
    monkeypatch.setenv('LD_LIBRARY_PATH', '/old/cann/lib64')
    monkeypatch.setenv('ASCEND_HOME_PATH', '/old/cann')
    monkeypatch.setenv('CC', '/old/gcc')
    cfg.setdefault('cann', {})['driver_library_dirs'] = ['/driver/lib64']
    def capture(argv, *, env):
        assert '/old/' not in json.dumps(env)
        assert env['LD_LIBRARY_PATH'] == '/driver/lib64'
        return json.dumps(env)
    monkeypatch.setattr(runtime.workflow_common, 'capture', capture)
    actual = runtime.environment(cfg, clean=True)
    assert actual['ASCEND_HOME_PATH'] == str(Path(cfg['runtime']['install_root']) / 'cann')


def test_shutdown_without_client_does_not_start_or_load_environment(platform_cfg, monkeypatch):
    monkeypatch.setattr(launcher, 'selected_client', lambda: None)
    monkeypatch.setattr(launcher, 'client_home', lambda *a: pytest.fail('must not resolve or start client'))
    monkeypatch.setattr(launcher.runtime, 'environment', lambda *a, **k: pytest.fail('must not load CANN'))
    result = launcher.control(platform_cfg, 'shutdown')
    assert result['state'] == 'stopped' and result['daemon_running'] is False


def test_launcher_shutdown_reuses_internal_action(platform_cfg, client, monkeypatch):
    monkeypatch.setattr(launcher, 'selected_client', lambda: {'home':client['home']})
    monkeypatch.setattr(launcher.runtime, 'environment', lambda *a, **k: pytest.fail('shutdown must not replace environment'))
    calls = []
    def capture(argv, **kwargs):
        settings = json.loads(argv[-1])
        calls.append(settings)
        assert settings['action'] == 'shutdown' and settings['timeout'] == 20
        assert 'local_environment' not in settings
        return json.dumps(m.execute(settings, Daemon().run, Daemon().legacy))
    monkeypatch.setattr(launcher.w, 'capture', capture)
    result = launcher.control(platform_cfg, 'shutdown', 20)
    assert result['state'] == 'stopped' and not result['daemon_running']
    assert len(calls) == 1


def test_shutdown_waits_for_supervisor_after_daemon_exit(client, monkeypatch):
    d = Daemon('idle')
    read_text, read_bytes = Path.read_text, Path.read_bytes
    def text(path, *a, **kw):
        if str(path) == '/proc/123/stat': return '123 (python) S 122 0'
        return read_text(path, *a, **kw)
    def binary(path, *a, **kw):
        if str(path) == '/proc/122/cmdline':
            return b'python\0-m\0autofusex.client\0daemon\0supervise\0'
        return read_bytes(path, *a, **kw)
    monkeypatch.setattr(Path, 'read_text', text)
    monkeypatch.setattr(Path, 'read_bytes', binary)
    original = d.legacy
    def legacy(argv):
        value = original(argv)
        if argv[1] == 'status': value['pid'] = 123
        return value
    probes = []
    supervisor = iter([True, False])
    def alive(pid):
        probes.append(pid)
        return next(supervisor, False) if pid == 122 else False
    monkeypatch.setattr(m, 'alive', alive)
    result = m.execute(dict(client, action='shutdown'), d.run, legacy)
    assert result['state'] == 'stopped' and not result['daemon_running']
    assert probes.count(122) >= 2
    assert d.calls.index('stop') < d.calls.index('daemon-stop')
