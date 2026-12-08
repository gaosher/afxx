"""Status ownership, frozen task recovery and typed MCP routing."""
import json
import sys

import pytest
from afxx import cli, config, jobs, credentials, replay_runs, run_groups, business_status, mcp_server
from test_mcp_tools import call


@pytest.mark.parametrize('group,job_id', [('env','ENV-INIT-test'),('env','ENV-UPDATE-AFX-test')])
@pytest.mark.parametrize('wait', [False,True])
def test_status_routes_with_frozen_config(monkeypatch,capsys,group,job_id,wait):
    current, frozen = {}, {'connection':{'environment':'original'}}
    monkeypatch.setattr(config,'config',lambda path,scope: current if scope=='history' else pytest.fail('history scope required'))
    monkeypatch.setattr(config,'frozen_config',lambda c,j: frozen if c is current and j==job_id else pytest.fail('wrong job'))
    monkeypatch.setattr(jobs,'local_preflight',lambda *a:None)
    seen=[]
    def query(c,j,**kwargs):
        assert c is frozen and j==job_id
        seen.append(kwargs)
        return {'job_id':j,'state':'success','task_type':'init' if group=='env' else 'deploy'}
    monkeypatch.setattr(jobs,'query_status',query)
    monkeypatch.setattr(jobs,'wait_status',query)
    monkeypatch.setattr(jobs,'cleanup_after_status',lambda *a:None)
    completed=[]
    monkeypatch.setattr(credentials,'complete_init',lambda c,j,data:completed.append('auth') or data)
    monkeypatch.setattr(jobs,'complete_config_save',lambda c,j,data:completed.append('config') or data)
    monkeypatch.setattr(jobs,'localize_replay',lambda c,j,data:data)
    argv=['afxx',group,'status','--job-id',job_id]
    if wait: argv+=['--wait','--since','a'*64,'--timeout','4']
    monkeypatch.setattr(sys,'argv',argv)
    assert cli.cli()==0
    result=json.loads(capsys.readouterr().out)
    assert result['command']==group+' status'
    assert result['data']['job_id']==job_id
    if wait:
        assert seen==[{'since':'a'*64,'timeout':4}]
    else:
        assert completed==['auth','config']


@pytest.mark.parametrize('args', [
    ['status','--job-id','ENV-INIT-test'],
    ['status','--type','deploy','--workflow-id','repair'],
    ['env','status','--job-id','deploy-job'],
    ['env','status','--job-id','ENV-INIT-test','--attempt','a'],
    ['job','status','--workflow-id','repair'],
    ['job','status','--job-id','ENV-INIT-test'],
    ['job','status','--job-id','internal-job'],
    ['job','status','--job-id','job','--attempt','a','--wait']])
def test_removed_or_invalid_status_never_connects(monkeypatch,capsys,args):
    monkeypatch.setattr(sys,'argv',['afxx',*args])
    monkeypatch.setattr(jobs,'local_preflight',lambda *a:pytest.fail('must not connect'))
    assert cli.cli()==2
    assert json.loads(capsys.readouterr().out)['error']['code']=='INVALID_ARGUMENT'


def test_replay_attempt_resolves_run_once_without_evidence(monkeypatch):
    selected=[]
    monkeypatch.setattr(run_groups,'history_config',lambda c,w,k:c)
    def select(c,w,run,k):
        selected.append((w,run,k))
        return {'run':3,'execution':'internal-job','dry_run':False}
    monkeypatch.setattr(run_groups,'select',select)
    def query(c,job,**kwargs):
        assert job=='internal-job' and kwargs=={'attempt_id':'attempt1','fields':['metadata.graph']}
        return {'job_id':job,'state':'success','attempt':{'metadata.graph':'graph'}}
    monkeypatch.setattr(jobs,'query_status',query)
    monkeypatch.setattr(jobs,'localize_replay',lambda *a:pytest.fail('no download'))
    out=replay_runs.status({},'repair',attempt_id='attempt1',fields=['metadata.graph'])
    assert selected==[('repair',None,'replay')]
    assert out['run']==3 and out['attempt']=={'metadata.graph':'graph'} and 'job_id' not in out


@pytest.mark.parametrize('options',[{'fields':['metadata']},{'attempt_id':' '},{'attempt_id':'a','full':True},
                                    {'attempt_id':'a','fields':['bad-field']}])
def test_replay_attempt_rejects_invalid_options(monkeypatch,options):
    monkeypatch.setattr(run_groups,'history_config',lambda *a:pytest.fail('must not resolve'))
    with pytest.raises(ValueError):replay_runs.status({},'repair',**options)


def test_mcp_replay_attempt_and_env_status(monkeypatch):
    seen=[]
    async def invoke(args):
        seen.append(args)
        return 0,json.dumps({'ok':True,'data':{},'error':None})
    monkeypatch.setattr(mcp_server,'invoke',invoke)
    server=mcp_server.create_server('/config')
    assert not call(server,'afxx_replay',{'action':'status','workflow_id':'repair','run':2,
                                        'attempt':'attempt1','fields':['metadata.graph']}).isError
    assert seen[-1]==['replay','status','--config','/config','--workflow-id','repair','--attempt','attempt1',
                      '--run','2','--fields','metadata.graph']
    assert not call(server,'afxx_run',{'command':'env status','arguments':['--job-id','ENV-INIT-test']}).isError
    assert seen[-1]==['env','status','--config','/config','--job-id','ENV-INIT-test']
    assert call(server,'afxx_replay',{'action':'list','workflow_id':'repair','attempt':'a'}).isError
    assert call(server,'afxx_replay',{'action':'status','workflow_id':'repair','attempt':'a','full':True}).isError
    with pytest.raises(Exception,match='validation'):
        call(server,'afxx_run',{'command':'status','arguments':['--job-id','job']})


def test_environment_next_query_uses_new_entrypoint():
    result=business_status.enrich({'ok':True,'command':'env status','data':{
        'job_id':'ENV-INIT-test','task_type':'init','state':'running'},'error':None})
    assert result['next_query']['command']=='env status'
    target=business_status.mcp_next_query(result)['next_query']
    assert target=={'tool':'afxx_run','arguments':{'command':'env status','arguments':['--job-id','ENV-INIT-test']}}


def test_job_entrypoints_removed_from_mcp(monkeypatch):
    import asyncio
    monkeypatch.setattr(mcp_server, 'invoke', lambda *a: pytest.fail('must not invoke'))
    server = mcp_server.create_server()
    tools = asyncio.run(server.list_tools())
    assert 'afxx_job_status' not in {tool.name for tool in tools}
    for tool, args in [('afxx_run', {'command': 'job status'}), ('afxx_help', {'command': 'job'})]:
        with pytest.raises(Exception, match='validation'):
            call(server, tool, args)


def test_unclassified_job_does_not_offer_removed_query():
    summary = {'outcome': 'unknown', 'terminal': False, 'reason': 'state_unknown'}
    assert business_status.next_query('unknown', {'job_id': 'internal'}, summary, {}) is None
