import json
import sys
import pytest
from afxx import common, cli, verify_wait as w


def snapshot(state='running', phase='verification', failures=0):
    return dict(issue_id='F152', round_no=1, state=state, phase=phase,
                failure_count=failures, verification={'counts': {'pass': 2}},
                regression={'counts': {'pass': 1}}, timed_out=False)


@pytest.fixture
def clock(monkeypatch):
    times = [0]
    sleeps = []
    monkeypatch.setattr(w.time, 'monotonic', lambda: times[0])
    def sleep(n):
        times[0] += n
        sleeps.append(n)
    monkeypatch.setattr(w.time, 'sleep', sleep)
    return sleeps


def test_verification_then_regression_one_final_result(monkeypatch, clock, capsys):
    rows = iter([snapshot(), snapshot(phase='regression'), snapshot('passed', 'regression')])
    calls = []
    def check(*args, **kw):
        calls.append((args, kw))
        return next(rows)
    monkeypatch.setattr(w.platform, 'verify_check', check)
    result = w.wait_for_verify({}, 'F152', 1)
    assert result['event'] == 'completed' and result['terminal']
    assert clock == [120, 120]
    assert all(args == ({}, 'F152', 1) and not kw for args, kw in calls)
    assert capsys.readouterr().out == ''


@pytest.mark.parametrize('state,failures,terminal', [('running', 1, False), ('failed', 1, True), ('invalid', 1, True), ('attention', 0, False)])
def test_returns_on_failure_or_attention(monkeypatch, clock, state, failures, terminal):
    monkeypatch.setattr(w.platform, 'verify_check', lambda *a: snapshot(state, failures=failures))
    r = w.wait_for_verify({}, 'F152', 1)
    assert r['terminal'] == terminal and not clock
    assert r['state'] == state


def test_timeout_does_not_report_pass(monkeypatch, clock):
    monkeypatch.setattr(w.platform, 'verify_check', lambda *a: snapshot())
    r = w.wait_for_verify({}, 'F152', 1, timeout=30)
    assert clock == [30] and r['timed_out'] and not r['terminal']


def test_interrupt_is_structured_and_does_not_cancel(monkeypatch, clock):
    monkeypatch.setattr(w.platform, 'verify_check', lambda *a: snapshot())
    def interrupt(n): raise KeyboardInterrupt()
    monkeypatch.setattr(w.time, 'sleep', interrupt)
    with pytest.raises(common.WorkflowError) as e:
        w.wait_for_verify({}, 'F152', 1)
    assert e.value.code == 'WAIT_INTERRUPTED' and e.value.data['round_no'] == 1


def test_platform_error_returns_without_retry(monkeypatch, clock):
    def fail(*a): raise common.WorkflowError('PLATFORM_UNAVAILABLE', 'offline')
    monkeypatch.setattr(w.platform, 'verify_check', fail)
    with pytest.raises(common.WorkflowError, match='offline'):
        w.wait_for_verify({}, 'F152', 1)
    assert clock == []


@pytest.mark.parametrize('timeout', [0, -1, True, float('nan'), float('inf')])
def test_timeout_invalid(timeout):
    with pytest.raises(ValueError): w.wait_for_verify({}, 'F152', 1, timeout=timeout)


def test_cli_routes_to_waiter(monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['afxx','verify','wait','--issue-id','F152','--round-no','1'])
    monkeypatch.setattr(cli.workflow_config, 'config', lambda *a: {})
    monkeypatch.setattr(cli.workflow_config, 'platform_settings', lambda *a, **kw: {})
    monkeypatch.setattr(w, 'wait_for_verify', lambda c, i, n, **kw: {'issue_id':i, 'round_no':n})
    assert cli.main() == {'issue_id':'F152', 'round_no':1}


def test_mcp_waiter_submits_once_with_recoverable_id(monkeypatch):
    from afxx import mcp_server, mcp_operations
    from test_mcp_tools import call
    calls = []
    def submit(*args):
        calls.append(args)
        return {'schema_version':1,'ok':True,'data':{'state':'pending'},'error':None}
    monkeypatch.setattr(mcp_operations, 'submit', submit)
    result = call(mcp_server.create_server('/config'), 'afxx_verify',
                  dict(action='wait', issue_id='F152', round_no=1, operation_id='wait-F152-1'))
    assert result.structuredContent['ok'] and len(calls) == 1
    assert calls[0][0] == 'verify wait' and calls[0][3] == 'wait-F152-1'
    assert '--workflow-id' not in calls[0][1]


@pytest.mark.parametrize('phase', ['verification', 'regression'])
@pytest.mark.parametrize('end_result', ['pass', 'fail', 'invalid', 'cancelled'])
def test_skip_waits_for_next_poll(monkeypatch, clock, phase, end_result):
    # Exercise the real verify-check aggregator: skip must not enter failure_count.
    from afxx.afx import platform
    rounds = dict(awaiting_regression=False, verification=dict(round_no=1, finished_at=None, outcome=None,
                                   tasks=[{'task_id':1, 'status':'done', 'result':'skip'},
                                          {'task_id':2, 'status':'pending'}]), regression=None)
    if phase == 'regression':
        rounds['regression'] = dict(rounds['verification'], round_no=2)
        rounds['verification'] = dict(round_no=1, finished_at=1, outcome='passed',
                                      tasks=[{'task_id':3, 'status':'done', 'result':'pass'}])
    detail = {'status': 'regressing', 'rounds': []}
    monkeypatch.setattr(platform, 'issue_detail', lambda *a: detail)
    def round_status(*a, **kw):
        current = rounds['regression'] or rounds['verification']
        terminal = current['finished_at'] is not None
        return dict(rounds, state=current['outcome'] if terminal else 'running',
                    phase=phase, reason=None, terminal=terminal)
    monkeypatch.setattr(platform, 'round_status', round_status)
    original = platform.verify_check
    observed = []
    def check(*args):
        result = original(*args)
        observed.append(result)
        if len(observed) == 1:
            current = rounds[phase]
            current['tasks'][1] = {'task_id':2, 'status':'done', 'result':end_result}
            if end_result == 'pass':
                current.update(finished_at=1, outcome='passed')
                detail['status'] = 'summarizing'
        return result
    monkeypatch.setattr(platform, 'verify_check', check)
    result = w.wait_for_verify({}, 'F152', 1)
    assert clock == [120]
    assert observed[0]['failure_count'] == 0
    assert observed[0][phase]['counts'] == {'skip':1, 'pending':1}
    assert result[phase]['counts']['skip'] == 1
    if end_result == 'pass':
        # Preserve the platform outcome even when individual tasks are skipped.
        assert result['event'] == 'completed'
    else:
        assert result['event'] == 'failure_detected'
        assert result['failure_count'] == 1
        assert all(item['result'] != 'skip' for item in result['failures'])


def test_wait_does_not_stop_between_verify_and_regression(monkeypatch, clock):
    first = dict(snapshot('passed'), awaiting_regression=True)
    last = dict(snapshot('passed'), awaiting_regression=False)
    values = iter([first, last])
    monkeypatch.setattr(w.platform, 'verify_check', lambda *a: next(values))
    result = w.wait_for_verify({}, 'F152', 1)
    assert clock == [120]
    assert result['event'] == 'completed'
