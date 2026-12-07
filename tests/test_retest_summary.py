import copy
import json
import sys

import pytest

from afxx import cli, config, jobs, query_views
from afxx.afx import platform


@pytest.fixture
def batches():
    return [
        dict(kind='manual', batch='batch-1', requested_by='alice', created_at=123,
             issue_id=None, round_no=None, round_kind=None, tasks=8, running=2,
             passed=2, failed=1, skipped=1, invalid=1, unknown=0, cancelled=1,
             participants=['alice', 'bob'], assignments=[dict(user_id='bob', tasks=8)],
             items=[], items_truncated=False, waiting_environment=0),
        dict(kind='issue', batch=None, requested_by='bob', created_at=456,
             issue_id='MF001', round_no=2, round_kind='regression', tasks=1,
             running=0, passed=0, failed=1, skipped=0, invalid=0, unknown=0, cancelled=0,
             title='detail'*10000, owner_user='bob', issue_status='verifying',
             waiting_environment=0, future_field={'keep': 'in full'}),
    ]


def test_retest_summary_keeps_identity_and_counts_without_mutation(batches):
    before = copy.deepcopy(batches)
    expected = [{key: row[key] for key in (
        'kind', 'batch', 'requested_by', 'created_at', 'issue_id', 'round_no', 'round_kind',
        'tasks', 'running', 'passed', 'failed', 'skipped', 'invalid', 'unknown', 'cancelled')}
        for row in batches]
    assert query_views.retest_list(batches) == expected
    assert query_views.retest_list(batches, full=True) == before
    assert batches == before
    assert query_views.retest_list([]) == []
    assert query_views.retest_list([{'batch': 'old', 'tasks': 0}]) == [{'batch': 'old', 'tasks': 0}]


@pytest.mark.parametrize('full', [False, True])
def test_retest_cli_full_and_default_are_platform_only(platform_cfg, monkeypatch, capsys, batches, full):
    monkeypatch.setattr(sys, 'argv', ['afxx', 'retest', 'list', *(['--full'] if full else [])])
    monkeypatch.setattr(config, 'config', lambda *args: platform_cfg)
    monkeypatch.setattr(jobs, 'local_preflight', lambda *a: pytest.fail('must not use NPU'))
    calls = []

    def api(c, method, path, *args, **kwargs):
        calls.append((method, path))
        return batches

    monkeypatch.setattr(platform, 'call', api)
    assert cli.cli() == 0
    result = json.loads(capsys.readouterr().out)
    assert result['command'] == 'retest list'
    assert result['data'] == query_views.retest_list(batches, full=full)
    assert calls == [('GET', '/api/retests')]
