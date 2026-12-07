"""Business conclusions and read-only handoff are independent of transport state."""
import copy
import hashlib

import pytest
from afxx import business_status as b, cli, mcp_operations, mcp_server


@pytest.mark.parametrize('state,outcome,terminal', [
    ('queued', 'pending', False), ('running', 'running', False),
    ('success', 'passed', True), ('failed', 'failed', True), ('unknown', 'unknown', False)])
def test_deploy_cli_mcp_agree_without_altering_data(state, outcome, terminal):
    data = dict(workflow_id='repair', run=2, state=state, phase='build')
    saved = copy.deepcopy(data)
    value = cli.response('deploy-status', data)
    assert value['ok'] and value['data'] == saved and data == saved
    assert value['summary']['outcome'] == outcome and value['summary']['terminal'] is terminal
    assert value['next_query'] == dict(command='deploy status', arguments=dict(workflow_id='repair', run=2))
    assert mcp_server.tool_result(value).structuredContent == value


def test_installed_but_restore_failed_is_blocked():
    data = dict(workflow_id='repair', run=2, state='failed', phase='build', installation_state='verified',
                client_coordination={'state': 'restore_failed'}, error_code='DEPLOY_CLIENT_RESTORE_FAILED')
    value = cli.response('deploy-status', data, context={'config': '/custom.yaml'})
    assert value['ok']
    assert value['summary'] == dict(phase='restore_client', outcome='blocked', terminal=True, reason='client_restore_failed')
    assert value['next_query'] == dict(command='client status', arguments={'config': '/custom.yaml'})


def test_replay_collection_is_not_accuracy_pass():
    data = dict(workflow_id='repair', run=1, state='success', counts={}, batch={'complete': True})
    value = cli.response('replay-status', data)
    assert value['summary']['terminal'] and value['summary']['outcome'] == 'unknown'
    assert value['next_query']['arguments'] == dict(workflow_id='repair', run=1)
    data['failed_seeds'] = ['seed']
    assert cli.response('replay-status', data)['summary']['outcome'] == 'failed'


def test_submission_and_unknown_do_not_pass():
    value = cli.response('verify-submit', dict(state='submitted', issue_id='F001', round_no=3))
    assert value['summary']['outcome'] == 'pending' and not value['summary']['terminal']
    assert value['next_query'] == dict(command='verify status', arguments=dict(issue_id='F001', round_no=3))
    from afxx.common import WorkflowError
    value = cli.response('verify-status', error=WorkflowError('PLATFORM_UNAVAILABLE', 'offline'),
                         context=dict(issue_id='F001', round_no=3, config='/custom.yaml'))
    assert value['summary']['outcome'] == 'unknown' and not value['summary']['terminal']
    assert value['next_query']['arguments'] == dict(issue_id='F001', round_no=3, config='/custom.yaml')


def test_verification_failure_while_others_running():
    data = dict(issue_id='F001', round_no=1, state='running', terminal=False,
                verification={'tasks': [{'result': 'fail'}]}, regression=None)
    value = cli.response('verify-status', data)
    assert value['ok'] and value['summary']['outcome'] == 'failed' and not value['summary']['terminal']
    assert value['next_query']['arguments']['failed_only']
    data['verification']['tasks'] = [{'result': 'skip'}]
    assert cli.response('verify-status', data)['summary']['outcome'] == 'running'
    data.update(state='passed', terminal=True, awaiting_regression=True)
    assert cli.response('verify-status', data)['summary'] == dict(
        phase='regression', outcome='running', terminal=False, reason='awaiting_regression')


@pytest.mark.parametrize('full', [False, True])
@pytest.mark.parametrize('command,data,expected', [
    ('deploy', dict(workflow_id='repair', run=4, state='running'), 'running'),
    ('deploy', dict(workflow_id='repair', run=4, state='failed'), 'failed'),
    ('verify submit', dict(issue_id='F001', round_no=2, state='submitted'), 'pending'),
    ('env init', dict(job_id='ENV-INIT-123', state='queued', task_type='init'), 'pending'),
    ('deploy', None, 'unknown')])
def test_completed_operation_uses_business_result(tmp_path, monkeypatch, command, data, expected, full):
    monkeypatch.setattr(mcp_operations, 'root', lambda: tmp_path)
    directory = tmp_path / hashlib.sha256(b'op-1').hexdigest()
    directory.mkdir()
    request = dict(command=command, config='/custom.yaml', input={'arguments': []})
    result = dict(ok=True, command=command, data=data, error=None)
    mcp_operations.write(directory / 'request.json', request)
    mcp_operations.write(directory / 'result.json', result)
    value = mcp_operations.status('op-1', full=full)
    assert value['data']['state'] == 'completed'
    assert value['summary']['outcome'] == expected
    if data:
        assert value['next_query']['arguments']['config'] == '/custom.yaml'
    else:
        assert value['next_query'] == dict(tool='afxx_operation_status', arguments={'operation_id': 'op-1'})
    assert __import__('json').loads((directory / 'result.json').read_text()) == result


def test_pending_operation_next_query():
    value = b.enrich(dict(ok=True, command='mcp operation', data={'state':'pending', 'operation_id':'op'}, error=None))
    assert value['summary']['outcome'] == 'pending' and not value['summary']['terminal']
    assert value['next_query'] == dict(tool='afxx_operation_status', arguments={'operation_id':'op'})


def test_arguments_context_and_missing_run_do_not_guess_latest():
    context = b.context_from_arguments(['deploy','--workflow-id=repair','--config','/custom.yaml'])
    value = b.enrich(dict(ok=True, command='deploy', data={'state':'unknown'}, error=None), context)
    assert value['next_query'] == dict(command='deploy list', arguments=context)


def test_dry_run_is_not_a_pass():
    value = cli.response('deploy', dict(state='success', dry_run=True, workflow_id='r', run=1))
    assert value['summary']['outcome'] == 'unknown' and value['summary']['reason'] == 'not_executed'


def test_full_job_restore_failure_and_summary_agree():
    data = dict(job_id='job', task_type='deploy', state='failed',
                details={'result.json': {'client_coordination': {'state':'restore_failed'}}})
    value = cli.response('status', data)
    assert value['summary']['outcome'] == 'blocked' and value['next_query']['command'] == 'client status'


def test_completed_operation_business_failure_in_text():
    payload = dict(ok=True, command="mcp operation", data={"state":"completed", "operation_id":"op",
        "command":"deploy", "result":{"ok":False,"command":"deploy","data":{
            "workflow_id":"repair","run":1,"state":"failed"},"error":{"code":"BUILD_FAILED","message":"compile"}}}, error=None)
    result = mcp_server.tool_result(payload)
    assert not result.isError  # The read succeeded; the deployment did not.
    assert result.structuredContent["summary"]["outcome"] == "failed"
    assert "outcome=failed" in result.content[0].text
    assert "terminal=true" in result.content[0].text
