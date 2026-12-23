import io
import sys
import urllib.request
from unittest.mock import Mock

import pytest

from afxx import ci_package, cli, common, jobs, query_views
from afxx.afx import platform
from afxx.environment import platform_sync as sync


@pytest.fixture
def snapshot():
    values = dict(cann_toolkit='20261209', cann_ops='20261209', python='3.11.15',
                  graph_autofusion={'source': 'pipeline', 'version': '3175'}, torch='2.10.0+cpu',
                  torch_npu='20261201', triton='3.6.0', triton_ascend='20261202')
    return {'environment.' + k: {'value': v, 'revision': 1} for k, v in values.items()}


def test_public_config_does_not_need_token(monkeypatch):
    opener = Mock()
    opener.open.return_value = io.BytesIO(b'{"schema_version":1,"ok":true,"data":{"a":1}}')
    monkeypatch.setattr(urllib.request, 'build_opener', lambda *_: opener)
    c = {'platform': dict(url='https://example.org', token_file='/nonexistent', agent_id='agent')}
    assert platform.environment_config(c) == {'a': 1}
    request = opener.open.call_args.args[0]
    assert request.full_url == 'https://example.org/api/environment-config'
    assert not request.has_header('Authorization')


@pytest.mark.parametrize('key,value', [('cann_ops', '20261210'), ('python', None), ('torch_npu', 'latest'),
                                       ('triton_ascend', '20260230'), ('graph_autofusion', {'version': '123'})])
def test_invalid_target(snapshot, key, value):
    snapshot['environment.' + key]['value'] = value
    with pytest.raises(common.WorkflowError):
        sync.plan(snapshot)


@pytest.fixture
def invoke(monkeypatch, snapshot):
    c = dict(connection={'environment': 'id2'}, python_env={}, runtime={'venv_dir': '/venv'})
    def config(path, scope, source, *, env_name):
        assert env_name == 'debug'
        return c
    monkeypatch.setattr(cli.workflow_config, 'config', config)
    monkeypatch.setattr(platform, 'environment_config', lambda _: snapshot)
    monkeypatch.setattr(jobs, 'local_preflight', lambda *_: None)
    monkeypatch.setattr(jobs, 'remote', lambda *_: {'version': '3.11.15'})
    monkeypatch.setattr(ci_package, 'preview', lambda _: {'confirmation': 'artifact'})
    monkeypatch.setattr(jobs, 'environment_update_check', lambda *_: {})
    monkeypatch.setattr(sync.update_client, 'confirm', lambda report, stop: stop)
    def run(*args):
        monkeypatch.setattr(sys, 'argv', ['afxx', 'debug', 'env', 'sync', *args])
        return cli.main()
    return run


def test_sync_stages(invoke, monkeypatch):
    submit = Mock(side_effect=[dict(state='success', job='update1'), dict(state='success', workflow_id='d', run=1)])
    monkeypatch.setattr(cli, '_submit_and_follow', submit)
    preview = invoke('--dry-run')
    submit.assert_not_called()
    assert query_views.operation_result({'data': preview})['data'] == preview
    result = invoke('--confirm-package', preview['ci_package']['confirmation'], '--stop-client')
    assert query_views.operation_result({'data': result})['data'] == result
    assert result['update_job_id'] == 'update1' and result['workflow_id'] == 'd'
    update, deploy = [call.args[2] for call in submit.call_args_list]
    assert update['client_shutdown'] and update['updates'] == dict(torch='2.10.0+cpu', torch_npu='20261201',
        triton='3.6.0', triton_ascend='3.6.0+dev20261202', cann='20261209', ops=True)
    assert deploy['command'] == 'deploy' and deploy['ci_package'] == preview['ci_package']
    assert not deploy['ignore_client']


def test_changed_snapshot_or_python_stops_before_update(invoke, snapshot, monkeypatch):
    monkeypatch.setattr(jobs, 'environment_update_check', lambda *_: pytest.fail('unexpected update'))
    token = invoke('--dry-run')['ci_package']['confirmation']
    snapshot['environment.torch_npu']['value'] = '20261202'
    with pytest.raises(common.WorkflowError) as changed:
        invoke('--confirm-package', token)
    assert changed.value.code == 'PACKAGE_CHANGED'
    snapshot['environment.python']['value'] = '3.11.16'
    with pytest.raises(common.WorkflowError) as mismatch:
        invoke('--dry-run')
    assert mismatch.value.code == 'PYTHON_VERSION_MISMATCH'


@pytest.mark.parametrize('phase', ['update', 'deploy'])
def test_sync_failure(invoke, monkeypatch, phase):
    responses = [common.WorkflowError('FAILED', 'failure', {'workflow_id': 'd'})]
    if phase == 'deploy':
        responses.insert(0, dict(state='success', job='update1'))
    submit = Mock(side_effect=responses)
    monkeypatch.setattr(cli, '_submit_and_follow', submit)
    with pytest.raises(common.WorkflowError) as error:
        invoke('--confirm-package', invoke('--dry-run')['ci_package']['confirmation'])
    assert submit.call_count == len(responses)
    if phase == 'deploy':
        assert error.value.data['update_job_id'] == 'update1' and error.value.data['workflow_id'] == 'd'


def test_mcp_sync_does_not_detach_between_stages(monkeypatch):
    pytest.importorskip('mcp')
    from test_mcp_tools import call
    from afxx import mcp_operations, mcp_server
    submit = Mock(return_value={'ok': True})
    monkeypatch.setattr(mcp_operations, 'submit', submit)
    call(mcp_server.create_server('/config'), 'afxx_run', dict(command='env sync', env_name='debug', arguments=['--dry-run']))
    assert submit.call_args.args[1] == ['debug', 'env', 'sync', '--config', '/config', '--dry-run']
