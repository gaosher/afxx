import sys
import pytest
from afxx import cli, common, deploy_wait as w


@pytest.fixture
def waiting(monkeypatch):
    monkeypatch.setattr(w.run_groups, "history_config", lambda c, *a: c)
    selected = []
    monkeypatch.setattr(w.run_groups, 'select', lambda c, key, run, kind:
                        selected.append(run) or {'run':2, 'execution':'fixed', 'dry_run':False})
    now = [0]
    sleeps = []
    monkeypatch.setattr(w.time, 'monotonic', lambda: now[0])
    def sleep(n):
        sleeps.append(n)
        now[0] += n
    monkeypatch.setattr(w.time, 'sleep', sleep)
    return selected, sleeps


def test_fixed_run_waits_through_client_restore(monkeypatch, waiting, capsys):
    rows = iter([{'state':'running','phase':'build'},
                 {'state':'running','phase':'restore_client','client_coordination':{'state':'restoring'}},
                 {'state':'success','client_coordination':{'state':'restored'}}])
    calls = []
    def status(c, execution):
        calls.append(execution)
        return next(rows)
    monkeypatch.setattr(w.jobs, 'query_status', status)
    monkeypatch.setattr(w.jobs, 'query_job', lambda *a: pytest.fail('no full reports'))
    result = w.wait_for_deploy({}, 'F001')
    assert result['passed'] and result['terminal'] and result['run'] == 2
    assert waiting == ([None], [60, 60])
    assert calls == ['fixed'] * 3
    assert capsys.readouterr().out == ''


@pytest.mark.parametrize('data,event,terminal', [
    ({'state':'failed','error':'build failed','log':'/job.log'},'failed',True),
    ({'state':'unknown'},'attention',False),
    ({'state':'not_found'},'attention',False),
    ({'state':'success','client_coordination':{'state':'restore_failed'}},'attention',True)])
def test_failure_and_uncertain_states(monkeypatch, waiting, data, event, terminal):
    monkeypatch.setattr(w.jobs,'query_status',lambda *a: data)
    result=w.wait_for_deploy({},'F001',2)
    assert result['event']==event and result['terminal']==terminal and not result['passed']
    assert not waiting[1]
    for k,v in data.items(): assert result[k]==v


def test_timeout(monkeypatch, waiting):
    monkeypatch.setattr(w.jobs,'query_status',lambda *a: {'state':'running'})
    r=w.wait_for_deploy({},'F001',timeout=5)
    assert r['timed_out'] and not r['passed'] and not r['terminal']
    assert waiting[1]==[5]


def test_interrupt_preserves_round(monkeypatch, waiting):
    def stop(*a): raise KeyboardInterrupt()
    monkeypatch.setattr(w.jobs,'query_status',stop)
    with pytest.raises(common.WorkflowError) as e: w.wait_for_deploy({},'F001')
    assert e.value.code=='WAIT_INTERRUPTED' and e.value.data['run']==2


def test_network_failure_preserves_round(monkeypatch, waiting):
    def fail(*a): raise common.WorkflowError('REMOTE_UNAVAILABLE','offline')
    monkeypatch.setattr(w.jobs,'query_status',fail)
    with pytest.raises(common.WorkflowError) as e: w.wait_for_deploy({},'F001')
    assert e.value.code=='REMOTE_UNAVAILABLE' and e.value.data['run']==2


@pytest.mark.parametrize('timeout',[0,-1,True,float('nan'),float('inf')])
def test_invalid_timeout(timeout):
    with pytest.raises(ValueError): w.wait_for_deploy({},'F001',timeout=timeout)


def test_dry_run_rejected(monkeypatch):
    monkeypatch.setattr(w.run_groups, "history_config", lambda c, *a: c)
    monkeypatch.setattr(w.run_groups,'select',lambda *a: {'run':1,'dry_run':True})
    with pytest.raises(common.WorkflowError): w.wait_for_deploy({},'F001')


def test_cli(monkeypatch):
    monkeypatch.setattr(sys,'argv',['afxx','deploy','wait','--workflow-id','F001','--run','2','--timeout','120'])
    monkeypatch.setattr(cli.workflow_config,'config',lambda *a: {})
    monkeypatch.setattr(cli.workflow_jobs,'local_preflight',lambda *a: None)
    monkeypatch.setattr(w,'wait_for_deploy',lambda c,k,r,**kw: (k,r,kw))
    assert cli.main()==('F001',2,{'timeout':120})


def test_mcp_receipt_and_group_are_distinct(monkeypatch):
    from afxx import mcp_server, mcp_operations
    from test_mcp_tools import call
    seen=[]
    def submit(*args):
        seen.append(args)
        return {'schema_version':1,'ok':True,'data':{'state':'pending'},'error':None}
    monkeypatch.setattr(mcp_operations,'submit',submit)
    result=call(mcp_server.create_server('/config'),'afxx_deploy_wait',
                {'workflow_id':'F001','operation_id':'wait-F001-2','run':2})
    assert result.structuredContent['ok'] and seen[0][3]=='wait-F001-2'
    assert seen[0][1]==['deploy','wait','--config','/config','--workflow-id','F001','--run','2']
