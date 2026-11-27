"""AFX updates preserve client intent and restart only verified environments."""
import pytest
from afxx import common, deploy_client
from afxx.environment import python as env
from test_deploy_client import setup as setup


@pytest.mark.parametrize('initial', ['running', 'idle', 'stopped'])
@pytest.mark.parametrize('outcome', ['success', 'preflight_failed', 'rolled_back', 'rollback_failed'])
def test_update_client_restoration(cfg, setup, monkeypatch, tmp_path, initial, outcome):
    job, state, calls, _ = setup
    # Environment updates coordinate without a deploy flag.
    common.write(job/'request.json', {})
    state.update(state=initial, daemon_running=initial != 'stopped')
    marker = tmp_path/'environment.json'
    common.write(marker, {'state': 'ready'})
    monkeypatch.setattr(env, 'state_path', lambda c: marker)
    def execute(c, target, mode, component):
        assert any(a == 'stop' for a, _ in calls) == (initial != 'stopped')
        assert component == {'afx': 'latest'}
        common.write(marker, {'state': 'invalid' if outcome == 'rollback_failed' else 'ready'})
        if outcome != 'success':
            raise RuntimeError(outcome)
        return 0
    monkeypatch.setattr(env, 'execute_environment', execute)
    if outcome == 'success':
        assert env.execute(cfg, job, 'update', {'afx': 'latest'}) == 0
    else:
        with pytest.raises(RuntimeError, match=outcome):
            env.execute(cfg, job, 'update', {'afx': 'latest'})
    starts = [kw for action, kw in calls if action == 'start']
    assert bool(starts) == (initial != 'stopped' and outcome != 'rollback_failed')
    if starts:
        assert starts[0]['home'] == state['home']
        assert starts[0]['daemon_only'] == (initial == 'idle')
        assert starts[0]['environment_override']['ASCEND_HOME_PATH'] == state['execution_environment']['env']['ASCEND_HOME_PATH']
    if outcome != 'success':
        assert common.read(job/'result.json')['state'] == 'failed'


@pytest.mark.parametrize('mode,component', [('init', None), ('update', {}), ('update', {'torch_npu': 'latest'})])
def test_other_operations_do_not_stop_client(cfg, tmp_path, monkeypatch, mode, component):
    monkeypatch.setattr(deploy_client, 'coordinate', lambda *a, **kw: pytest.fail('unexpected client coordination'))
    monkeypatch.setattr(env, 'execute_environment', lambda *a: 0)
    assert env.execute(cfg, tmp_path, mode, component) == 0


def test_stop_failure_aborts_upgrade(cfg, setup, monkeypatch):
    job, _, _, _ = setup
    control = deploy_client.launcher.control
    def fail(c, action, **kw):
        if action == 'stop':
            raise RuntimeError('stop timeout')
        return control(c, action, **kw)
    monkeypatch.setattr(deploy_client.launcher, 'control', fail)
    monkeypatch.setattr(env, 'execute_environment', lambda *a: pytest.fail('must not update'))
    with pytest.raises(RuntimeError, match='stop timeout'):
        env.execute(cfg, job, 'update', {'afx': 'latest'})


def test_restore_failure_does_not_report_success(cfg, setup, monkeypatch):
    job, _, _, _ = setup
    control = deploy_client.launcher.control
    def fail(c, action, **kw):
        if action == 'start':
            raise RuntimeError('start failed')
        return control(c, action, **kw)
    monkeypatch.setattr(deploy_client.launcher, 'control', fail)
    monkeypatch.setattr(env, 'execute_environment', lambda *a: 0)
    with pytest.raises(common.WorkflowError):
        env.execute(cfg, job, 'update', {'afx': 'latest'})
    assert common.read(job/'result.json')['state'] == 'failed'
    assert common.read(job/'result.json')['client_coordination']['state'] == 'restore_failed'
