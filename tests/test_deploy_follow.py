"""Deploy follows remote logs without changing the remote task lifecycle."""
import shlex
import subprocess
import sys

import pytest

from afxx import cli, common, config, jobs


@pytest.fixture
def submitted(monkeypatch, tmp_path):
    monkeypatch.setattr(config, 'config', lambda *_: {
        'connection': {'environment': 'test-npu'},
        'local': {'state_dir': str(tmp_path)},
        'remote': {'state_dir': '/state'},
        'build': {'enable_mlir': False},
    })
    monkeypatch.setattr(jobs, 'local_preflight', lambda *a: None)
    monkeypatch.setattr(jobs, 'submit', lambda *a: {
        'job': 'deploy-test', 'remote': '/state/deploy-test', 'state': 'queued'})
    monkeypatch.setattr(sys, 'argv', ['afxx', 'deploy'])
    monkeypatch.setattr(jobs, 'query_job', lambda *a: {'state': 'success'})


def test_deploy_follows_logs_to_stderr(submitted, monkeypatch, capsys):
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        assert kwargs['stdout'] is sys.stderr
        assert kwargs['stderr'] is sys.stderr
        print('remote build log', file=kwargs['stdout'])
    monkeypatch.setattr(common, 'run', run)
    assert cli.main()['state'] == 'success'
    assert calls[0][:2] == ['npussh', 'test-npu']
    assert '/state/deploy-test follow deploy' in calls[0][2]
    output = capsys.readouterr()
    assert not output.out
    assert 'remote build log' in output.err


@pytest.mark.parametrize('option', ['--detach', '--dry-run'])
def test_deploy_can_return_without_following(submitted, monkeypatch, option):
    monkeypatch.setattr(sys, 'argv', ['afxx', 'deploy', option])
    monkeypatch.setattr(common, 'run', lambda *a, **kw: pytest.fail('must not follow'))
    assert cli.main()['state'] == 'queued'


def test_deploy_returns_remote_failure(submitted, monkeypatch):
    monkeypatch.setattr(common, 'run', lambda *a, **kw: None)
    monkeypatch.setattr(jobs, 'query_job', lambda *a: {
        'state': 'failed', 'error_code': 'BUILD_FAILED', 'error': 'link failed'})
    with pytest.raises(common.WorkflowError) as caught:
        cli.main()
    assert caught.value.code == 'BUILD_FAILED'
    assert str(caught.value) == 'link failed'


@pytest.mark.parametrize('exception,code', [
    (KeyboardInterrupt(), 'FOLLOW_INTERRUPTED'),
    (subprocess.CalledProcessError(1, 'npussh'), 'REMOTE_UNAVAILABLE'),
])
def test_follow_interruption_does_not_cancel_deploy(submitted, monkeypatch, exception, code):
    calls = []
    def run(*args, **kwargs):
        calls.append(args)
        raise exception
    monkeypatch.setattr(common, 'run', run)
    with pytest.raises(common.WorkflowError) as caught:
        cli.main()
    assert caught.value.code == code
    follow = caught.value.data['follow_command']
    argv = shlex.split(follow)
    assert argv[:2] == ['npussh', 'test-npu']
    assert shlex.split(argv[2]) == ['tail', '-n', '100', '-F', '--', '/state/deploy-test/job.log']
    assert follow in str(caught.value)
    assert len(calls) == 1


@pytest.mark.parametrize('state', ['success', 'failed'])
def test_env_check_waits_for_final_result(submitted, monkeypatch, capsys, state):
    monkeypatch.setattr(sys, 'argv', ['afxx', 'env', 'check'])
    monkeypatch.setattr(jobs, 'submit', lambda *a: pytest.fail('check must not create a task'))
    def check(c):
        if state == 'failed':
            raise common.WorkflowError('ENV_CHECK_FAILED', 'missing torch', {'state': state})
        return {'state': state}
    monkeypatch.setattr(jobs, 'environment_check', check)
    if state == 'success':
        assert cli.main()['state'] == 'success'
    else:
        with pytest.raises(common.WorkflowError) as caught:
            cli.main()
        assert caught.value.code == 'ENV_CHECK_FAILED'
        assert caught.value.data['state'] == 'failed'
    assert not capsys.readouterr().out



def test_env_check_rejects_dry_run(submitted, monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['afxx', 'env', 'check', '--dry-run'])
    with pytest.raises(common.WorkflowError, match='unrecognized arguments'):
        cli.main()


def test_init_follows_logs_after_submission(submitted, monkeypatch):
    from afxx import credentials
    monkeypatch.setattr(sys, 'argv', ['afxx', 'env', 'init'])
    monkeypatch.setattr(config, 'config', lambda *_: {
        'python_env': {}, 'connection': {'environment': 'test-npu'}})
    monkeypatch.setattr(jobs, 'submit_environment', lambda *a: {
        'job': 'ENV-INIT-test', 'remote': '/state/ENV-INIT-test', 'state': 'queued'})
    monkeypatch.setattr(credentials, 'complete_init', lambda c, j, data: data)
    calls = []
    monkeypatch.setattr(common, 'run', lambda args, **kw: calls.append(args))
    assert cli.main()['state'] == 'success'
    assert calls[0][:2] == ['npussh', 'test-npu']
    assert shlex.split(calls[0][2])[-3:] == ['/state/ENV-INIT-test', 'follow', 'init']
