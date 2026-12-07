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
@pytest.mark.parametrize('regression', ['present', 'absent', 'no_failures'])
def test_failed_only_preserves_round_metadata_and_missing_executions(report, full, regression):
    if regression == 'absent':
        report['regression'] = None
    if regression == 'no_failures':
        for rnd in (report['verification'], report['regression']):
            rnd['tasks'] = [t for t in rnd['tasks'] if t['result'] != 'fail']
    before = copy.deepcopy(report)
    baseline = query_views.issue_status(report, full=full)
    actual = query_views.issue_status(report, full=full, failed_only=True)
    assert actual['outcome'] == baseline['outcome']
    for source in ('verification', 'regression'):
        if baseline[source] is None:
            assert actual[source] is None
            continue
        assert {k: v for k, v in actual[source].items() if k != 'tasks'} == {
            k: v for k, v in baseline[source].items() if k != 'tasks'}
        expected = [t for t in baseline[source]['tasks'] if t['result'] == 'fail']
        assert len(actual[source]['tasks']) == len(expected)
        for task, original in zip(actual[source]['tasks'], expected):
            assert task == dict(original, source=source, exec_uuid=original.get('exec_uuid'),
                                execution_missing=not bool(original.get('exec_uuid')))
    assert report == before


def test_failed_only_missing_uuid_field_is_returned():
    raw = {'verification': {'tasks': [{'case_key': 'seed', 'result': 'fail'}]}, 'regression': None}
    task = query_views.issue_status(raw, failed_only=True)['verification']['tasks'][0]
    assert task['exec_uuid'] is None and task['execution_missing'] is True


@pytest.mark.parametrize('full', [False, True])
@pytest.mark.parametrize('failed_only', [False, True])
def test_cli_failed_only(platform_cfg, report, monkeypatch, capsys, full, failed_only):
    monkeypatch.setattr(config, 'config', lambda *a: platform_cfg)
    calls = []
    def poll(c, issue, round_no, **kwargs):
        calls.append((issue, round_no, kwargs))
        return report
    monkeypatch.setattr(platform, 'poll', poll)
    monkeypatch.setattr(sys, 'argv', ['afxx', 'verify', 'status', '--issue-id', 'F001', '--round-no', '1',
        *(['--full'] if full else []), *(['--failed-only'] if failed_only else [])])
    assert cli.cli() == 0
    assert json.loads(capsys.readouterr().out)['data'] == query_views.issue_status(report, full=full, failed_only=failed_only)
    assert calls == [('F001', 1, {'include_tasks': True})]


@pytest.mark.parametrize('failed_only', [None, False, True])
def test_mcp_failed_only_forwarding(monkeypatch, failed_only):
    pytest.importorskip('mcp')
    from afxx import mcp_server as m
    async def invoke(args):
        assert args == ['verify', 'status', '--config', '/test-config', '--issue-id', 'F001', '--round-no', '1', '--full',
                        *(['--failed-only'] if failed_only else [])]
        return 0, json.dumps({'ok': True, 'data': {}, 'error': None})
    monkeypatch.setattr(m, 'invoke', invoke)
    args = dict(action='status', issue_id='F001', round_no=1, full=True)
    if failed_only is not None:
        args['failed_only'] = failed_only
    result = asyncio.run(m.create_server('/test-config')._tool_manager.call_tool('afxx_verify', args))
    assert not result.isError


@pytest.mark.parametrize('action', ['submit', 'wait'])
def test_mcp_failed_only_rejected_for_other_actions(monkeypatch, action):
    pytest.importorskip('mcp')
    from afxx import mcp_server as m
    async def forbidden(*a):
        pytest.fail('must not execute CLI')
    monkeypatch.setattr(m, 'invoke', forbidden)
    result = asyncio.run(m.create_server()._tool_manager.call_tool('afxx_verify',
        dict(action=action, issue_id='F001', failed_only=True)))
    assert result.structuredContent['error']['code'] == 'INVALID_ARGUMENT'
