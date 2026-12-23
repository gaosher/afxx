"""Installation boundaries and restoration semantics for default deploy coordination."""
from pathlib import Path
import pytest
from afxx import common, deploy_client as d


@pytest.fixture
def setup(cfg, tmp_path, monkeypatch):
    job = tmp_path/'deploy'
    job.mkdir()
    home = tmp_path/'client'
    home.mkdir()
    common.write(job/'request.json', {})
    manifest = {'python':d.runtime.python(cfg), 'env':{'ASCEND_HOME_PATH':str(Path(cfg['runtime']['install_root'])/'cann')}}
    state = {'state':'running', 'daemon_running':True, 'home':str(home), 'runs':[],
             'execution_environment':manifest, 'active_runs':[], 'active_operation':None}
    calls=[]
    def control(c, action, **kwargs):
        calls.append((action, kwargs))
        if action == 'shutdown':
            return {'state':'stopped', 'daemon_running':False}
        return dict(state)
    monkeypatch.setattr(d.launcher,'control',control)
    evidence={k:{'path':'/installed/'+k,'sha256':k} for k in ('pyautofuse','adapter','codegen')}
    def probe(c, env, job, *, interpreter, require_mlir):
        assert interpreter == manifest['python']
        assert require_mlir is c['build']['enable_mlir']
        assert env['ASCEND_HOME_PATH'] == manifest['env']['ASCEND_HOME_PATH']
        return evidence
    monkeypatch.setattr(d.runtime,'probe',probe)
    return job, state, calls, evidence


def test_ci_restore_ignores_source_mlir_setting(cfg, setup, monkeypatch):
    job, state, calls, evidence = setup
    cfg['build']['enable_mlir'] = True
    common.write(job/'result.json', {'runtime': evidence, 'ci_package': {'pr': 3175}})
    probes = []
    def probe(*args, interpreter, require_mlir):
        probes.append(require_mlir)
        return evidence
    monkeypatch.setattr(d.runtime, 'probe', probe)
    coordination = d.Coordination(cfg, job, state)
    coordination.installed = True
    coordination.verify_restored(state)
    assert probes == [False]


@pytest.mark.parametrize('initial', ['running','idle','stopped'])
def test_success_restores_only_original_intent(cfg, setup, initial):
    job,state,calls,evidence=setup
    state.update(state=initial,daemon_running=initial!='stopped')
    with d.coordinate(cfg,job) as coordination:
        assert [a for a,_ in calls].count('shutdown') == (initial!='stopped')
        coordination.install_started=True
        common.update_record(job/'result.json',state='success',runtime=evidence)
        coordination.installed=True
    record=common.read(job/'result.json')['client_coordination']
    if initial=='stopped':
        assert record['state']=='unchanged'
        assert all(action=='status' for action,_ in calls)
    else:
        assert record['state']=='restored'
        start=next(kwargs for action,kwargs in calls if action=='start')
        assert start['daemon_only'] == (initial=='idle')
        assert start['home'] == state['home']


@pytest.mark.parametrize('initial', ['paused','preparing','draining','needs_attention'])
def test_unsupported_states_never_stop_or_install(cfg,setup,initial):
    job,state,calls,_=setup
    state['state']=initial
    with pytest.raises(common.WorkflowError,match='paused, transitioning'):
        with d.coordinate(cfg,job):
            pytest.fail('must not install')
    assert all(action=='status' for action,_ in calls)


@pytest.mark.parametrize('installed', [False,True])
def test_failure_before_install_restores_but_partial_install_stays_stopped(cfg,setup,installed):
    job,state,calls,_=setup
    with pytest.raises(ValueError,match='failure'):
        with d.coordinate(cfg,job) as coordination:
            coordination.install_started=installed
            raise ValueError('failure')
    assert any(action=='start' for action,_ in calls) == (not installed)
    assert common.read(job/'result.json')['client_coordination']['state'] == ('held_stopped' if installed else 'restored')


def test_python_mismatch_and_active_operation_leave_client_untouched(cfg,setup):
    job,state,calls,_=setup
    state['execution_environment']['python']='/other/venv/bin/python'
    with pytest.raises(common.WorkflowError,match='Python differs'):
        d.Coordination(cfg, job, state).validate()
    state['active_operation']='upgrading'
    with pytest.raises(common.WorkflowError,match='active operation'):
        with d.coordinate(cfg,job): pytest.fail('must not install')
    assert all(action=='status' for action,_ in calls)


def test_restore_failure_preserves_successful_install(cfg,setup,monkeypatch):
    job,state,calls,evidence=setup
    original=d.launcher.control
    def fail(c,action,**kwargs):
        if action=='start': raise ValueError('cannot start')
        return original(c,action,**kwargs)
    monkeypatch.setattr(d.launcher,'control',fail)
    with pytest.raises(common.WorkflowError) as error:
        with d.coordinate(cfg,job) as coordination:
            coordination.install_started=True
            common.update_record(job/'result.json',state='success',runtime=evidence)
            coordination.installed=True
    assert error.value.code=='DEPLOY_CLIENT_RESTORE_FAILED'
    record=common.read(job/'result.json')
    assert record['state']=='success' and record['client_coordination']['state']=='restore_failed'


def test_ignore_does_not_touch_client(cfg,setup,monkeypatch):
    job,_,_,_=setup
    common.write(job/'request.json',{'ignore_client': True})
    monkeypatch.setattr(d.launcher,'control',lambda *a,**k:pytest.fail('not requested'))
    with d.coordinate(cfg,job) as coordination: assert coordination is None


@pytest.mark.parametrize('installed_import_fails', [False, True])
@pytest.mark.parametrize('configured_jobs', [None, 48])
@pytest.mark.parametrize('mlir', [False, True])
@pytest.mark.parametrize('restore_fails', [False, True])
def test_deploy_orders_build_stop_install_restore_and_keeps_reference_valid(cfg, tmp_path, monkeypatch, restore_fails, mlir, configured_jobs, installed_import_fails):
    from afxx import execution
    job=tmp_path/'job'
    job.mkdir()
    source=Path(cfg['remote']['source_dir'])
    source.mkdir(parents=True)
    home=tmp_path/'home';home.mkdir()
    root=Path(cfg['runtime']['install_root']);root.mkdir(parents=True)
    common.write(job/'request.json',{})
    common.write(job/'source.json',{})
    common.write(job/'result.json', {'source_sync': {'state': 'synced'}})
    events=[]
    evidence={}
    monkeypatch.setattr(execution,'record_environment',lambda *a:None)
    monkeypatch.setattr(d.runtime, 'environment', lambda c, **kw: kw)
    def preflight(c, env, job, scope):
        events.append(scope)
        if scope == 'deploy-installed' and installed_import_fails:
            raise ValueError('torch_npu import failed')
    monkeypatch.setattr(d.runtime,'venv_preflight',preflight)
    monkeypatch.setattr(d.runtime,'registry',lambda c:tmp_path/'registry')
    monkeypatch.setattr(d.runtime,'packaged_libraries',lambda *a:{'pyautofuse.so'})
    monkeypatch.setattr(d.runtime,'check_idle',lambda *a,**k:events.append('idle-check'))
    monkeypatch.setattr(execution.workflow_source,'sync_source',lambda *a:(source,{'sha256':'snapshot','base_commit':'base'}))
    manifest={'python':d.runtime.python(cfg),'env':{'ASCEND_HOME_PATH':str(root/'cann')}}
    state={'state':'running','daemon_running':True,'home':str(home),'execution_environment':manifest,
           'active_runs':[],'active_operation':None}
    def control(c,action,**kwargs):
        if action=='shutdown':
            events.append('stop');return {'state':'stopped','daemon_running':False}
        if action=='start':
            events.append('restore')
            if restore_fails:raise ValueError('restore failed')
        return state
    monkeypatch.setattr(d.launcher,'control',control)
    cfg['build']['enable_mlir'] = mlir
    cfg['build']['jobs'] = configured_jobs
    def detect():
        assert configured_jobs is None, 'explicit jobs must bypass detection'
        return {'jobs': 3}
    monkeypatch.setattr(execution.build_resources, 'detect', detect)
    def run(argv,**kwargs):
        if 'build.sh' in argv:
            assert argv[argv.index('-j') + 1] == str(configured_jobs or 3)
            assert ('--enable-mlir' in argv) is mlir
            assert kwargs['env'] == {'mlir_toolchain': mlir}
            events.append('build')
            (job/'packages/cann-graph-autofusion_test.run').write_text('package')
            for key in ('pyautofuse','adapter','codegen'):
                file=source/'build'/key;file.write_text(key)
                installed=root/key;installed.write_text(key)
                evidence[key]={'path':str(installed),'sha256':common.sha(installed)}
        elif '--check' in argv: events.append('package-check')
        elif '--upgrade' in argv: events.append('install')
    monkeypatch.setattr(common,'run',run)
    def probe(*args, require_mlir, **kwargs):
        assert require_mlir is mlir
        return evidence
    monkeypatch.setattr(d.runtime, 'probe', probe)
    if installed_import_fails:
        with pytest.raises(ValueError, match='torch_npu import failed'):
            execution.deploy(cfg, job)
        assert events == ['deploy', 'build', 'package-check', 'stop', 'idle-check', 'install', 'deploy-installed']
        assert common.read(tmp_path/'registry.json')['state'] == 'invalid'
        report = common.read(job/'result.json')
        assert report.get('state') != 'success'
        assert report['client_coordination']['state'] == 'held_stopped'
        return
    if restore_fails:
        with pytest.raises(common.WorkflowError,match='restoration failed'):execution.deploy(cfg,job)
    else:execution.deploy(cfg,job)
    assert events==['deploy','build','package-check','stop','idle-check','install','deploy-installed','restore'] + (['stop'] if restore_fails else [])
    assert common.read(tmp_path/'registry.json')==d.runtime.deployment_reference(job/'result.json')
    report=common.read(job/'result.json')
    assert report['state']=='success'
    assert report['build_resources']['jobs'] == (configured_jobs or 3)
    if configured_jobs is not None:
        assert report['build_resources']['source'] == 'config'
    assert report['client_coordination']['state']==('restore_failed' if restore_fails else 'restored')
    if restore_fails:
        with pytest.raises(common.WorkflowError,match='coordination did not complete'):
            d.runtime.current_deployment(cfg,job/'result.json')


@pytest.mark.parametrize('ignore_client', [False, True])
def test_cli_freezes_client_policy_and_mcp_forwards_it(cfg, monkeypatch, ignore_client):
    import sys
    from afxx import cli, jobs
    monkeypatch.setattr(cli.workflow_config,'config',lambda _:cfg)
    submitted=[]
    monkeypatch.setattr(jobs,'submit',lambda c,r,k,d:submitted.append(r) or {'job':'dry','dry_run':True})
    monkeypatch.setattr(sys,'argv',['afxx','deploy','--dry-run'] + (['--ignore-client'] if ignore_client else []))
    cli.main()
    assert submitted[0]['ignore_client'] is ignore_client
    pytest.importorskip('mcp')
    from afxx import mcp_server, mcp_operations
    from test_mcp_tools import call
    calls=[]
    monkeypatch.setattr(mcp_operations,'submit',lambda command,args,path,key:calls.append(args) or {'ok':True, 'data':{}})
    call(mcp_server.create_server('/config'), 'afxx_deploy', {'workflow_id':'deploy-1','ignore_client':ignore_client})
    assert ('--ignore-client' in calls[0]) is ignore_client


@pytest.mark.parametrize('initial', ['running', 'idle'])
def test_cann_switch_after_install(cfg, setup, monkeypatch, initial):
    job, state, calls, evidence = setup
    state.update(state=initial)
    state['execution_environment']['env']['ASCEND_HOME_PATH'] = '/old/cann'
    original = d.launcher.control
    def control(c, action, **kwargs):
        result = original(c, action, **kwargs)
        if action == 'start':
            assert kwargs.get('environment_override') is None
            state['execution_environment']['env']['ASCEND_HOME_PATH'] = str(Path(c['runtime']['install_root'])/'cann')
        return result
    monkeypatch.setattr(d.launcher, 'control', control)
    with d.coordinate(cfg, job) as coordination:
        coordination.install_started = True
        coordination.installed = True
        common.update_record(job/'result.json', runtime=evidence)
    record = common.read(job/'result.json')['client_coordination']
    assert record['state'] == 'restored'
    assert record['execution_environment_state'] == 'verified'


@pytest.mark.parametrize('initial', ['running', 'idle'])
def test_stale_cann_after_restart_is_stopped(cfg, setup, initial):
    job, state, calls, evidence = setup
    state['state'] = initial
    state['execution_environment']['env']['ASCEND_HOME_PATH'] = '/old/cann'
    with pytest.raises(common.WorkflowError, match='registered=.*old/cann.*expected=') as error:
        with d.coordinate(cfg, job) as coordination:
            coordination.install_started = coordination.installed = True
            common.update_record(job/'result.json', runtime=evidence)
    assert [action for action, _ in calls].count('shutdown') == 2
    record = common.read(job/'result.json')
    assert error.value.code == 'DEPLOY_CLIENT_RESTORE_FAILED'
    assert record['runtime'] == evidence
    assert record['client_coordination']['state'] == 'restore_failed'
    assert record['client_coordination']['error_code'] == 'DEPLOY_CLIENT_ENVIRONMENT_MISMATCH'


@pytest.mark.parametrize('initial', ['running', 'idle'])
def test_failure_before_install_recovers_original_cann(cfg, setup, initial):
    job, state, calls, _ = setup
    state['state'] = initial
    state['execution_environment']['env']['ASCEND_HOME_PATH'] = '/old/cann'
    with pytest.raises(ValueError, match='before install'):
        with d.coordinate(cfg, job):
            raise ValueError('before install')
    start = next(kwargs for action, kwargs in calls if action == 'start')
    assert start['environment_override']['ASCEND_HOME_PATH'] == '/old/cann'
    assert common.read(job/'result.json')['client_coordination']['execution_environment_state'] == 'previous_environment_restored'


def test_python_check_does_not_confuse_venvs_sharing_binary(cfg, setup, tmp_path):
    job, state, calls, _ = setup
    shared = tmp_path/'python'; shared.write_text('binary')
    for directory in (Path(cfg['runtime']['venv_dir'])/'bin', tmp_path/'other/bin'):
        directory.mkdir(parents=True, exist_ok=True)
        (directory/'python').symlink_to(shared)
    state['execution_environment']['python'] = str(tmp_path/'other/bin/python')
    with pytest.raises(common.WorkflowError, match='Python differs'):
        d.Coordination(cfg, job, state).validate()
    assert all(action == 'status' for action, _ in calls)


def test_ignore_client_still_blocks_install_when_libraries_are_busy(cfg, tmp_path, monkeypatch):
    from afxx import execution
    job = tmp_path / 'job'
    job.mkdir()
    source = tmp_path / 'source'
    source.mkdir()
    common.write(job / 'request.json', {'ignore_client': True})
    monkeypatch.setattr(execution, 'record_environment', lambda *a: None)
    monkeypatch.setattr(d.runtime, 'environment', lambda *a, **kw: {})
    monkeypatch.setattr(d.runtime, 'venv_preflight', lambda *a: None)
    monkeypatch.setattr(d.runtime, 'registry', lambda *a: tmp_path / 'registry')
    common.write(job / 'source.json', {})
    common.write(job / 'result.json', {'source_sync': {'state': 'synced'}})
    monkeypatch.setattr(execution.workflow_source, 'sync_source', lambda *a: (source, {'sha256': 'snapshot', 'base_commit': 'base'}))
    monkeypatch.setattr(d.runtime, 'packaged_libraries', lambda *a: {'libaihac_codegen.so'})
    monkeypatch.setattr(d.launcher, 'control', lambda *a, **k: pytest.fail('client must not be touched'))
    def busy(*args, **kwargs):
        assert kwargs['library_names'] == {'libaihac_codegen.so'}
        raise ValueError('target libraries are busy')
    monkeypatch.setattr(d.runtime, 'check_idle', busy)
    def run(argv, **kwargs):
        if 'build.sh' in argv:
            (job / 'packages/cann-graph-autofusion_test.run').write_text('package')
        assert '--upgrade' not in argv, 'must not install occupied libraries'
    monkeypatch.setattr(common, 'run', run)
    with pytest.raises(ValueError, match='target libraries are busy'):
        execution.deploy(cfg, job)


@pytest.mark.parametrize('component', ['pyautofuse', 'adapter', 'codegen'])
@pytest.mark.parametrize('field', ['path', 'sha256'])
def test_idle_restore_probes_registered_environment_and_rejects_stale_af(cfg, setup, monkeypatch, component, field):
    job, state, calls, deployed = setup
    state['state'] = 'idle'
    state['execution_environment']['env']['PYTHONPATH'] = '/registered/python'
    observed = {k: dict(v) for k, v in deployed.items()}
    observed[component][field] = 'old-value'
    probes = []
    def probe(c, env, job, *, interpreter, require_mlir):
        assert interpreter == state['execution_environment']['python']
        assert env['PYTHONPATH'] == '/registered/python'
        probes.append(interpreter)
        return observed
    monkeypatch.setattr(d.runtime, 'probe', probe)
    with pytest.raises(common.WorkflowError, match='restored execution AF differs') as error:
        with d.coordinate(cfg, job) as coordination:
            coordination.install_started = coordination.installed = True
            common.update_record(job/'result.json', runtime=deployed)
    assert len(probes) == 1
    assert error.value.code == 'DEPLOY_CLIENT_RESTORE_FAILED'
    assert [a for a, _ in calls].count('shutdown') == 2
    assert next(kwargs for a, kwargs in calls if a == 'start')['daemon_only']
    record = common.read(job/'result.json')
    assert record['runtime'] == deployed
    assert record['client_coordination']['error_code'] == 'DEPLOY_CLIENT_ENVIRONMENT_MISMATCH'
