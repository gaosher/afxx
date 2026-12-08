import copy
import hashlib
import json
import sys

import pytest
from afxx import query_views as v, cli, config, mcp_operations as op
from afxx.afx import platform


def test_execution_summary_is_bounded_and_full_is_lossless():
    raw = dict(exec_uuid='exec-0001', backend='af-mlir', log='L'*1000000,
               log_truncated=True, log_summary='E'*2000, env={'python':'3.11'},
               detail={'ascir_sources':['IR'*100000], 'shape_results':[
                   {'shape_index':0, 'error_summary':'bad'*1000, 'error_stage':'compile'}]},
               shapes=[{'shape_index':i, 'function_status':'fail'} for i in range(80)])
    before = copy.deepcopy(raw)
    result = v.execution(raw)
    assert 'detail' not in result and 'log' not in result
    assert len(result['shapes']) == result['returned_shape_count'] == 50 and result['shape_count'] == 80
    assert result['shapes_truncated'] and result['summary_truncated'] and result['log_truncated']
    assert result['shapes'][0]['error_stage'] == 'compile' and result['shapes'][0]['error_truncated']
    assert len(json.dumps(result)) < 15000
    assert v.execution(raw, full=True) == before and raw == before


def test_round_summary_counts_all_tasks_without_mutating_internal_result():
    raw = {'verification': {'round_no':1, 'tasks':[
        {'status':'done', 'result':'fail', 'function_status':'fail', 'fail_stage':'compile', 'detail':'x'*2000}
        for _ in range(2137)]}, 'regression': {'tasks':[{'status':'pending'}]}}
    result = v.issue_status(raw)
    assert result['verification']['task_count'] == 2137
    assert result['verification']['task_counts']['fail_stage'] == {'compile':2137}
    assert result['regression']['task_counts']['result'] == {'unknown':1}
    assert len(result['verification']['tasks']) == 2137
    assert all('detail' not in task and task['exec_uuid'] is None for task in result['verification']['tasks'])
    assert len(v.issue_status(raw, full=True)['verification']['tasks']) == 2137
    assert len(raw['verification']['tasks']) == 2137


@pytest.mark.parametrize('full', [False, True])
def test_execution_cli_full_option(platform_cfg, monkeypatch, capsys, full):
    monkeypatch.setattr(config,'config',lambda *args:platform_cfg)
    monkeypatch.setattr(platform,'execution_detail',lambda *a:dict(exec_uuid='exec-0001',detail={'ascir_sources':'large'},log='raw'))
    monkeypatch.setattr(sys,'argv',['afxx','case','execution','--exec-uuid','exec-0001']+(['--full'] if full else []))
    assert cli.cli() == 0
    data=json.loads(capsys.readouterr().out)['data']
    assert ('detail' in data) == full and ('log' in data) == full


@pytest.mark.parametrize('full', [False, True])
def test_issue_status_cli_full_option(platform_cfg, monkeypatch, capsys, full):
    monkeypatch.setattr(config,'config',lambda *args:platform_cfg)
    monkeypatch.setattr(platform,'poll',lambda *a,**kw:dict(verification={'tasks':[{'result':'pass', 'exec_uuid':'exec-0001', 'detail':'diagnostic'}]},regression=None))
    monkeypatch.setattr(sys,'argv',['afxx','verify','status','--issue-id','F001','--round-no','1','--include-tasks']+(['--full'] if full else []))
    assert cli.cli()==0
    data=json.loads(capsys.readouterr().out)['data']['verification']
    assert data['tasks'][0]['exec_uuid'] == 'exec-0001'
    assert ('detail' in data['tasks'][0]) == full


def test_operation_summary_keeps_outcome_and_query_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(op,'root',lambda:tmp_path)
    directory=tmp_path/hashlib.sha256(b'wait').hexdigest(); directory.mkdir()
    op.write(directory/'request.json',{'command':'verify wait','config':'/config'})
    original={'schema_version':1,'ok':True,'command':'verify wait',
              'data':{'issue_id':'F001','round_no':3,'passed':False,'state':'failed','failure_count':2137,
                      'verification':{'round_no':3,'counts':{'fail':2137},'tasks':['x'*10000]*2137}},'error':None}
    op.write(directory/'result.json',original)
    result=op.status('wait')['data']['result']
    assert result['data']['passed'] is False and result['data']['round_no']==3
    assert result['data']['verification']['counts']=={'fail':2137}
    assert 'tasks' not in result['data']['verification']
    assert len(json.dumps(result))<2000
    assert op.status('wait',full=True)['data']['result']==original
    assert json.loads((directory/'result.json').read_text())==original


def test_execution_marks_error_truncation_without_detail():
    result = v.execution({'shapes': [{'shape_index': 0, 'error_summary': 'x' * 1600},
                                    {'shape_index': 1, 'error_summary': 'short'}]})
    assert result['returned_shape_count'] == result['shape_count'] == 2
    assert not result['shapes_truncated']
    assert result['shapes'][0]['error_truncated']
    assert not result['shapes'][1]['error_truncated']


def test_joint_counts_preserve_correlations_and_whole_round_total():
    common = {'status': 'done', 'result': 'skip', 'function_status': 'runtime_fail'}
    tasks = [dict(common, fail_stage='fused_kernel') for _ in range(727)]
    tasks += [dict(common, fail_stage='worker') for _ in range(3)]
    result = v.issue_status({'verification': {'tasks': tasks}})['verification']
    assert result['task_count'] == 730
    assert result['task_counts']['result'] == {'skip': 730}
    assert result['task_joint_counts'] == [dict(common, fail_stage='fused_kernel', count=727),
                                          dict(common, fail_stage='worker', count=3)]


@pytest.mark.parametrize('state', ['queued', 'running', 'success', 'failed'])
def test_operation_completion_does_not_replace_business_state(tmp_path, monkeypatch, state):
    monkeypatch.setattr(op, 'root', lambda: tmp_path)
    directory = tmp_path / hashlib.sha256(b'operation').hexdigest()
    directory.mkdir()
    op.write(directory / 'request.json', {'command': 'deploy', 'config': '/config', 'input': {'arguments': ['deploy', '--workflow-id', 'F001']}})
    error = {'code': 'REMOTE_FAILURE', 'message': 'diagnostic ' * 200} if state == 'failed' else None
    raw = {'ok': state != 'failed', 'data': {'state': state, 'workflow_id': 'F001', 'run': 2}, 'error': error}
    op.write(directory / 'result.json', raw)
    data = op.status('operation')['data']
    assert data['state'] == 'completed'
    assert data['result']['data']['state'] == state
    assert data['result']['data']['workflow_id'] == 'F001'
    if error:
        assert data['result']['error']['code'] == error['code']
        assert data['result']['error']['message'] == error['message'][:1500]
        assert data['result']['error']['diagnostics_truncated']
    else:
        assert data['result']['error'] is None
    assert op.status('operation', full=True)['data']['result'] == raw


def test_sections_page_unicode_losslessly_and_isolate_nested_ascir():
    raw = {'exec_uuid': 'exec-0001', 'log': '错误\n' * 100,
           'detail': {'contexts': {'execution': {'ascir_sources': ['IR' * 300]}},
                      'diagnostics': {'error': 'bad' * 200}}, 'log_truncated': True}
    original = copy.deepcopy(raw)
    assert set(v.execution(raw)['available_sections']) == {'logs', 'ascir', 'diagnostics'}
    for section in ('logs', 'ascir', 'diagnostics'):
        chunks, offset = [], 0
        while True:
            page = v.execution(raw, section=section, offset=offset, limit=31)
            assert page['returned_chars'] == len(page['content']) <= 31
            assert page['log_truncated'] is True
            chunks.append(page['content'])
            offset = page['next_offset']
            if offset is None:
                break
        text = ''.join(chunks)
        if section == 'logs':
            assert text == raw['log']
        else:
            parsed = json.loads(text)
            if section == 'ascir':
                assert parsed == {'detail.contexts.execution.ascir_sources': ['IR' * 300]}
            else:
                assert 'ascir_sources' not in text and parsed['diagnostics']['error'] == 'bad' * 200
    assert raw == original


def test_section_missing_and_end_offset_are_explicit():
    assert v.execution({})['available_sections'] == []
    page = v.execution({}, section='logs')
    assert not page['available'] and page['content'] == '' and page['next_offset'] is None
    page = v.execution({'log': 'abc'}, section='logs', offset=3)
    assert page['available'] and page['content'] == '' and page['next_offset'] is None


@pytest.mark.parametrize('kwargs', [dict(full=True, section='logs'), dict(offset=0),
    dict(limit=20), dict(section='logs', offset=-1), dict(section='logs', limit=0),
    dict(section='logs', limit=65537), dict(section='bad')])
def test_invalid_execution_section_query(kwargs):
    with pytest.raises(ValueError):
        v.execution({}, **kwargs)


def test_section_cli_validates_before_platform_request(platform_cfg, monkeypatch, capsys):
    monkeypatch.setattr(config, 'config', lambda *args: platform_cfg)
    calls = []
    monkeypatch.setattr(platform, 'execution_detail', lambda *a: calls.append(a) or {'log': 'abcdef'})
    base = ['afxx', 'case', 'execution', '--exec-uuid', 'exec-0001']
    monkeypatch.setattr(sys, 'argv', base + ['--offset', '2'])
    assert cli.cli() != 0 and not calls
    capsys.readouterr()
    monkeypatch.setattr(sys, 'argv', base + ['--section', 'logs', '--offset', '2', '--limit', '3'])
    assert cli.cli() == 0
    data = json.loads(capsys.readouterr().out)['data']
    assert data['content'] == 'cde' and data['next_offset'] == 5


def test_issue_status_non_pass_seeds_are_complete_and_deduplicated():
    tasks = [
        {'case_key': 'A', 'status': 'done', 'result': 'fail'},
        {'case_key': 'A', 'status': 'done', 'result': 'skip'},
        {'case_key': 'B', 'status': 'done', 'result': 'invalid'},
        {'case_key': 'C', 'status': 'invalid'},
        {'case_key': 'D', 'status': 'cancelled'},
        {'case_key': 'P', 'status': 'done', 'result': 'pass'},
        {'case_key': 'Q', 'status': 'pending'},
        {'case_key': 'R', 'status': 'leased'},
    ]
    raw = {'outcome': 'passed', 'terminal': True,
           'verification': {'outcome': 'passed', 'tasks': tasks}}
    result = v.issue_status(raw)
    assert result['outcome'] == 'passed'
    assert result['verification']['non_pass_seeds'] == ['A', 'B', 'C', 'D']
    assert result['verification']['task_count'] == 8
    assert result['verification']['task_counts']['result']['fail'] == 1
    assert len(result['verification']['tasks']) == len(tasks)


def test_issue_status_fetches_tasks_by_default(platform_cfg, monkeypatch, capsys):
    monkeypatch.setattr(config, 'config', lambda *args: platform_cfg)
    def poll(*args, **kwargs):
        assert kwargs == {'include_tasks': True}
        return {'verification': {'tasks': [{'case_key': 'S', 'status': 'done', 'result': 'skip'}]}}
    monkeypatch.setattr(platform, 'poll', poll)
    monkeypatch.setattr(sys, 'argv', ['afxx', 'verify', 'status', '--issue-id', 'F001', '--round-no', '1'])
    assert cli.cli() == 0
    assert json.loads(capsys.readouterr().out)['data']['verification']['non_pass_seeds'] == ['S']


def test_verify_summary_keeps_execution_identity_in_both_rounds():
    tasks = [
        dict(task_id=1, case_key='A', backend='af-mlir', npu_arch='arch', status='done', result='fail',
             exec_uuid='exec-0001', detail='large diagnostic', attempts=[{'log': 'large'}]),
        dict(task_id=2, case_key='A', backend='af-legacy', status='pending', result=None, exec_uuid=None),
        dict(task_id=3, case_key='B', status='done', result='pass', exec_uuid='exec-0002'),
    ]
    raw = dict(verification=dict(round_no=1, tasks=tasks), regression=dict(round_no=2, tasks=tasks[:1]))
    before = copy.deepcopy(raw)
    result = v.issue_status(raw)
    for name in ('verification', 'regression'):
        assert result[name]['round_no'] == raw[name]['round_no']
        assert [(t['task_id'], t['exec_uuid'], t['result']) for t in result[name]['tasks']] == [
            (t['task_id'], t['exec_uuid'], t['result']) for t in raw[name]['tasks']]
        assert all('detail' not in t and 'attempts' not in t for t in result[name]['tasks'])
    assert raw == before
    assert v.issue_status(raw, full=True) == before


def test_platform_summary_omits_history_preserves_health_and_full():
    raw = dict(online_clients=1, executions_24h=10, pending_uploads=0,
               retest_queue={}, latest_afx_version='0.13.8', users=[{'user_id':'owner'}],
               hourly=[{'hour':1}], db_bytes={'total':123}, clients=[{
                   'client_id':39, 'display_name':'npu', 'user_id':'owner', 'online':True,
                   'last_heartbeat_at':123, 'daemon_state':'stopped', 'afx_version':'0.13.8',
                   'backend_versions':{'torch_npu':'version'}, 'npu_arch':'A2A3',
                   'npu_used':None, 'npu_total':None, 'busy':0, 'pending_uploads':0,
                   'blocked_tasks':2, 'last_24h':{'fail':2}, 'machine_id':'machine',
                   'hostname':'host', 'client_home':'/home/user', 'devices':[0,1],
                   'card_count':2, 'runtime':[{'state':'idle', 'age':80000, 'versions':{'hash':'x'*1000}}],
                   'runtime_at':1, 'daemon_state_at':2, 'last_seen_at':3,
                   'update_status':{'state':'succeeded','version':'old'}, 'workload_controls':{},
                   'workload_states':{'fuzz':{'state':'stopped','request_id':'old'},
                                      'retest':{'state':'running','request_id':'new', 'activity':{
                                          'phase':'claiming','unavailable':['triton-npu'],
                                          'supported':['af-mlir'], 'at':123}}}}])
    before = copy.deepcopy(raw)
    result = v.platform_summary(raw)
    row = result['clients'][0]
    assert row['online'] is True and row['daemon_state'] == 'stopped'
    assert row['workload_states'] == {'fuzz':{'state':'stopped'}, 'retest':{
        'state':'running', 'activity':{'phase':'claiming','unavailable':['triton-npu']}}}
    assert row['npu_used'] is None and row['npu_total'] is None
    assert row['blocked_tasks'] == 2 and row['last_24h'] == {'fail':2}
    for key in ('runtime','machine_id','hostname','client_home','devices','card_count',
                'runtime_at','daemon_state_at','last_seen_at','update_status','workload_controls'):
        assert key not in row
    assert 'hourly' not in result and 'db_bytes' not in result
    assert result['users'] == raw['users'] and result['full_available']
    assert v.platform_summary(raw, full=True) == before and raw == before


@pytest.mark.parametrize('update_state', ['running','failed','unknown'])
def test_platform_summary_retains_pending_controls_and_errors(update_state):
    source = {'client_id':1, 'online':False, 'update_status':{
        'state':update_state, 'error':'download failed'},
        'target_afx_version':'next', 'target_daemon_state':'running',
        'workload_controls':{'retest':{'state':'pending','request_id':'request'}},
        'workload_states':{'retest':{'state':'failed','error':'cannot start',
                                    'activity':{'phase':'blocked','error_code':'ENV_INVALID'}}}}
    row = v.platform_summary({'clients':[source]})['clients'][0]
    assert row == source
    assert 'npu_used' not in row


def test_platform_summary_empty_clients():
    assert v.platform_summary({'clients':[]}) == {'clients':[], 'full_available':True}


@pytest.mark.parametrize('full', [False, True])
@pytest.mark.parametrize('scope', ['mine', 'all'])
def test_platform_summary_cli(platform_cfg, monkeypatch, capsys, full, scope):
    raw = {'clients':[{'client_id':1,'runtime':[{'state':'idle'}]}], 'hourly':[1]}
    monkeypatch.setattr(config, 'config', lambda *args: platform_cfg)
    def api(c, method, path):
        assert method == 'GET' and path == '/api/ops/summary?scope=' + scope
        return raw
    monkeypatch.setattr(platform, 'call', api)
    monkeypatch.setattr(sys, 'argv', ['afxx','platform','summary','--scope',scope] + (['--full'] if full else []))
    assert cli.cli() == 0
    assert json.loads(capsys.readouterr().out)['data'] == (raw if full else {
        'clients':[{'client_id':1}], 'full_available':True})
