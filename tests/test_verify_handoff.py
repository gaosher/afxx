import copy
import pytest
from afxx.afx import platform
from afxx import query_views


def detail():
    return {'status': 'regressing', 'rounds': [dict(round_no=3, kind='verify',
        finished_at=10, outcome='passed', fix_version='v', fix_sha256='a'*64)], 'events': []}


@pytest.mark.parametrize('event_round,kind,status,expected', [
    (3, 'verify_passed', 'summarizing', 'no_regression_candidates'),
    (2, 'verify_passed', 'summarizing', None),
    (30, 'verify_passed', 'summarizing', None),
    (3, 'regress_passed', 'summarizing', None),
    (3, 'verify_passed', 'claimed', None),
])
def test_no_regression_requires_explicit_event_for_this_round(monkeypatch, event_round, kind, status, expected):
    data = detail()
    data['status'] = 'summarizing'
    data['events'] = [dict(kind=kind, to_status=status,
        detail=f'round {event_round} verify: 1 pass; no regression candidates')]
    monkeypatch.setattr(platform, 'issue_detail', lambda *a: data)
    monkeypatch.setattr(platform, 'issue_tasks', lambda *a: {'tasks': []})
    for result in (platform.poll({}, 'F1', 3), platform.verify_check({}, 'F1', 3)):
        assert result['reason'] == expected
        assert result['state'] == 'passed' and result['terminal']


def test_status_and_wait_share_pending_regression_semantics(monkeypatch):
    data = detail()
    monkeypatch.setattr(platform, 'issue_detail', lambda *a: data)
    monkeypatch.setattr(platform, 'issue_tasks', lambda *a: {'tasks': []})
    for result in (platform.poll({}, 'F1', 3), platform.verify_check({}, 'F1', 3)):
        assert result['state'] == 'running'
        assert not result['terminal'] and result['awaiting_regression']
        assert result['verification']['outcome'] == 'passed'
        assert result['reason'] is None
    data['rounds'].append(dict(data['rounds'][0], round_no=4, kind='regress', outcome='failed'))
    result = platform.verify_check({}, 'F1', 3)
    assert result['state'] == 'failed' and result['terminal']
    assert not result['awaiting_regression']


def test_mcp_wait_summary_preserves_failure_references_and_truncation():
    failures = [dict(task_id=i, case_key=f'seed-{i}', exec_uuid=None if i == 0 else f'exec-{i}',
                     phase='verification' if i < 10 else 'regression', round_no=3 if i < 10 else 4)
                for i in range(20)]
    original = {'ok': True, 'data': {'state': 'running', 'terminal': False,
        'failures': failures, 'failure_count': 27, 'failures_truncated': True}, 'error': None}
    before = copy.deepcopy(original)
    result = query_views.operation_result(original)
    assert result['data'] == original['data']
    assert original == before
