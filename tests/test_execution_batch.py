from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import sys
import threading

import pytest
from afxx import execution_batch as b, common, cli, config, jobs, mcp_server as m
from afxx.afx import platform
from test_mcp_tools import call


def test_concurrent_limit_order_and_dedup(monkeypatch):
    gate, started = threading.Event(), threading.Event()
    lock = threading.Lock()
    state = {'active':0, 'peak':0}
    reads = Counter()
    def read(cfg, identity):
        with lock:
            reads[identity] += 1
            state['active'] += 1
            state['peak'] = max(state['peak'], state['active'])
            if state['active'] == 4:
                started.set()
        try:
            assert gate.wait(5)
            return {'exec_uuid':identity, 'backend':'af-mlir'}
        finally:
            with lock:
                state['active'] -= 1
    monkeypatch.setattr(platform,'execution_detail',read)
    ids=[f'exec-{i:04d}' for i in range(8)]+['exec-0000','exec-0003']
    with ThreadPoolExecutor(max_workers=1) as driver:
        future=driver.submit(b.query,{},ids)
        try:
            assert started.wait(3), 'four reads must overlap'
            with lock:
                assert state['active']==4 and len(reads)==4
        finally:
            gate.set()
        result=future.result(timeout=5)
    assert state['peak']==4 and state['active']==0
    assert reads==Counter(dict.fromkeys(ids,1))
    assert [item['exec_uuid'] for item in result['items']]==ids
    assert result['total']==10 and result['unique_count']==8
    assert result['succeeded']==10 and result['failed']==0


def test_independent_errors_and_all_failed_are_explicit(monkeypatch):
    def read(cfg, identity):
        if identity=='exec-0001':
            raise common.WorkflowError('PLATFORM_NOT_FOUND','execution not found')
        if identity=='exec-0002':
            raise RuntimeError('unexpected internal detail')
        return {'exec_uuid':identity}
    monkeypatch.setattr(platform,'execution_detail',read)
    out=b.query({},['exec-0001','exec-0002','exec-0003'])
    assert (out['succeeded'],out['failed'])==(1,2)
    assert out['items'][0]==dict(exec_uuid='exec-0001',ok=False,data=None,error=dict(code='PLATFORM_NOT_FOUND',message='execution not found'))
    assert out['items'][1]['error']['code']=='EXECUTION_QUERY_FAILED'
    assert out['items'][2]['ok'] and out['items'][2]['error'] is None
    assert b.query({},['exec-0001','exec-0002'])['failed']==2


@pytest.mark.parametrize('ids,options',[
    ([],{}),(['exec-0001']*21,{}),(['exec-0001','../bad'],{}),
    (['exec-0001'],{'full':True,'section':'logs'}),
    (['exec-0001'],{'offset':1}),(['exec-0001'],{'section':'logs','limit':0}),
])
def test_invalid_batch_rejected_before_requests(monkeypatch,ids,options):
    monkeypatch.setattr(platform,'execution_detail',lambda *a:pytest.fail('must not query'))
    with pytest.raises(ValueError):b.query({},ids,**options)


def test_sections_and_full_apply_to_each_item(monkeypatch):
    monkeypatch.setattr(platform,'execution_detail',lambda cfg,i:dict(exec_uuid=i,log='abcdef',detail={'secret':'large'}))
    ids=['exec-0001','exec-0002']
    out=b.query({},ids,section='logs',offset=1,limit=2)
    assert all(row['data']['content']=='bc' and row['data']['next_offset']==3 for row in out['items'])
    assert all('detail' in row['data'] for row in b.query({},ids,full=True)['items'])
    assert all('detail' not in row['data'] for row in b.query({},ids)['items'])


def test_cli_batch_platform_scope(platform_cfg,monkeypatch,capsys):
    scopes=[]
    monkeypatch.setattr(config,'config',lambda path,scope:scopes.append(scope) or platform_cfg)
    monkeypatch.setattr(jobs,'local_preflight',lambda *a:pytest.fail('no NPU'))
    monkeypatch.setattr(platform,'execution_detail',lambda cfg,i:dict(exec_uuid=i))
    monkeypatch.setattr(sys,'argv',['afxx','case','execution','--exec-uuids','exec-0001','exec-0002'])
    assert cli.cli()==0
    out=json.loads(capsys.readouterr().out)
    assert out['ok'] and out['data']['succeeded']==2 and scopes==['platform']


@pytest.mark.parametrize('args', [[],['--exec-uuid','exec-0001','--exec-uuids','exec-0002']])
def test_cli_requires_exactly_one_selector(monkeypatch,capsys,args):
    monkeypatch.setattr(sys,'argv',['afxx','case','execution',*args])
    assert cli.cli()==2
    assert json.loads(capsys.readouterr().out)['error']['code']=='INVALID_ARGUMENT'


def test_mcp_batch_routes_to_cli(monkeypatch):
    seen=[]
    async def invoke(args):
        seen.append(args)
        return 0,json.dumps(dict(ok=True,data={'failed':1,'items':[]},error=None))
    monkeypatch.setattr(m,'invoke',invoke)
    out=call(m.create_server('/config'),'afxx_case_execution',dict(exec_uuids=['exec-0001','exec-0002'],section='logs',offset=1,limit=2))
    assert not out.isError and out.structuredContent['data']['failed']==1
    assert seen==[['case','execution','--config','/config','--exec-uuids','exec-0001','exec-0002','--section','logs','--offset','1','--limit','2']]
    assert call(m.create_server(),'afxx_case_execution',{}).isError
    assert call(m.create_server(),'afxx_case_execution',dict(exec_uuid='exec-0001',exec_uuids=['exec-0002'])).isError


@pytest.mark.parametrize('ids',[[],['exec-0001']*21,['bad']])
def test_mcp_batch_schema_limits(monkeypatch,ids):
    from mcp.server.fastmcp.exceptions import ToolError
    async def forbidden(*a):pytest.fail('must not invoke')
    monkeypatch.setattr(m,'invoke',forbidden)
    with pytest.raises(ToolError):call(m.create_server(),'afxx_case_execution',dict(exec_uuids=ids))
