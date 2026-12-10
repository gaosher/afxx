from concurrent.futures import ThreadPoolExecutor
import sys

import pytest
from afxx import cli, common, jobs, replay_runs as runs


def test_concurrent_allocation_and_frozen_context(cfg, monkeypatch):
    monkeypatch.setattr(jobs, 'submit', lambda *a: {'state': 'queued'})
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: runs.submit(cfg, {'seeds': ['ABC'], 'backends': ['cpu']}, 'repair'), range(8)))
    assert sorted(item['run'] for item in results) == list(range(1, 9))
    assert len({row['execution'] for row in runs._load(cfg, 'repair')['runs']}) == 8
    cfg['connection']['environment'] = 'different'
    with pytest.raises(common.WorkflowError, match='state_dir'):
        runs.submit(cfg, {'seeds':['ABC'], 'backends': ['cpu']}, 'repair')


def test_submission_failure_remains_queryable(cfg, monkeypatch):
    def fail(*args):
        raise common.WorkflowError('REMOTE_UNAVAILABLE', 'connection lost')
    monkeypatch.setattr(jobs, 'submit', fail)
    with pytest.raises(common.WorkflowError) as error:
        runs.submit(cfg, {'seeds': ['ABC'], 'backends': ['cpu']}, 'repair')
    assert error.value.data['run'] == 1
    monkeypatch.setattr(jobs, 'query_job', lambda *a: {'state': 'running', 'phase': 'replay'})
    view = runs.status(cfg, 'repair')
    assert view['state'] == 'running'
    assert view['submission_error']['code'] == 'REMOTE_UNAVAILABLE'
    assert 'execution' not in view and 'job_id' not in view


def test_dry_run_and_missing_history(cfg, monkeypatch):
    monkeypatch.setattr(jobs, 'submit', lambda *a: {'state': 'prepared'})
    monkeypatch.setattr(jobs, 'query_job', lambda *a: pytest.fail('dry run has no remote job'))
    runs.submit(cfg, {'seeds': ['ABC'], 'backends': ['cpu']}, 'repair', True)
    assert runs.status(cfg, 'repair')['run'] == 1
    assert runs.list_runs(cfg, 'repair')['runs'][0]['state'] == 'prepared'
    with pytest.raises(common.WorkflowError):
        runs.status(cfg, 'repair', 0)
    with pytest.raises(common.WorkflowError):
        runs.status(cfg, 'missing')


@pytest.mark.parametrize('action,options', [('list', []), ('status', ['--run', '2'])])
def test_history_cli_routes(cfg, monkeypatch, action, options):
    monkeypatch.setattr(sys, 'argv', ['afxx', 'replay', action, '--workflow-id', 'repair', *options])
    monkeypatch.setattr(cli.workflow_config, 'config', lambda *a: cfg)
    monkeypatch.setattr(jobs, 'local_preflight', lambda *a: None)
    monkeypatch.setattr(runs, {'list': 'list_runs'}.get(action, action), lambda c, request, *a, **kw: {'workflow_id': request, 'args': a})
    assert cli.main()['workflow_id'] == 'repair'


def test_terminal_show_downloads_evidence_and_preserves_runtime(cfg, monkeypatch):
    monkeypatch.setattr(jobs, 'submit', lambda *a: {'state': 'queued'})
    runs.submit(cfg, {'seeds': ['ABC'], 'backends': ['cpu']}, 'repair')
    monkeypatch.setattr(jobs, 'query_job', lambda *a: {
        'state': 'failed', 'result.json': {'passed': False, 'runtime': {'pyautofuse': {'sha256': 'actual'}}},
        'environment.json': {'actual': True}})
    downloads = []
    monkeypatch.setattr(jobs, 'localize_replay', lambda *a: downloads.append(a) or {'evidence_path': '/tmp/evidence'})
    view = runs.status(cfg, 'repair', full=True)
    assert view['result']['runtime']['pyautofuse']['sha256'] == 'actual'
    assert view['environment'] == {'actual': True}
    assert 'evidence_path' not in view
    assert downloads == []


def test_status_public_id_and_removed_alias(monkeypatch):
    view = cli.response('status', {'job_id': 'repair', 'state': 'running'})
    assert view['data'] == {'job_id': 'repair', 'state': 'running'}
    monkeypatch.setattr(sys, 'argv', ['afxx', 'status', '--request-id', 'repair'])
    with pytest.raises(common.WorkflowError):
        cli.parse_arguments()


def test_history_rejects_execution_options(monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['afxx', 'replay', '--dump', 'status', '--workflow-id', 'repair'])
    with pytest.raises(common.WorkflowError, match='不接受执行参数'):
        cli.parse_arguments()


def test_missing_seed_rejected_before_loading_config(monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['afxx', 'replay', '--workflow-id', 'repair'])
    monkeypatch.setattr(cli.workflow_config, 'config', lambda *a: pytest.fail('must reject missing seed before config'))
    with pytest.raises(common.WorkflowError, match='--seed'):
        cli.main()


def test_replay_view_distinguishes_submission_and_execution(cfg, monkeypatch):
    monkeypatch.setattr(jobs, 'submit', lambda *a: {'state': 'queued'})
    runs.submit(cfg, {'seeds': ['ABC'], 'backends': ['cpu']}, 'repair')
    monkeypatch.setattr(jobs, 'query_job', lambda *a: {
        'state': 'success', 'result.json': {'execution_mode': 'fuzz_replay', 'passed': True,
            'execution_environments': {'attempt': {'autofuse_binary': 'actual'}}},
        'environment.json': {'af': 'submitter'}})
    result = runs.status(cfg, 'repair', full=True)
    assert result['environment'] == {'attempt': {'autofuse_binary': 'actual'}}
    assert result['submission_environment'] == {'af': 'submitter'}


@pytest.mark.parametrize('action', ['list', 'fetch'])
def test_evidence_selects_run_and_pins_latest(cfg,monkeypatch,action):
    from afxx import evidence_fetch
    monkeypatch.setattr(jobs,'submit',lambda *a:{'state':'queued'})
    runs.submit(cfg,{'seeds':['A'], 'backends': ['cpu']},'repair')
    runs.submit(cfg,{'seeds':['B'], 'backends': ['cpu']},'repair')
    entries=runs._load(cfg,'repair')['runs']
    calls=[]
    def query(c,execution,act,**options):
        calls.append((execution,act,options))
        return {'files':[], 'next_offset':3}
    monkeypatch.setattr(jobs,'query_evidence',query)
    monkeypatch.setattr(evidence_fetch, 'fetch', lambda c, execution, workflow_id, run, **kw: query(c, execution, 'fetch', **kw))
    options = {'offset': 0} if action == 'list' else {'path': '/remote/kernel.cpp'}
    latest=runs.evidence(cfg,'repair',None,action,**options)
    assert latest['workflow_id']=='repair' and latest['run']==2
    runs.submit(cfg,{'seeds':['C'], 'backends': ['cpu']},'repair')
    runs.evidence(cfg,'repair',latest['run'],action,**options)
    runs.evidence(cfg,'repair',1,action,**options)
    assert [row[0] for row in calls]==[entries[1]['execution'],entries[1]['execution'],entries[0]['execution']]


@pytest.mark.parametrize('problem', ['missing','run','dry'])
def test_evidence_rejects_invalid_group_before_remote(cfg,monkeypatch,problem):
    monkeypatch.setattr(jobs,'submit',lambda *a:{'state':'prepared'})
    runs.submit(cfg,{'seeds':['A'], 'backends': ['cpu']},'repair',problem=='dry')
    monkeypatch.setattr(jobs,'query_evidence',lambda *a,**k:pytest.fail('must not query remote'))
    with pytest.raises(common.WorkflowError):
        runs.evidence(cfg,'missing' if problem=='missing' else 'repair',0 if problem=='run' else None,'list')


def test_removed_compare_rejected_before_execution(monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['afxx', 'replay', 'compare', '--workflow-id', 'repair', '--runs', '1', '2'])
    monkeypatch.setattr(cli.workflow_config, 'config', lambda *a: pytest.fail('must not load config'))
    monkeypatch.setattr(jobs, 'local_preflight', lambda *a: pytest.fail('must not connect'))
    with pytest.raises(common.WorkflowError):
        cli.main()


@pytest.mark.parametrize('case_state', ['ok', 'error', 'cancelled'])
def test_diagnostic_status_separates_outcome_and_process(cfg, monkeypatch, case_state):
    monkeypatch.setattr(jobs, 'submit', lambda *a: {'state': 'queued'})
    runs.submit(cfg, {'seeds': ['ABC'], 'backends': ['cpu']}, 'repair')
    report = {

        'batch': {'complete': True, 'total': 1, 'submitted': 1},
        'references': [{'seed': 'ABC', 'backend': 'af-mlir', 'state': case_state,
                        'errors': ['compile failure'], 'tasks': [{'id': 't', 'state': 'cancelled', 'reason': 'no_autofuse_coverage'}]}],
        'attempts': [{'id': 'a', 'status': case_state, 'shape_results': [{'correctness': 'fail'}], 'large': 'x' * 100000}],
        'evidence': {'dump_enabled': True, 'files': [], 'errors': []},
    }
    monkeypatch.setattr(jobs, 'query_job', lambda *a: {'state': 'success', 'result.json': report})
    monkeypatch.setattr(jobs, 'localize_replay', lambda *a: pytest.fail('status never downloads'))
    brief = runs.status(cfg, 'repair')
    assert brief['state'] == 'success'
    assert 'passed' not in brief and 'result' not in brief
    assert brief['counts']['execution_status'] == {case_state: 1}
    assert brief['counts']['task_state'] == {'cancelled': 1}
    assert brief['counts']['correctness'] == {'fail': 1}
    assert 'failures' not in brief
    assert len(str(brief)) < 1200
    assert brief['dump']['state'] == 'not_collected'
    assert runs.status(cfg, 'repair', full=True)['result']['references'] == report['references']


@pytest.mark.parametrize('category', ['afx_dump_candidate_0', 'afx_dump_batch_0'])
@pytest.mark.parametrize('associated,expected', [(False, 'candidates'), (True, 'available')])
def test_dump_summary_requires_explicit_association(cfg, monkeypatch, associated, expected, category):
    monkeypatch.setattr(jobs, 'query_job', lambda *a: {
        'state': 'success', 'result.json': {'afx_request_id': 'afx-batch', 'evidence': {'files': [
            {'category': category, 'associations': [{'attempt_id': 'a'}] if associated else []}
        ]}}})
    result = runs._view(cfg, {'run': 1, 'execution': 'e', 'dry_run': False})
    assert result['dump']['state'] == expected
    assert result['afx_request_id'] == 'afx-batch'


def test_status_full_cli_and_removed_show(monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['afxx', 'replay', 'status', '--workflow-id', 'repair', '--full'])
    assert cli.parse_arguments().full
    monkeypatch.setattr(sys, 'argv', ['afxx', 'replay', 'show', '--workflow-id', 'repair'])
    with pytest.raises(common.WorkflowError):
        cli.parse_arguments()


def test_removed_global_replay_status(monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['afxx', 'status', '--type', 'replay', '--workflow-id', 'repair'])
    with pytest.raises(common.WorkflowError):
        cli.parse_arguments()


def test_progress_uses_planned_total(cfg, monkeypatch):
    monkeypatch.setattr(jobs, 'query_job', lambda *a: {
        'state': 'running', 'phase': 'fuzz_replay',
        'result.json': {'batch': {'complete': False, 'total': 77},
                        'references': [{'state': 'collected'}, {'state': 'submitting'}]}})
    value = runs._view(cfg, {'run': 1, 'execution': 'e', 'dry_run': False})
    assert value['batch']['total'] == 77
    assert value['batch']['collected'] == 1
    assert value['batch']['submitted'] == 2


def test_status_seed_lists_use_raw_results_and_deduplicate(cfg, monkeypatch):
    report = {
        'references': [
            {'seed': 'shared', 'tasks': [
                {'id': 't1', 'state': 'cancelled', 'reason': 'no_autofuse_coverage'},
                {'id': 't2', 'state': 'cancelled', 'reason': 'no_autofuse_coverage'}]},
            {'seed': 'cancelled', 'tasks': [
                {'id': 't3', 'state': 'cancelled', 'reason': 'user_cancelled'}]},
            {'seed': 'task-failed', 'tasks': [{'id': 't4', 'state': 'failed'}]},
            {'seed': 'waiting', 'tasks': [{'id': 't5', 'state': 'running'}]},
        ],
        'attempts': [
            {'id': 'a1', 'seed': 'shared', 'status': 'error'},
            {'id': 'a2', 'seed': 'shared', 'status': 'fail'},
            {'id': 'a3', 'seed': 'accuracy', 'status': 'ok', 'shape_results': [
                {'correctness': 'fail'}, {'correctness': 'fail'}]},
            {'id': 'a4', 'seed': 'reference', 'status': 'ok',
             'shape_results': [{'correctness': 'not_checked'}]},
            {'id': 'a5', 'seed': 'unsupported', 'status': 'unsupported'},
            {'id': 'a6', 'seed': 'check-error', 'status': 'ok',
             'shape_results': [{'correctness': 'error'}]},
        ],
    }
    monkeypatch.setattr(jobs, 'query_job', lambda *a: {'state': 'success', 'result.json': report})
    value = runs._view(cfg, {'run': 1, 'execution': 'e', 'dry_run': False})
    assert value['failed_seeds'] == ['accuracy', 'check-error', 'shared', 'task-failed', 'unsupported']
    assert value['skipped_seeds'] == ['shared']
    assert 'result' not in value and 'failures' not in value
    assert value['counts']['task_state'] == {'cancelled': 3, 'failed': 1, 'running': 1}
    assert runs._view(cfg, {'run': 1, 'execution': 'e', 'dry_run': False}, full=True)['result'] == report


@pytest.mark.parametrize('state', ['queued', 'running', 'success', 'failed'])
def test_list_is_round_overview_only(cfg, monkeypatch, state):
    monkeypatch.setattr(jobs, 'submit', lambda *a: {'state': 'queued'})
    runs.submit(cfg, {'seeds': ['ABC'], 'backends': ['cpu']}, 'repair')
    report = {
        'batch': {'total': 100},
        'references': [{'state': 'collected'}, {'state': 'pending'}],
        'attempts': [{'id': 'a', 'seed': 'ABC', 'status': 'error',
                      'diagnostics': 'x' * 100000}],
        'evidence': {'files': [{'category': 'af_dump', 'path': '/large/dump'}]},
    }
    monkeypatch.setattr(jobs, 'query_job', lambda *a: {
        'state': state, 'error': 'large diagnostics', 'result.json': report})
    monkeypatch.setattr(jobs, 'localize_replay', lambda *a: pytest.fail('no downloads'))
    overview = runs.list_runs(cfg, 'repair')
    row = overview['runs'][0]
    assert set(row) == {'run', 'created_at', 'state', 'total', 'collected'}
    assert row['run'] == 1 and row['state'] == state
    assert row['total'] == 100 and row['collected'] == 1
    assert runs.status(cfg, 'repair')['failed_seeds'] == ['ABC']


def test_list_unknown_total_and_dry_run(cfg, monkeypatch):
    monkeypatch.setattr(jobs, 'submit', lambda *a: {'state': 'prepared'})
    runs.submit(cfg, {'seeds': ['ABC'], 'backends': ['cpu']}, 'repair', True)
    monkeypatch.setattr(jobs, 'query_job', lambda *a: pytest.fail('dry run is local'))
    row = runs.list_runs(cfg, 'repair')['runs'][0]
    assert row['total'] is None and row['collected'] == 0
    assert set(row) == {'run', 'created_at', 'state', 'total', 'collected'}
