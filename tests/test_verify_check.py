import copy
import pytest
from afxx.afx import platform as p
from afxx import common


def setup(monkeypatch, status='verifying', outcome=None, regression=False, result='pending', newer=False):
    v=dict(round_no=1,kind='verify',fix_version='v',fix_sha256='a'*64,finished_at=1 if outcome else None,outcome=outcome)
    rounds=[v]
    if regression: rounds.append(dict(v,round_no=2,kind='regress',finished_at=None,outcome=None))
    if newer: rounds.append(dict(v,round_no=3))
    detail={'rounds':rounds,'status':status}
    monkeypatch.setattr(p,'issue_detail',lambda *a: copy.deepcopy(detail))
    def tasks(c,issue,n):
        r='pass' if regression and n==1 else result
        return {'tasks':[{'task_id':n,'case_key':'seed','result':r,'status':'done' if r=='pass' else r,'detail':'error'}]}
    monkeypatch.setattr(p,'issue_tasks',tasks)
    monkeypatch.setattr(p,'renew',lambda *a,**k: pytest.fail('must not renew'))
    monkeypatch.setattr(p,'claimed',lambda *a,**k: pytest.fail('must not require lease'))
    return detail


@pytest.mark.parametrize('status,newer', [('verifying',False),('regressing',False),('summarizing',False),('resolved',False),('summarizing',True),('open',False)])
def test_round_outcome_is_not_reinterpreted(platform_cfg,monkeypatch,status,newer):
    setup(monkeypatch,status,'passed',result='pass',newer=newer)
    r=p.verify_check(platform_cfg,'F152',1)
    awaiting = status in ('verifying', 'regressing') and not newer
    assert r['state'] == ('running' if awaiting else 'passed')
    assert r['terminal'] == (not awaiting)
    assert r['verification']['outcome'] == 'passed'
    assert r['reason'] is None


@pytest.mark.parametrize('outcome,result,state', [('failed','fail','failed'),('invalid','invalid','invalid'),('passed','skip','passed'),('passed','cancelled','passed'),(None,'pending','running')])
def test_results_not_misclassified(platform_cfg,monkeypatch,outcome,result,state):
    setup(monkeypatch,'verifying',outcome,result=result)
    r=p.verify_check(platform_cfg,'F152',1)
    assert r['state'] == ('running' if outcome == 'passed' else state)
    assert r['verification']['outcome'] == outcome
    assert 'exec_uuid' not in (r['failures'][0] if r['failures'] else {})


def test_regression_and_identity(platform_cfg,monkeypatch):
    d=setup(monkeypatch,'regressing','passed',True)
    assert p.verify_check(platform_cfg,'F152',1)['phase']=='regression'
    d['rounds'][1]['fix_sha256']='b'*64
    with pytest.raises(ValueError,match='candidate differs'):
        p.verify_check(platform_cfg,'F152',1)


def test_check_queries_once(platform_cfg, monkeypatch):
    setup(monkeypatch)
    calls = []
    original = p.verify_check_once
    monkeypatch.setattr(p, 'verify_check_once', lambda *a: calls.append(a) or original(*a))
    assert p.verify_check(platform_cfg, 'F152', 1)['state'] == 'running'
    assert len(calls) == 1


def test_failures_bounded_and_errors_propagate(platform_cfg,monkeypatch):
    setup(monkeypatch,'claimed','failed',result='fail')
    monkeypatch.setattr(p,'issue_tasks',lambda *a: {'tasks':[{'task_id':n,'result':'fail','detail':'x'*2000} for n in range(25)]})
    r=p.verify_check(platform_cfg,'F152',1)
    assert r['failure_count']==25 and r['failures_truncated'] and len(r['failures'])==20
    assert len(r['failures'][0]['detail'])==1000
    def fail(*a): raise common.WorkflowError('PLATFORM_UNAVAILABLE','offline')
    monkeypatch.setattr(p,'issue_tasks',fail)
    with pytest.raises(common.WorkflowError,match='offline'): p.verify_check(platform_cfg,'F152',1)


@pytest.mark.parametrize('round_no', [0, -1, 1000000, True])
def test_invalid_round(platform_cfg, round_no):
    with pytest.raises(ValueError): p.verify_check(platform_cfg, 'F152', round_no)


def test_regression_passes_and_empty_tasks_attention(platform_cfg,monkeypatch):
    d=setup(monkeypatch,'summarizing','passed',True,result='pass')
    d['rounds'][1].update(outcome='passed',finished_at=1)
    r=p.verify_check(platform_cfg,'F152',1)
    assert r['state']=='passed' and r['phase']=='regression'
    monkeypatch.setattr(p,'issue_tasks',lambda *a: {'tasks':[]})
    assert p.verify_check(platform_cfg,'F152',1)['state']=='passed'
