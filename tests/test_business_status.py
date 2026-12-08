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
    args = dict(workflow_id='repair', run=2)
    if state == 'failed': args['full'] = True
    assert value['next_query'] == (None if state == 'success' else dict(command='deploy status', arguments=args))
    converted = mcp_server.tool_result(value).structuredContent
    assert converted['data'] == value['data'] and converted['summary'] == value['summary']
    assert converted['next_query'] == (None if state == 'success' else dict(tool='afxx_deploy', arguments=dict(args, action='status')))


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
    assert value['next_query'] is None
    data['failed_seeds'] = ['seed']
    assert cli.response('replay-status', data)['summary']['outcome'] == 'failed'


def test_submission_and_unknown_do_not_pass():
    value = cli.response('issue-submit-verify', dict(state='submitted', issue_id='F001', round_no=3))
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
    assert value['next_query']['arguments']['non_pass']
    data['verification']['tasks'] = [{'result': 'skip'}]
    assert cli.response('verify-status', data)['summary']['outcome'] == 'running'
    data.update(state='passed', terminal=True, awaiting_regression=True)
    assert cli.response('verify-status', data)['summary'] == dict(
        phase='regression', outcome='running', terminal=False, reason='awaiting_regression')


@pytest.mark.parametrize('full', [False, True])
@pytest.mark.parametrize('command,data,expected', [
    ('deploy', dict(workflow_id='repair', run=4, state='running'), 'running'),
    ('deploy', dict(workflow_id='repair', run=4, state='failed'), 'failed'),
    ('issue submit-verify', dict(issue_id='F001', round_no=2, state='submitted'), 'pending'),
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
        assert value['next_query'] is None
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
    value = cli.response('deploy-status', data)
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


@pytest.mark.parametrize('action,data', [
    ('start', {'state':'idle','daemon_running':True}),
    ('restart', {'state':'running','daemon_running':True}),
    ('stop', {'state':'idle','daemon_running':True}),
    ('shutdown', {'state':'stopped','daemon_running':False})])
def test_completed_client_does_not_poll_receipt(action, data):
    result={'ok':True,'command':'client '+action,'data':data,'error':None}
    payload={'ok':True,'command':'mcp operation','data':{
        'state':'completed','command':'client '+action,'operation_id':'op','result':result},'error':None}
    out=mcp_server.tool_result(payload).structuredContent
    assert out['summary']['terminal'] and out['summary']['outcome']=='passed'
    assert out['next_query'] is None


@pytest.mark.parametrize('command,context,tool,args', [
    ('deploy', {'workflow_id':'repair'}, 'afxx_deploy', {'action':'list','workflow_id':'repair'}),
    ('issue submit-verify', {'issue_id':'F001'}, 'afxx_run', {'command':'issue detail','arguments':['--issue-id','F001']}),
    ('client restart', {}, 'afxx_client', {'action':'status'})])
def test_lost_worker_queries_business_not_receipt(command, context, tool, args):
    payload=b.enrich({'ok':True,'command':'mcp operation','data':{
        'state':'unknown','operation_id':'op','command':command},'error':None}, context)
    out=mcp_server.tool_result(payload).structuredContent
    assert out['summary']['outcome']=='unknown'
    assert out['next_query']=={'tool':tool,'arguments':args}


@pytest.mark.parametrize('command,args,tool,expected', [
    ('replay status',{'workflow_id':'w','run':1},'afxx_replay',{'action':'status','workflow_id':'w','run':1}),
    ('verify status',{'issue_id':'F001','round_no':2,'non_pass':True},'afxx_verify',{'action':'status','issue_id':'F001','round_no':2,'non_pass':True}),
    ('env status',{'job_id':'ENV-INIT-123'},'afxx_run',{'command':'env status','arguments':['--job-id','ENV-INIT-123']}),
    ('test status',{'workflow_id':'w','run':1,'full':True},'afxx_run',{'command':'test status','arguments':['--workflow-id','w','--run','1','--full']})])
def test_mcp_query_targets_validate_and_keep_config(monkeypatch, command, args, tool, expected):
    from test_mcp_tools import call
    payload={'next_query':{'command':command,'arguments':dict(args,config='/custom')}}
    before=copy.deepcopy(payload)
    target=b.mcp_next_query(payload)['next_query']
    assert target=={'tool':tool,'arguments':dict(expected,config='/custom')}
    assert payload==before
    async def invoke(argv):
        import json
        return 0,json.dumps({'ok':True,'command':command,'data':{},'error':None})
    monkeypatch.setattr(mcp_server,'invoke',invoke)
    assert not call(mcp_server.create_server(),target['tool'],target['arguments']).isError


def test_terminal_verify_has_no_followup_and_no_ids_do_not_guess():
    out=b.enrich({'ok':True,'command':'verify status','data':{
        'issue_id':'F001','round_no':1,'state':'passed','terminal':True},'error':None})
    assert out['next_query'] is None
    out=b.enrich({'ok':True,'command':'mcp operation','data':{
        'state':'unknown','command':'env init','operation_id':'op'},'error':None})
    assert out['next_query'] is None and out['summary']['outcome']=='unknown'



def test_diagnostic_reads_do_not_recommend_themselves_again():
    status=cli.response('client-status', {'state':'idle','daemon_running':True})
    assert status['next_query'] is None
    context=b.context_from_arguments(['--workflow-id','repair','--run','2','--full'])
    deploy=cli.response('deploy-status', {'workflow_id':'repair','run':2,'state':'failed'},context=context)
    assert deploy['next_query'] is None and deploy['summary']['outcome']=='failed'
    verify=cli.response('verify-status', {'issue_id':'F001','round_no':1,'state':'failed','terminal':True},
                        context=b.context_from_arguments(['--non-pass']))
    assert verify['next_query'] is None


def test_client_failure_points_to_status_not_receipt():
    result={'ok':False,'command':'client restart','data':None,'error':{'code':'CONTROL_FAILED','message':'missing socket'}}
    value=b.enrich({'ok':True,'command':'mcp operation','data':{
        'state':'completed','command':'client restart','operation_id':'op','result':result},'error':None},
        {'config':'/custom'})
    out=mcp_server.tool_result(value).structuredContent
    assert out['summary']['outcome']=='failed'
    assert out['next_query']=={'tool':'afxx_client','arguments':{'action':'status','config':'/custom'}}
