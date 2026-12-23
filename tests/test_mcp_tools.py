import asyncio
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

pytest.importorskip('mcp')
from afxx import mcp_server as m
from afxx import mcp_operations as op


def call(server, tool, arguments):
    # Exercise FastMCP's real argument validation and invocation path.
    return asyncio.run(server._tool_manager.call_tool(tool, arguments))


@pytest.mark.parametrize('args,explicit', [(['--config','/a'],'/b'), (['--config=/a','--config=/b'],None), (['--config'],None)])
def test_config_conflict_before_execution(monkeypatch, args, explicit):
    async def forbidden(*a): pytest.fail('CLI must not execute')
    monkeypatch.setattr(m,'invoke',forbidden)
    result=call(m.create_server('/default'),'afxx_run',dict(command='client status',arguments=args,config=explicit))
    assert result.structuredContent['error']['code']=='CONFIG_CONFLICT'


def test_config_precedence_and_same_path_dedup(tmp_path):
    p=str(tmp_path/'cfg')
    args,path=m.prepare('env status',['--config='+p,'--config',p],p,'/default')
    assert args==['--config',p] and path==p
    assert m.prepare('env status',[],None,'/default')[1]=='/default'


def test_typed_preview_uses_cli_tokens(monkeypatch):
    seen=[]
    async def invoke(args):
        seen.append(args)
        return 0,json.dumps({'ok':True,'data':{'seeds':['seed']},'error':None})
    monkeypatch.setattr(m,'invoke',invoke)
    result=call(m.create_server('/config'),'afxx_issue',dict(action='preview',issue_id='F152',full=True))
    assert seen==[['issue','preview','--config','/config','--issue-id','F152','--full']]
    assert result.structuredContent['data']['seeds']==['seed']


def test_typed_replay_and_generic_have_same_invocation(monkeypatch):
    seen=[]
    async def invoke(args):
        seen.append(args)
        return 0, json.dumps({'ok': True, 'data': {'workflow_id': 'r', 'run': len(seen)}, 'error': None})
    monkeypatch.setattr(m, 'invoke', invoke)
    monkeypatch.setattr(op, 'submit', lambda *a: pytest.fail('replay must not reuse MCP receipt'))
    server=m.create_server('/config')
    call(server,'afxx_replay',dict(workflow_id='r',seed='ABC',dump=True,no_upload=True,backends=['af-legacy','af-mlir']))
    call(server,'afxx_run',dict(command='replay',workflow_id='r',arguments=['--seed','ABC','--backend','af-legacy','--backend','af-mlir','--dump','--no-upload']))
    assert seen[0]==seen[1]
    assert seen[0][-2:]==['--workflow-id','r']


def test_mutually_exclusive_replay_fields(monkeypatch):
    monkeypatch.setattr(op,'submit',lambda *a: pytest.fail('must not submit'))
    result=call(m.create_server(),'afxx_replay',dict(workflow_id='r',seed='ABC',seeds_file='/tmp/seeds'))
    assert result.structuredContent['error']['code']=='INVALID_ARGUMENT'


@pytest.mark.parametrize('options', [{}, {'backends': []}, {'backends': ['cpu', 'cpu']}])
def test_replay_submit_requires_unique_explicit_backends(monkeypatch, options):
    async def forbidden(*a):
        pytest.fail('CLI must not execute')
    monkeypatch.setattr(m, 'invoke', forbidden)
    result = call(m.create_server(), 'afxx_replay', dict(workflow_id='r', seed='ABC', **options))
    assert result.structuredContent['error']['code'] == 'INVALID_ARGUMENT'
    assert 'backends' in result.structuredContent['error']['message']


@pytest.mark.parametrize('options', [
    dict(workflow_id='one', arguments=['--workflow-id=two']),
    dict(arguments=['--workflow-id=one', '--workflow-id', 'two']),
])
def test_workflow_id_conflict(monkeypatch, options):
    monkeypatch.setattr(op,'submit',lambda *a: pytest.fail('must not submit'))
    result=call(m.create_server(),'afxx_run',dict(command='deploy', **options))
    assert result.structuredContent['error']['code']=='REQUEST_CONFLICT'


def test_typed_restart_never_submits_verify(monkeypatch):
    seen=[]
    monkeypatch.setattr(op,'submit',lambda *a: seen.append(a) or {'ok':True,'data':{},'error':None})
    call(m.create_server('/config'),'afxx_client',dict(action='restart',operation_id='restart1',timeout=10))
    assert seen[0][0]=='client restart'
    assert seen[0][1]==['client','restart','--config','/config','--timeout','10.0']


def test_schema_has_types_and_constraints():
    tools={t.name:t for t in asyncio.run(m.create_server().list_tools())}
    schema=tools['afxx_replay'].inputSchema
    assert set(schema['required'])=={'workflow_id'}
    assert schema['properties']['dump']['type']=='boolean'
    assert 'deploy_job_id' not in schema['properties']
    assert 'afxx_operation_status' in tools


def test_long_command_requires_recovery_key():
    result=call(m.create_server(),'afxx_run',dict(command='client restart'))
    assert result.structuredContent['error']['code']=='INVALID_ARGUMENT'


def test_durable_receipt_survives_server_and_preserves_cli_result(tmp_path,monkeypatch):
    monkeypatch.setattr(op,'root',lambda:tmp_path/'receipts')
    # Run the real CLI without contacting the NPU, through a detached worker.
    result=op.submit('help',['help'],None,'durable')
    # help isn't JSON: the worker must return an explicit protocol failure.
    for _ in range(100):
        result=op.status('durable')
        if result['data']['state']=='completed': break
        time.sleep(.05)
    assert result['data']['state']=='completed'
    assert result['data']['result']['error']['code']=='CLI_PROTOCOL_ERROR'
    again=op.submit('help',['help'],None,'durable')
    assert again['data']['operation_id']==result['data']['operation_id']
    assert op.submit('other',['help'],None,'durable')['error']['code']=='REQUEST_CONFLICT'
    # Fresh process can query the same durable receipt; no server task registry is needed.
    code="from pathlib import Path; from afxx import mcp_operations as o; import json; o.root=lambda:Path("+repr(str(tmp_path/'receipts'))+"); print(json.dumps(o.status('durable')))"
    fresh=json.loads(subprocess.check_output([sys.executable,'-c',code],text=True))
    assert fresh['data']['result']==result['data']['result']


def test_unknown_worker_not_resubmitted(tmp_path,monkeypatch):
    monkeypatch.setattr(op,'root',lambda:tmp_path)
    import hashlib
    d=tmp_path/hashlib.sha256(b'missing').hexdigest();d.mkdir()
    request=dict(command='client restart',config=None,submitted_at=0,worker_pid=99999999,
                 input=dict(command='client restart',arguments=['client','restart'],config=None,config_sha256=None,cwd=str(Path.cwd())))
    op.write(d/'request.json',request)
    monkeypatch.setattr(op.subprocess,'Popen',lambda *a,**k: pytest.fail('must not rerun unknown operation'))
    # ps also uses Popen, so provide a safe non-live observation separately.
    monkeypatch.setattr(op.subprocess,'run',lambda *a,**k: subprocess.CompletedProcess(a,1,'',''))
    assert op.submit('client restart',['client','restart'],None,'missing')['data']['state']=='unknown'


def test_configuration_change_before_launch(tmp_path):
    config=tmp_path/'config.yaml';config.write_text('changed')
    op.write(tmp_path/'request.json',dict(input=dict(config=str(config),config_sha256='old',arguments=['help'],cwd=str(Path.cwd()))))
    op.worker(tmp_path)
    assert json.loads((tmp_path/'result.json').read_text())['error']['code']=='CONFIG_CHANGED'


def test_real_cli_result_retained(tmp_path,monkeypatch):
    monkeypatch.setattr(op,'root',lambda:tmp_path/'receipts')
    monkeypatch.setenv('HOME',str(tmp_path))
    args=['skills','install','--agent','codex']
    op.submit('skills install',args,None,'success')
    for _ in range(100):
        result=op.status('success', full=True)
        if result['data']['state']=='completed': break
        time.sleep(.05)
    assert result['data']['result']['ok'] is True
    assert result['data']['result']['data']['agent']=='codex'
    from afxx.skills import SKILLS
    assert {item['name'] for item in result['data']['result']['data']['skills']} == set(SKILLS)
    assert op.status('absent')['error']['code']=='OPERATION_NOT_FOUND'


def test_stdio_structured_tool_and_operation_reconnect(tmp_path):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    import os
    env=dict(os.environ,HOME=str(tmp_path))
    parameters=StdioServerParameters(command=sys.executable,args=['-m','afxx.cli','mcp'],env=env)
    async def scenario():
        async with stdio_client(parameters) as (reader,writer):
            async with ClientSession(reader,writer) as session:
                await session.initialize()
                tools=await session.list_tools()
                assert any(t.name=='afxx_client' for t in tools.tools)
                # Invalid config fails in the real CLI without ever connecting to NPU.
                submitted=await session.call_tool('afxx_deploy',{'workflow_id':'stdio-deploy','config':str(tmp_path/'absent')})
                assert submitted.structuredContent['data']['workflow_id']=='stdio-deploy'
                operation_id = submitted.structuredContent['data']['operation_id']
        # Closing the first MCP session must not lose or cancel the detached invocation.
        async with stdio_client(parameters) as (reader,writer):
            async with ClientSession(reader,writer) as session:
                await session.initialize()
                for _ in range(100):
                    result=await session.call_tool('afxx_operation_status',{'operation_id':operation_id})
                    data=result.structuredContent['data']
                    if data['state']=='completed': break
                    await asyncio.sleep(.05)
                assert data['state']=='completed'
                assert data['result']['error']['code']=='CONFIG_INVALID'
    asyncio.run(scenario())


def test_detached_worker_outlives_submitter(tmp_path):
    # A disposable CLI delays its response so the submitting process exits first.
    package=tmp_path/'afxx';package.mkdir()
    (package/'__init__.py').write_text('')
    for name in ('query_views.py', 'business_status.py', 'evidence_files.py'):
        (package/name).write_text((Path(op.__file__).parent/name).read_text())
    (package/'cli.py').write_text("import time,json; time.sleep(0.5); print(json.dumps({'ok':True,'data':{'job_id':'recorded-job'},'error':None}))")
    import os
    env=dict(os.environ,PYTHONPATH=str(tmp_path))
    code="""import importlib.util,sys
from pathlib import Path
spec=importlib.util.spec_from_file_location('operations',sys.argv[1]);o=importlib.util.module_from_spec(spec);spec.loader.exec_module(o)
o.root=lambda:Path(sys.argv[2])
print(o.submit('deploy',['deploy'],None,'outlive')['data']['state'],flush=True)
"""
    receipts=tmp_path/'receipts'
    # Editable installation hooks must not fill gaps in this isolated fixture.
    output=subprocess.check_output([sys.executable,'-S','-c',code,str(Path(op.__file__).resolve()),str(receipts)],cwd=tmp_path,env=env,text=True)
    assert output.strip()=='pending'
    import hashlib
    result=receipts/hashlib.sha256(b'outlive').hexdigest()/'result.json'
    for _ in range(100):
        if result.exists():break
        time.sleep(.05)
    assert json.loads(result.read_text())['data']['job_id']=='recorded-job'


@pytest.mark.parametrize('tool,arguments,tokens', [
    ('afxx_issue', {'action':'release','issue_id':'F152','request_key':'release-1'}, ['issue','release','--config','/config','--issue-id','F152','--request-key','release-1']),
    ('afxx_case', {'action':'spec','case_key':'seed'}, ['case','spec','--config','/config','--case-key','seed']),
    ('afxx_case', {'action':'history','case_key':'seed','full':True}, ['case','history','--config','/config','--case-key','seed','--limit','10','--full']),
    ('afxx_case', {'action':'history','case_key':'seed','after':42,'limit':2}, ['case','history','--config','/config','--case-key','seed','--limit','2','--after','42']),
    ('afxx_evidence_list', {'workflow_id':'repair','run':2,'path':'/dump'}, ['replay','evidence','list','--config','/config','--workflow-id','repair','--offset','0','--run','2','--path','/dump']),
    ('afxx_evidence_list', {'workflow_id':'repair','run':2}, ['replay','evidence','list','--config','/config','--workflow-id','repair','--offset','0','--run','2']),
    ('afxx_evidence_list', {'workflow_id':'repair','run':2,'full':True}, ['replay','evidence','list','--config','/config','--workflow-id','repair','--offset','0','--run','2','--full']),
    ('afxx_evidence_fetch', {'workflow_id':'repair','run':2,'path':'/remote/a'}, ['replay','evidence','fetch','--config','/config','--workflow-id','repair','--path','/remote/a','--max-bytes','536870912','--max-files','10000','--run','2']),
])
def test_platform_tools_share_cli(monkeypatch, tool, arguments, tokens):
    async def invoke(args):
        assert args == tokens
        return 0, json.dumps({'ok':True,'data':[], 'error':None})
    monkeypatch.setattr(m, 'invoke', invoke)
    assert not call(m.create_server('/config'), tool, arguments).isError


def test_case_list_generic_mcp(monkeypatch):
    async def invoke(args):
        assert args == ['case','list','--config','/config','--backend','af-mlir','--status','fail']
        return 0,json.dumps({'ok':True,'data':{'groups':[], 'next_cursor':None},'error':None})
    monkeypatch.setattr(m,'invoke',invoke)
    result=call(m.create_server('/config'),'afxx_run',{'command':'case list','arguments':['--backend','af-mlir','--status','fail']})
    assert result.structuredContent['data']['groups'] == []
    names={tool.name for tool in asyncio.run(m.create_server().list_tools())}
    assert 'afxx_case_list' not in names


@pytest.mark.parametrize('tool,arguments,tokens', [
    ('afxx_case_execution', {'exec_uuid':'exec-0001'}, ['case','execution','--exec-uuid','exec-0001']),
    ('afxx_verify', {'action':'status','issue_id':'F152','round_no':2}, ['verify','status','--issue-id','F152','--round-no','2']),
    ('afxx_evidence_list', {'workflow_id':'a'*32,'offset':10}, ['replay','evidence','list','--workflow-id','a'*32,'--offset','10']),
    ('afxx_evidence_fetch', {'workflow_id':'a'*32,'path':'/remote/dump/a b.mlir'}, ['replay','evidence','fetch','--workflow-id','a'*32,'--path','/remote/dump/a b.mlir','--max-bytes','536870912','--max-files','10000']),
    ('afxx_evidence_fetch', {'workflow_id':'a'*32,'path':'/remote/a','max_bytes':1024,'max_files':2}, ['replay','evidence','fetch','--workflow-id','a'*32,'--path','/remote/a','--max-bytes','1024','--max-files','2']),
])
def test_diagnostic_tools_share_cli(monkeypatch, tool, arguments, tokens):
    payload={'ok':False,'data':None,'error':{'code':'EVIDENCE_UNAVAILABLE','message':'missing'}}
    async def invoke(args):
        command_end = next(i for i, token in enumerate(tokens) if token.startswith('--'))
        assert args == tokens[:command_end]+['--config','/explicit']+tokens[command_end:]
        return 2,json.dumps(payload)
    monkeypatch.setattr(m,'invoke',invoke)
    result=call(m.create_server('/default'),tool,dict(arguments,config='/explicit'))
    assert result.isError and result.structuredContent == payload


@pytest.mark.parametrize('tool,args', [
    ('afxx_case_execution', {'exec_uuid':'123'}),
    ('afxx_verify', {'action':'status','issue_id':'F152','round_no':0}),
    ('afxx_verify', {'action':'status','issue_id':'../F152','round_no':1}),
    ('afxx_evidence_list', {'workflow_id':'../bad'}),
    ('afxx_evidence_list', {'workflow_id':'a'*32,'offset':-1}),
    ('afxx_evidence_fetch', {'workflow_id':'a'*32,'path':'/remote/a','max_bytes':0}),
    ('afxx_evidence_fetch', {'workflow_id':'a'*32,'path':'/remote/a','max_files':0}),
    ('afxx_evidence_list', {'workflow_id':'repair','run':0}),
    ('afxx_evidence_fetch', {'workflow_id':'repair','run':-1,'path':'/remote/a'}),
    ('afxx_evidence_list', {'job_id':'a'*32}),
])
def test_diagnostic_tool_schema_rejects_invalid_args(monkeypatch, tool, args):
    from mcp.server.fastmcp.exceptions import ToolError
    async def forbidden(*a): pytest.fail('must not execute CLI')
    monkeypatch.setattr(m,'invoke',forbidden)
    with pytest.raises(ToolError):
        call(m.create_server(),tool,args)


@pytest.mark.parametrize('path', ['relative/file', '/remote/../secret'])
def test_evidence_fetch_rejects_invalid_remote_path(monkeypatch,path):
    async def forbidden(*a): pytest.fail('must not execute CLI')
    monkeypatch.setattr(m,'invoke',forbidden)
    result=call(m.create_server(),'afxx_evidence_fetch',{'workflow_id':'a'*32,'path':path})
    assert result.structuredContent['error']['code']=='INVALID_ARGUMENT'


@pytest.mark.parametrize('action', ['start','stop','shutdown','restart'])
def test_client_actions_require_operation_id(monkeypatch,action):
    monkeypatch.setattr(op,'submit',lambda *a: pytest.fail('missing key must not submit'))
    result=call(m.create_server(),'afxx_client',{'action':action})
    assert result.structuredContent['error']['code']=='INVALID_ARGUMENT'


@pytest.mark.parametrize('action', ['start','stop','shutdown','restart'])
def test_client_actions_dispatch_same_lifecycle(monkeypatch,action):
    seen=[]
    monkeypatch.setattr(op,'submit',lambda *a: seen.append(a) or {'ok':True,'data':{},'error':None})
    call(m.create_server('/config'),'afxx_client',{'action':action,'operation_id':'client-1'})
    assert seen[0][0]=='client '+action
    assert seen[0][1]==['client',action,'--config','/config','--timeout','300']


def test_client_status_direct_and_no_request_key(monkeypatch):
    async def invoke(args):
        assert args==['client','status','--config','/config','--timeout','30']
        return 0,json.dumps({'ok':True,'data':{'state':'running'},'error':None})
    monkeypatch.setattr(m,'invoke',invoke)
    monkeypatch.setattr(op,'submit',lambda *a: pytest.fail('status must not submit'))
    server=m.create_server('/config')
    assert call(server,'afxx_client',{'action':'status'}).structuredContent['data']['state']=='running'
    assert call(server,'afxx_client',{'action':'status','operation_id':'unused'}).isError
    names={t.name for t in asyncio.run(server.list_tools())}
    assert 'afxx_client' in names
    assert not names.intersection({'afxx_client_'+a for a in ('status','start','stop','restart')})


@pytest.mark.parametrize('action', ['claim','preview','verify','release'])
def test_issue_requires_explicit_identity(monkeypatch,action):
    from mcp.server.fastmcp.exceptions import ToolError
    async def forbidden(*a): pytest.fail('must not execute')
    monkeypatch.setattr(m,'invoke',forbidden)
    monkeypatch.setattr(op,'submit',lambda *a: pytest.fail('must not submit'))
    with pytest.raises(ToolError):
        call(m.create_server(),'afxx_issue',{'action':action,'workflow_id':'r'})


@pytest.mark.parametrize('args', [
    {'action':'claim'},
    {'action':'verify','round_no':1},
    {'action':'preview','request_key':'r'},
    {'action':'claim','request_key':'r','full':False},
    {'action':'release','request_key':'r','full':False},
    {'action':'verify','full':False},
])
def test_issue_action_parameter_contract(monkeypatch,args):
    async def forbidden(*a): pytest.fail('must not execute')
    monkeypatch.setattr(m,'invoke',forbidden)
    monkeypatch.setattr(op,'submit',lambda *a: pytest.fail('must not submit'))
    tool = 'afxx_verify' if args['action'] == 'verify' else 'afxx_issue'
    args = dict(args, action='submit') if args['action'] == 'verify' else args
    result=call(m.create_server(),tool,dict(args,issue_id='F152'))
    assert result.structuredContent['error']['code']=='INVALID_ARGUMENT'


def test_issue_claim_explicit_and_verify_async(monkeypatch):
    async def invoke(args):
        assert args==['issue','claim','--config','/config','--issue-id','F152','--request-key','r']
        return 0,json.dumps({'ok':True,'data':{'issue_id':'F152'},'error':None})
    monkeypatch.setattr(m,'invoke',invoke)
    server=m.create_server('/config')
    assert not call(server,'afxx_issue',{'action':'claim','issue_id':'F152','request_key':'r'}).isError
    seen=[]
    monkeypatch.setattr(op,'submit',lambda *a: seen.append(a) or {'ok':True,'data':{},'error':None})
    call(server,'afxx_verify',{'action':'submit','issue_id':'F152'})
    assert seen[0][:3]==('verify submit',['verify','submit','--config','/config','--issue-id','F152'],'/config')
    assert seen[0][3] != 'v'
    names={t.name for t in asyncio.run(server.list_tools())}
    assert 'afxx_issue' in names
    assert not names.intersection({'afxx_issue_'+a for a in ('claim','preview','verify','release')})


@pytest.mark.parametrize('args', [
    {'action':'spec','case_key':'seed','limit':50},
    {'action':'spec','case_key':'seed','after':0},
])
def test_case_spec_rejects_pagination(monkeypatch,args):
    async def forbidden(*a): pytest.fail('must not invoke')
    monkeypatch.setattr(m,'invoke',forbidden)
    assert call(m.create_server(),'afxx_case',args).structuredContent['error']['code']=='INVALID_ARGUMENT'


def test_consolidated_tool_inventory():
    names={t.name for t in asyncio.run(m.create_server().list_tools())}
    assert 'afxx_case' in names
    assert not names.intersection({'afxx_case_spec','afxx_case_history','afxx_retest_list','afxx_issue_tasks'})
    assert 'afxx_deploy_wait' in names
    assert 'afxx_test' in names
    assert 'afxx_job_status' not in names
    assert 'afxx_evidence_read' not in names
    assert 'afxx_evidence_fetch' in names
    assert 'afxx_test_wait' in names
    assert len(names)==15


def test_verify_check_mcp_is_direct_readonly(monkeypatch):
    async def invoke(args):
        assert args==['verify','status','--config','/config','--issue-id','F152','--round-no','1']
        return 0,json.dumps({'ok':True,'data':{'state':'running','timed_out':True},'error':None})
    monkeypatch.setattr(m,'invoke',invoke)
    monkeypatch.setattr(op,'submit',lambda *a:pytest.fail('must not submit'))
    r=call(m.create_server('/config'),'afxx_verify',{'action':'status','issue_id':'F152','round_no':1})
    assert r.structuredContent['data']['timed_out']


@pytest.mark.parametrize('options',[{}, {'round_no':1,'operation_id':'x'}, {'round_no':1,'timeout':10}])
def test_verify_check_mcp_constraints(monkeypatch,options):
    async def invoke(*a): pytest.fail('must not execute')
    monkeypatch.setattr(m,'invoke',invoke)
    r=call(m.create_server(),'afxx_verify',dict(action='status',issue_id='F152',**options))
    assert r.isError


@pytest.mark.parametrize('command,options', [('replay list', []), ('replay status', ['--run', '2'])])
def test_replay_history_mcp_forwards_group(monkeypatch, command, options):
    async def invoke(args):
        assert args == [*command.split(), '--config', '/config', *options, '--workflow-id', 'repair']
        return 0, json.dumps({'ok': True, 'data': {}, 'error': None})
    monkeypatch.setattr(m, 'invoke', invoke)
    monkeypatch.setattr(op, 'submit', lambda *a: pytest.fail('history must not create operations'))
    assert not call(m.create_server('/config'), 'afxx_run', dict(command=command, arguments=options, workflow_id='repair')).isError


@pytest.mark.parametrize('command', ['replay', 'replay status'])
def test_replay_and_status_reject_conflicting_group(monkeypatch, command):
    async def forbidden(*a):
        pytest.fail('conflicting request must not execute')
    monkeypatch.setattr(m, 'invoke', forbidden)
    result = call(m.create_server(), 'afxx_run', dict(command=command, workflow_id='one', arguments=['--workflow-id', 'two']))
    assert result.structuredContent['error']['code'] == 'REQUEST_CONFLICT'


@pytest.mark.parametrize('arguments', [[], ['--detach']])
def test_mcp_deploy_always_detaches(arguments):
    args, _ = m.prepare('deploy', arguments, None, '/config')
    assert args.count('--detach') == 1


def test_deploy_schema_has_no_issue_binding():
    tools = asyncio.run(m.create_server().list_tools())
    deploy = next(tool for tool in tools if tool.name == "afxx_deploy")
    assert "issue_id" not in deploy.inputSchema["properties"]


def test_summary_mcp_forwards_optional_override(monkeypatch):
    seen = []
    async def invoke(args):
        seen.append(args)
        return 0, json.dumps({'ok': True, 'data': {}, 'error': None})
    monkeypatch.setattr(m, 'invoke', invoke)
    server = m.create_server('/config')
    base = dict(command='issue submit-summary', arguments=['--issue-id', 'F152', '--summary-file', '/summary.yaml'])
    assert not call(server, 'afxx_run', base).isError
    assert '--workflow-id' not in seen[0]
    assert not call(server, 'afxx_run', dict(base, request_key='manual-summary')).isError
    assert seen[1][-2:] == ['--request-key', 'manual-summary']


def test_case_execution_tool_replaces_execution_show(monkeypatch):
    server = m.create_server("/explicit")
    names = {tool.name for tool in asyncio.run(server.list_tools())}
    assert "afxx_case_execution" in names
    assert "afxx_execution_show" not in names
    async def invoke(args):
        assert args == ["case", "execution", "--config", "/explicit", "--exec-uuid", "exec-0001"]
        return 0, json.dumps({"ok": True, "data": {"exec_uuid": "exec-0001"}})
    monkeypatch.setattr(m, "invoke", invoke)
    result = call(server, "afxx_run", {"command": "case execution", "arguments": ["--exec-uuid", "exec-0001"]})
    assert result.structuredContent["data"]["exec_uuid"] == "exec-0001"


@pytest.mark.parametrize('action,arguments', [
    ('issue release', {'workflow_id':'old'}),
    ('issue submit-summary', {'workflow_id':'old'}),
    ('case history', {'request_key':'wrong'}),
    ('issue release', {'request_key':'one', 'arguments':['--request-key','two']}),
])
def test_mcp_mutation_key_rejects_wrong_scope_or_conflict(monkeypatch, action, arguments):
    async def forbidden(*args): pytest.fail('must not invoke CLI')
    monkeypatch.setattr(m, 'invoke', forbidden)
    assert call(m.create_server(), 'afxx_run', dict(command=action, **arguments)).isError


def test_mcp_release_key_optional(monkeypatch):
    async def invoke(args):
        assert '--request-key' not in args and '--workflow-id' not in args
        return 0, json.dumps({'ok':True,'data':{},'error':None})
    monkeypatch.setattr(m, 'invoke', invoke)
    assert not call(m.create_server(), 'afxx_issue', {'action':'release','issue_id':'F152'}).isError


def test_mcp_replay_has_no_upload_switch():
    tools = asyncio.run(m.create_server().list_tools())
    replay = next(t for t in tools if t.name == 'afxx_replay')
    assert 'upload' not in replay.inputSchema['properties']


@pytest.mark.parametrize('tool,arguments,expected', [
    ('afxx_case_execution', {'exec_uuid':'exec-0001','full':True}, ['case','execution','--exec-uuid','exec-0001','--full']),
    ('afxx_case_execution', {'exec_uuid':'exec-0001','section':'logs','offset':10,'limit':20},
     ['case','execution','--exec-uuid','exec-0001','--section','logs','--offset','10','--limit','20']),
    ('afxx_verify', {'action':'status','issue_id':'F001','round_no':1,'full':True},
     ['verify','status','--issue-id','F001','--round-no','1','--full']),
])
def test_query_full_tools_forward_option(monkeypatch,tool,arguments,expected):
    seen=[]
    async def invoke(args):
        seen.append(args)
        return 0,json.dumps({'ok':True,'data':{},'error':None})
    monkeypatch.setattr(m,'invoke',invoke)
    call(m.create_server("/config"),tool,arguments)
    assert seen==[expected[:2] + ["--config", "/config"] + expected[2:]]


def test_operation_tool_full_option(monkeypatch):
    seen=[]
    def status(identity,full=False):
        seen.append((identity,full))
        return {'ok':True,'data':{},'error':None}
    monkeypatch.setattr(op,'status',status)
    server=m.create_server()
    call(server,'afxx_operation_status',{'operation_id':'op'})
    call(server,'afxx_operation_status',{'operation_id':'op','full':True})
    assert seen==[('op',False),('op',True)]


@pytest.mark.parametrize('tool,args', [
    ('afxx_issue', {'action':'claim', 'issue_id':'MF2768', 'request_key':'claim-mf'}),
    ('afxx_verify', {'action':'status','issue_id':'MF2768', 'round_no':1}),
])
def test_mcp_accepts_multiletter_issue_ids(monkeypatch, tool, args):
    seen=[]
    async def invoke(argv):
        seen.append(argv)
        return 0,json.dumps({'ok':True,'data':{'issue_id':'MF2768'},'error':None})
    monkeypatch.setattr(m,'invoke',invoke)
    result=call(m.create_server('/config'),tool,args)
    assert not result.isError
    assert seen[0][seen[0].index('--issue-id')+1] == 'MF2768'


@pytest.mark.parametrize("action", ["verify", "preview", "claim"])
def test_issue_removed_deploy_reference_rejected(monkeypatch, action):
    from mcp.server.fastmcp.exceptions import ToolError
    server = m.create_server()
    schema = next(t.inputSchema for t in asyncio.run(server.list_tools()) if t.name == "afxx_issue")
    assert "deploy_job_id" not in schema["properties"]
    assert schema["additionalProperties"] is False
    monkeypatch.setattr(op, "submit", lambda *a: pytest.fail("must not submit"))
    async def forbidden(*a): pytest.fail("must not invoke CLI")
    monkeypatch.setattr(m, "invoke", forbidden)
    with pytest.raises(ToolError):
        call(server, "afxx_issue", {"action": action, "issue_id": "MF2768", "workflow_id": "repair", "deploy_job_id": "old-deploy"})


@pytest.mark.parametrize("arguments", [[], ["--non-interactive", "--source", "/tmp"]])
def test_config_init_not_executable_through_mcp(monkeypatch, arguments):
    from mcp.server.fastmcp.exceptions import ToolError
    server = m.create_server()
    schema = next(t.inputSchema for t in asyncio.run(server.list_tools()) if t.name == "afxx_run")
    assert "config init" not in schema["properties"]["command"]["enum"]
    async def forbidden(*a): pytest.fail("must not invoke CLI")
    monkeypatch.setattr(m, "invoke", forbidden)
    monkeypatch.setattr(op, "submit", lambda *a: pytest.fail("must not submit"))
    with pytest.raises(ToolError):
        call(server, "afxx_run", {"command": "config init", "arguments": arguments})


def test_config_init_help_remains_readonly(monkeypatch):
    async def invoke(arguments):
        assert arguments == ["config", "init", "--help"]
        return 0, "configuration help"
    monkeypatch.setattr(m, "invoke", invoke)
    assert call(m.create_server(), "afxx_help", {"command": "config init"}) == "configuration help"


def test_removed_replay_compare_not_exposed(monkeypatch):
    from mcp.server.fastmcp.exceptions import ToolError
    server = m.create_server()
    schema = next(t.inputSchema for t in asyncio.run(server.list_tools()) if t.name == 'afxx_run')
    assert 'replay compare' not in schema['properties']['command']['enum']
    async def forbidden(*a): pytest.fail('must not execute CLI')
    monkeypatch.setattr(m, 'invoke', forbidden)
    with pytest.raises(ToolError):
        call(server, 'afxx_run', {'command': 'replay compare', 'arguments': ['--workflow-id', 'repair', '--runs', '1', '2']})


def test_generic_deploy_status_forwards_group(monkeypatch):
    async def invoke(args):
        assert args == ["deploy", "status", "--config", "/config", "--run", "2", "--workflow-id", "repair"]
        return 0, json.dumps({"ok": True, "data": {"state": "running"}, "error": None})
    monkeypatch.setattr(m, "invoke", invoke)
    assert not call(m.create_server("/config"), "afxx_run", {"command": "deploy status", "workflow_id": "repair", "arguments": ["--run", "2"]}).isError


def test_deploy_status_full_and_removed_show(monkeypatch):
    from mcp.server.fastmcp.exceptions import ToolError
    async def invoke(args):
        assert args == ["deploy", "status", "--config", "/config", "--full", "--workflow-id", "repair"]
        return 0, json.dumps({"ok": True, "data": {}, "error": None})
    monkeypatch.setattr(m, "invoke", invoke)
    server = m.create_server("/config")
    assert not call(server, "afxx_run", {"command": "deploy status", "workflow_id": "repair", "arguments": ["--full"]}).isError
    with pytest.raises(ToolError):
        call(server, "afxx_run", {"command": "deploy show", "workflow_id": "repair"})




@pytest.mark.parametrize("kind", ["deploy", "replay"])
@pytest.mark.parametrize("action", ["list", "status"])
def test_group_queries_share_cli(monkeypatch, kind, action):
    async def invoke(argv):
        expected = [kind, action, "--config", "/config", "--workflow-id", "group"]
        if action == "status": expected += ["--run", "2", "--full"]
        assert argv == expected
        return 0, json.dumps({"ok": True, "data": {"state": "running"}, "error": None})
    monkeypatch.setattr(m, "invoke", invoke)
    monkeypatch.setattr(op, "submit", lambda *a: pytest.fail("read must not submit operation"))
    args = dict(action=action, workflow_id="group")
    if action == "status": args.update(run=2, full=True)
    assert not call(m.create_server("/config"), "afxx_" + kind, args).isError


def test_group_list_rejects_status_options():
    assert call(m.create_server(), "afxx_replay", dict(action="list", workflow_id="g", full=True)).isError


@pytest.mark.parametrize("tool,args", [("afxx_deploy", {"source": "/src"}), ("afxx_replay", {"seed": "seed"})])
def test_group_queries_reject_submit_options(tool, args):
    assert call(m.create_server(), tool, dict(args, action="status", workflow_id="g")).isError



def test_client_full_routes_to_cli(monkeypatch):
    async def invoke(argv):
        assert argv == ["client", "status", "--config", "/config", "--timeout", "30", "--full"]
        return 0, json.dumps({"ok": True, "data": {}, "error": None})
    monkeypatch.setattr(m, "invoke", invoke)
    assert not call(m.create_server("/config"), "afxx_client", {"action": "status", "full": True}).isError



@pytest.mark.parametrize('action', ['fuzz-start','fuzz-stop','retest-start','retest-stop'])
def test_workload_mcp_forwards_control(monkeypatch, action):
    seen = []
    monkeypatch.setattr(op, 'submit', lambda *a,**kw: seen.append((a,kw)) or {'ok':True,'data':{'state':'pending'},'error':None})
    assert not call(m.create_server(), 'afxx_client', {'action':action,'operation_id':'control'}).isError
    assert seen and ('client '+action.replace('-', ' ')) in str(seen)


@pytest.mark.parametrize('action', ['fuzz-status','retest-status'])
def test_workload_status_mcp_is_read_only(monkeypatch, action):
    async def invoke(argv):
        assert argv == ['client',*action.split('-'),'--config','/config','--timeout','30']
        return 0,json.dumps({'ok':True,'data':{'state':'running'},'error':None})
    monkeypatch.setattr(m,'invoke',invoke)
    monkeypatch.setattr(op,'submit',lambda *a:pytest.fail('query must not submit operation'))
    assert not call(m.create_server('/config'),'afxx_client',{'action':action}).isError


def test_generic_shutdown_uses_durable_operation(monkeypatch):
    seen = []
    monkeypatch.setattr(op, 'submit', lambda *a: seen.append(a) or {'ok':True,'data':{},'error':None})
    call(m.create_server('/config'), 'afxx_run', {'command':'client shutdown','operation_id':'shutdown-1',
                                      'arguments':['--timeout','120']})
    assert seen[0][0] == 'client shutdown'
    assert seen[0][1] == ['client','shutdown','--config','/config','--timeout','120']


@pytest.mark.parametrize('full', [False, True])
@pytest.mark.parametrize('command,expected', [('deploy', 'workflow_id'), ('env init', 'job_id'),
                                               ('issue claim', 'request_key')])
def test_legacy_receipt_keeps_lookup_and_returns_named_identity(tmp_path, monkeypatch, command, expected, full):
    import hashlib
    monkeypatch.setattr(op, 'root', lambda: tmp_path)
    directory = tmp_path / hashlib.sha256(b'old-operation').hexdigest()
    directory.mkdir()
    arguments = command.split() + (['--request-id', 'repair'] if command == 'deploy' else [])
    op.write(directory/'request.json', dict(request_id='old-operation', command=command, config=None,
                                          input=dict(arguments=arguments)))
    stored = dict(ok=True, command=command, data=dict(request_id='repair', state='success',
                  afx_receipt=dict(request_id='afx-batch')), error=None)
    op.write(directory/'result.json', stored)
    result = op.status('old-operation', full=full)['data']
    assert result['operation_id'] == 'old-operation' and 'request_id' not in result
    if command == 'deploy':
        assert result['workflow_id'] == 'repair'
    assert result['result']['data'][expected] == 'repair'
    assert 'request_id' not in result['result']['data']
    assert json.loads((directory/'result.json').read_text()) == stored
    if full:
        assert result['result']['data']['afx_receipt']['request_id'] == 'afx-batch'


@pytest.mark.parametrize('arguments', [
    dict(command='client restart', workflow_id='wrong'),
    dict(command='verify wait', workflow_id='wrong', arguments=['--issue-id', 'F152', '--round-no', '1']),
    dict(command='deploy', workflow_id='repair', operation_id='wrong'),
    dict(command='env init', operation_id='wrong'),
    dict(command='replay', workflow_id='repair', operation_id='wrong'),
])
def test_generic_dispatch_rejects_identity_in_wrong_role(monkeypatch, arguments):
    monkeypatch.setattr(op, 'submit', lambda *a: pytest.fail('must not submit'))
    result = call(m.create_server(), 'afxx_run', arguments)
    assert result.structuredContent['error']['code'] == 'INVALID_ARGUMENT'


def test_generic_deploy_wait_separates_group_and_receipt(monkeypatch):
    seen = []
    monkeypatch.setattr(op, 'submit', lambda *a: seen.append(a) or dict(ok=True, data={}, error=None))
    result = call(m.create_server('/config'), 'afxx_run', dict(command='deploy wait',
                  workflow_id='repair', operation_id='wait-repair-1', arguments=['--run', '1']))
    assert not result.isError
    assert seen[0][3] == 'wait-repair-1'
    assert seen[0][1][-2:] == ['--workflow-id', 'repair']
    assert '--operation-id' not in seen[0][1]


@pytest.mark.parametrize("full", [False, True])
def test_mcp_large_result_only_in_structured_content(monkeypatch, full):
    detail = "unique-diagnostic-body" * 10000
    payload = {"schema_version": 1, "ok": True, "command": "case execution",
               "data": {"exec_uuid": "exec-0001", "diagnostics": detail}, "error": None}
    async def invoke(args):
        assert ("--full" in args) == full
        return 0, json.dumps(payload)
    monkeypatch.setattr(m, "invoke", invoke)
    result = call(m.create_server(), "afxx_case_execution", {"exec_uuid": "exec-0001", "full": full})
    assert result.structuredContent == payload and not result.isError
    text = result.content[0].text
    assert len(text) < 600 and "unique-diagnostic-body" not in text
    assert "structuredContent" in text


@pytest.mark.parametrize("ok,code", [(False, 0), (True, 2)])
def test_mcp_error_summary_preserves_full_diagnostic(ok, code):
    payload = {"ok": ok, "command": "deploy", "data": None,
               "error": {"code": "BUILD_FAILED", "message": "compile error " * 1000}}
    result = m.tool_result(payload, code)
    assert result.isError
    assert {k: result.structuredContent[k] for k in payload} == payload
    text = result.content[0].text
    assert "BUILD_FAILED" in text and "截断" in text and len(text) < 600
    assert payload["error"]["message"] not in text


@pytest.mark.parametrize("state", ["running", "completed", "failed"])
def test_mcp_call_success_does_not_claim_task_success(state):
    payload = {"ok": True, "command": "status", "data": {"state": state}, "error": None}
    result = m.tool_result(payload)
    assert not result.isError
    assert f"state={state}" in result.content[0].text
    assert "调用成功不代表任务完成或用例通过" in result.content[0].text


def test_deploy_ci_arguments_and_read_rejection(monkeypatch):
    seen = []
    monkeypatch.setattr(op, 'submit', lambda *a, **kw: seen.append((a, kw)) or {'ok': True, 'data': {'state': 'pending'}, 'error': None})
    result = call(m.create_server(), 'afxx_deploy', dict(workflow_id='pr3175', ci_package=True, confirm_package='confirmed'))
    assert not result.isError
    assert '--ci-package' in seen[0][0][1]
    assert '--confirm-package' in seen[0][0][1]
    assert call(m.create_server(), 'afxx_deploy', dict(workflow_id='pr3175', action='status', ci_package=True)).isError


@pytest.mark.parametrize("wait_tool", ["afxx_deploy_wait", "afxx_test_wait"])
def test_deploy_wait_blocking_timeout_and_resume(monkeypatch, wait_tool):
    submissions = []
    payload = {'ok': True, 'command': 'mcp operation',
               'data': {'operation_id': 'wait-1', 'state': 'pending'}, 'error': None}
    def submit(*args):
        submissions.append(args)
        return payload
    monkeypatch.setattr(op, 'submit', submit)
    monkeypatch.setattr(op, 'status', lambda identity: payload)
    server = m.create_server('/config')
    args = dict(workflow_id='repair', operation_id='wait-1', run=1)
    first = call(server, wait_tool, dict(**args, blocking=True, wait_timeout=0.01))
    assert first.structuredContent['data'] == {'operation_id': 'wait-1', 'state': 'pending'}
    payload = {**payload, 'data': {'operation_id': 'wait-1', 'state': 'completed',
                                 'result': {'ok': False, 'error': {'code': 'BUILD_FAILED'}}}}
    second = call(server, wait_tool, dict(**args, blocking=True, wait_timeout=300))
    assert second.structuredContent['data']['result']['ok'] is False
    assert submissions[0] == submissions[1]  # Same durable request, irrespective of call wait budget.
    assert '--timeout' not in submissions[0][1]


@pytest.mark.parametrize("wait_tool", ["afxx_deploy_wait", "afxx_test_wait"])
def test_deploy_wait_background_does_not_wait(monkeypatch, wait_tool):
    monkeypatch.setattr(op, 'submit', lambda *args: {'ok': True, 'data': {'state': 'pending'}, 'error': None})
    async def forbidden(*args):
        pytest.fail('background mode must return immediately')
    monkeypatch.setattr(op, 'wait', forbidden)
    call(m.create_server('/config'), wait_tool, dict(workflow_id='repair', operation_id='wait-1'))


@pytest.mark.parametrize('seconds', [0, -1, 301, float('inf'), float('nan')])
@pytest.mark.parametrize("wait_tool", ["afxx_deploy_wait", "afxx_test_wait"])
def test_deploy_wait_rejects_invalid_call_budget(monkeypatch, seconds, wait_tool):
    monkeypatch.setattr(op, 'submit', lambda *args: pytest.fail('invalid budget must not submit'))
    with pytest.raises(Exception, match='wait_timeout'):
        call(m.create_server(), wait_tool, dict(workflow_id='repair', operation_id='wait-1',
                                                      blocking=True, wait_timeout=seconds))


def test_receipt_wait_completes_and_preserves_result(monkeypatch):
    pending = {'ok': True, 'data': {'state': 'pending', 'operation_id': 'wait-1'}}
    completed = {'ok': True, 'data': {'state': 'completed', 'operation_id': 'wait-1', 'result': {'ok': True}}}
    monkeypatch.setattr(op, 'status', lambda identity: completed)
    assert asyncio.run(op.wait('wait-1', 0.01, pending)) == completed


@pytest.mark.parametrize('state', ['unknown', 'completed'])
def test_receipt_wait_returns_nonpending_immediately(monkeypatch, state):
    payload = {'ok': True, 'data': {'state': state, 'operation_id': 'wait-1'}}
    monkeypatch.setattr(op, 'status', lambda *args: pytest.fail('must not poll'))
    assert asyncio.run(op.wait('wait-1', 300, payload)) == payload


def test_receipt_wait_cancellation_leaves_operation_available(monkeypatch):
    payload = {'ok': True, 'data': {'state': 'pending', 'operation_id': 'wait-1'}}
    monkeypatch.setattr(op, 'status', lambda identity: payload)
    async def scenario():
        task = asyncio.create_task(op.wait('wait-1', 300, payload))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert op.status('wait-1') == payload
    asyncio.run(scenario())


@pytest.mark.parametrize("wait_tool", ["afxx_deploy_wait", "afxx_test_wait"])
def test_blocking_wait_reuses_durable_worker_and_rejects_changed_run(tmp_path, monkeypatch, wait_tool):
    monkeypatch.setattr(op, 'root', lambda: tmp_path/'receipts')
    launches = []
    class Child:
        pid = 123
        def poll(self):
            return None
    monkeypatch.setattr(op.subprocess, 'Popen', lambda *a, **k: launches.append(a) or Child())
    monkeypatch.setattr(op, 'status', lambda identity: {'ok': True, 'command': 'mcp operation',
                        'data': {'operation_id': identity, 'state': 'pending'}, 'error': None})
    monkeypatch.setattr(op, '_CHILDREN', [])
    server = m.create_server(str(tmp_path/'config'))
    args = dict(workflow_id='repair', operation_id='wait-durable', run=1)
    call(server, wait_tool, args)
    resumed = call(server, wait_tool, dict(**args, blocking=True, wait_timeout=0.01))
    assert resumed.structuredContent['data']['operation_id'] == 'wait-durable'
    assert len(launches) == 1
    conflict = call(server, wait_tool, dict(**{**args, 'run': 2}, blocking=True))
    assert conflict.structuredContent['error']['code'] == 'REQUEST_CONFLICT'
    assert len(launches) == 1


@pytest.mark.parametrize("options", [{}, {"dump": False}, {"dump": True}])
def test_replay_dump_parameter_controls_cli_flag(monkeypatch, options):
    seen = []
    async def invoke(args):
        seen.append(args)
        return 0, json.dumps({'ok': True, 'data': {}, 'error': None})
    monkeypatch.setattr(m, 'invoke', invoke)
    call(m.create_server('/config'), 'afxx_replay', dict(workflow_id='r', seed='ABC', backends=['cpu'], **options))
    assert ('--dump' in seen[0]) is options.get('dump', False)


@pytest.mark.parametrize('role,scope', [('affected', 'current'), ('regression', 'all')])
def test_issue_cases_scope_generic_mcp(monkeypatch, role, scope):
    arguments = ['--issue-id', 'F14437', '--role', role, '--scope', scope, '--after', '100']
    data = {'cases': [{'case_key': 'seed'}], 'next_cursor': None}
    async def invoke(args):
        assert args == ['issue', 'cases', '--config', '/config', *arguments]
        return 0, json.dumps({'ok': True, 'data': data, 'error': None})
    monkeypatch.setattr(m, 'invoke', invoke)
    result = call(m.create_server('/config'), 'afxx_run', {'command': 'issue cases', 'arguments': arguments})
    assert result.structuredContent['data'] == data


def test_environment_alias_forwarding(monkeypatch):
    from afxx.business_status import context_from_arguments, enrich, mcp_next_query
    seen = []

    async def invoke(args):
        seen.append(args)
        return 0, json.dumps({'ok': True, 'data': {}})

    def submit(command, args, path, receipt_id):
        seen.append(args)
        return {'ok': True, 'data': {'state': 'pending'}}

    monkeypatch.setattr(m, 'invoke', invoke)
    monkeypatch.setattr(op, 'submit', submit)
    server = m.create_server('/config')
    call(server, 'afxx_deploy', dict(env_name='one', action='status', workflow_id='F001'))
    call(server, 'afxx_run', dict(env_name='two', command='env update', arguments=['--afx', 'latest']))
    assert seen[0][:3] == ['one', 'deploy', 'status']
    assert seen[1][:3] == ['two', 'env', 'update']
    result = enrich({'command': 'env', 'ok': True, 'data': {'state': 'running', 'job_id': 'ENV-UPDATE-X'}},
                    context_from_arguments(seen[1]))
    assert mcp_next_query(result)['next_query']['arguments'] == {
        'env_name': 'two', 'config': '/config', 'command': 'env status', 'arguments': ['--job-id', 'ENV-UPDATE-X']}
