import asyncio
import copy
import json
import sys

import pytest

from afxx import cli, config, query_views
from afxx.afx import platform


@pytest.fixture
def report():
    def task(result, uuid='exec-1234'):
        return dict(task_id=1, case_key='seed', backend='af-mlir', result=result,
                    status='done', exec_uuid=uuid, detail={'error': 'diagnostic'})
    return dict(outcome='running', verification=dict(round_no=1, outcome='running',
        tasks=[task('pass'), task('fail'), task('fail', None), task('skip'), task('invalid')]),
        regression=dict(round_no=2, kind='regression', outcome='running',
        tasks=[task('fail', ''), task('unknown'), task('pass')]))


@pytest.mark.parametrize('full', [False, True])
@pytest.mark.parametrize('regression', ['present', 'absent', 'all_pass'])
def test_non_pass_preserves_round_metadata_and_missing_executions(report, full, regression):
    if regression == 'absent':
        report['regression'] = None
    if regression == 'all_pass':
        for rnd in (report['verification'], report['regression']):
            rnd['tasks'] = [t for t in rnd['tasks'] if t['result'] == 'pass']
    before = copy.deepcopy(report)
    baseline = query_views.issue_status(report, full=full)
    actual = query_views.issue_status(report, full=full, non_pass=True)
    assert actual['outcome'] == baseline['outcome']
    for source in ('verification', 'regression'):
        if baseline[source] is None:
            assert actual[source] is None
            continue
        assert {k: v for k, v in actual[source].items() if k != 'tasks'} == {
            k: v for k, v in baseline[source].items() if k != 'tasks'}
        expected = [t for t in baseline[source]['tasks'] if t['result'] != 'pass']
        assert len(actual[source]['tasks']) == len(expected)
        for task, original in zip(actual[source]['tasks'], expected):
            assert task == dict(original, source=source, exec_uuid=original.get('exec_uuid'),
                                execution_missing=not bool(original.get('exec_uuid')))
    assert report == before


def test_non_pass_missing_uuid_field_is_returned():
    raw = {'verification': {'tasks': [{'case_key': 'seed', 'result': 'fail'}]}, 'regression': None}
    task = query_views.issue_status(raw, non_pass=True)['verification']['tasks'][0]
    assert task['exec_uuid'] is None and task['execution_missing'] is True


@pytest.mark.parametrize('full', [False, True])
@pytest.mark.parametrize('non_pass', [False, True])
def test_cli_non_pass(platform_cfg, report, monkeypatch, capsys, full, non_pass):
    monkeypatch.setattr(config, 'config', lambda *a: platform_cfg)
    calls = []
    def poll(c, issue, round_no, **kwargs):
        calls.append((issue, round_no, kwargs))
        return report
    monkeypatch.setattr(platform, 'poll', poll)
    monkeypatch.setattr(sys, 'argv', ['afxx', 'verify', 'status', '--issue-id', 'F001', '--round-no', '1',
        *(['--full'] if full else []), *(['--non-pass'] if non_pass else [])])
    assert cli.cli() == 0
    assert json.loads(capsys.readouterr().out)['data'] == query_views.issue_status(report, full=full, non_pass=non_pass)
    assert calls == [('F001', 1, {'include_tasks': True})]


@pytest.mark.parametrize('non_pass', [None, False, True])
def test_mcp_non_pass_forwarding(monkeypatch, non_pass):
    pytest.importorskip('mcp')
    from afxx import mcp_server as m
    async def invoke(args):
        assert args == ['verify', 'status', '--config', '/test-config', '--issue-id', 'F001', '--round-no', '1', '--full',
                        *(['--non-pass'] if non_pass else [])]
        return 0, json.dumps({'ok': True, 'data': {}, 'error': None})
    monkeypatch.setattr(m, 'invoke', invoke)
    args = dict(action='status', issue_id='F001', round_no=1, full=True)
    if non_pass is not None:
        args['non_pass'] = non_pass
    result = asyncio.run(m.create_server('/test-config')._tool_manager.call_tool('afxx_verify', args))
    assert not result.isError


@pytest.mark.parametrize('action', ['submit', 'wait'])
def test_mcp_non_pass_rejected_for_other_actions(monkeypatch, action):
    pytest.importorskip('mcp')
    from afxx import mcp_server as m
    async def forbidden(*a):
        pytest.fail('must not execute CLI')
    monkeypatch.setattr(m, 'invoke', forbidden)
    result = asyncio.run(m.create_server()._tool_manager.call_tool('afxx_verify',
        dict(action=action, issue_id='F001', non_pass=True)))
    assert result.structuredContent['error']['code'] == 'INVALID_ARGUMENT'


@pytest.mark.parametrize('full', [False, True])
def test_non_pass_includes_skip_and_terminal_missing_results(full):
    rows = [
        {'task_id':1,'case_key':'pass','result':'pass','status':'done'},
        {'task_id':2,'case_key':'fail','result':'fail','status':'done'},
        {'task_id':3,'case_key':'no-af','result':'skip','status':'done','exec_uuid':None},
        {'task_id':4,'case_key':'invalid','result':'invalid','status':'done'},
        {'task_id':5,'case_key':'cancelled','result':None,'status':'cancelled'},
        {'task_id':6,'case_key':'invalid-no-result','status':'invalid'},
        {'task_id':7,'case_key':'pending','result':None,'status':'pending'},
        {'task_id':8,'case_key':'running','status':'running'},
        {'task_id':9,'case_key':'leased','result':'','status':'leased'},
        {'task_id':10,'case_key':'unknown','result':'unknown','status':'done'},
    ]
    raw={'verification':{'tasks':rows},'regression':{'tasks':copy.deepcopy(rows)}}
    baseline=query_views.issue_status(raw,full=full)
    out=query_views.issue_status(raw,full=full,non_pass=True)
    for source in ('verification','regression'):
        assert [t['task_id'] for t in out[source]['tasks']]==[2,3,4,5,6,10]
        assert all(t['source']==source and t['execution_missing'] for t in out[source]['tasks'])
        assert {k:v for k,v in out[source].items() if k!='tasks'}=={k:v for k,v in baseline[source].items() if k!='tasks'}
        if not full:
            assert set(out[source]['non_pass_seeds'])=={t['case_key'] for t in out[source]['tasks']}


def test_old_failed_only_cli_is_rejected(monkeypatch, capsys):
    monkeypatch.setattr(sys,'argv',['afxx','verify','status','--issue-id','F001','--round-no','1','--failed-only'])
    monkeypatch.setattr(platform,'poll',lambda *a,**kw:pytest.fail('must not query'))
    assert cli.cli()==2
    assert json.loads(capsys.readouterr().out)['error']['code']=='INVALID_ARGUMENT'


def test_old_failed_only_mcp_is_rejected(monkeypatch):
    pytest.importorskip('mcp')
    from afxx import mcp_server as m
    async def forbidden(*args):pytest.fail('must not invoke')
    monkeypatch.setattr(m,'invoke',forbidden)
    with pytest.raises(Exception,match='validation'):
        asyncio.run(m.create_server()._tool_manager.call_tool('afxx_verify',
            {'action':'status','issue_id':'F001','round_no':1,'failed_only':True}))
