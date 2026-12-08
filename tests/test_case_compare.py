import copy
import json
import sys

import pytest
from afxx import case_compare as c, cli, config, jobs, mcp_server
from afxx.afx import platform
from test_mcp_tools import call

SOURCE = '''from autofuse.pyautofuse import ascir
graph_hint = ascir.HintGraph('fused_0')
a = ascir.ops.Data('input', graph_hint)
a.y.dtype = ascir.dtypes.float32
b = ascir.ops.Abs('abs', graph_hint)
b.y.dtype = ascir.dtypes.float32
'''


def execution(identity, version='post7'):
    coverage = dict(candidates=1, scheduler_codegen_entered=1, scheduler_codegen_succeeded=1,
                    codegen_succeeded=1, installed=True, no_coverage=False)
    return dict(exec_uuid=identity, case_key='seed', backend='af-mlir', env=dict(torch_npu=version, autofuse_binary='a'*64),
                function_status='pass', accuracy_status='pass', shapes=[dict(shape_index=0, accuracy_status='pass')],
                detail={'contexts': {'execution': {'diagnostics': json.dumps({'autofuse_coverage': coverage}),
                        'ascir_sources': json.dumps([dict(graph='fused_0', shape_index=0, source=SOURCE)])}}},
                log='irrelevant large log'*10000)


def test_diff_environment_results_coverage_and_graph_without_raw_data():
    a, b = execution('exec-0001'), execution('exec-0002', 'post8')
    b['function_status'] = 'runtime_fail'
    b['detail']['contexts']['execution']['ascir_sources'] = b['detail']['contexts']['execution']['ascir_sources'].replace('ops.Abs', 'ops.Add').replace('dtypes.float32', 'dtypes.float16')
    b['detail']['contexts']['execution']['diagnostics'] = b['detail']['contexts']['execution']['diagnostics'].replace('"candidates": 1', '"candidates": 2')
    before = copy.deepcopy((a,b))
    value = c.compare(a,b)
    assert all(section['state'] == 'different' for section in value['sections'].values())
    assert value['same_case'] is True
    text=json.dumps(value)
    assert 'irrelevant' not in text and 'from autofuse' not in text and 'snapshots' not in value
    assert len(text) < 6000
    assert (a,b) == before
    full=c.compare(a,b,full=True)
    graph=full['snapshots']['left']['fusion_graphs'][0]
    assert graph['shape_index']==0 and graph['graph']=='fused_0'
    assert graph['ops']==[dict(op='Data',name='input',dtypes={'y':'ascir.dtypes.float32'}),
                           dict(op='Abs',name='abs',dtypes={'y':'ascir.dtypes.float32'})]
    assert 'source' not in json.dumps(full['snapshots'])


def test_missing_evidence_not_zero_or_equal():
    out=c.compare(dict(exec_uuid='exec-0001'), dict(exec_uuid='exec-0002'))
    assert all(s['state']=='unavailable' for s in out['sections'].values())
    assert out['same_case'] is None
    b=execution('exec-0002')
    b['detail']['contexts']['execution']['diagnostics'] = '{broken'
    out=c.compare(execution('exec-0001'),b)
    assert out['sections']['coverage']['state']=='unavailable'
    assert out['sections']['coverage']['available']==dict(left=True,right=False)


def test_partial_coverage_and_invalid_graph_are_incomplete():
    a=execution('exec-0001')
    a['detail']['contexts']['execution']['diagnostics'] = {'autofuse_coverage': {'candidates':0}}
    a['detail']['contexts']['execution']['ascir_sources'] = [{'graph':'g','source':'not python!','shape_index':0}]
    out=c.compare(a,a,full=True)
    assert out['sections']['coverage']['state']=='incomplete'
    assert out['sections']['fusion_graphs']['state']=='incomplete'
    assert out['snapshots']['left']['fusion_graphs'][0]['parse_state']=='unavailable'


def test_graph_source_never_executed(tmp_path):
    path=tmp_path/'must-not-exist'
    source=SOURCE+f"open({str(path)!r}, 'w').write('bad')"
    assert c.graph_summary(dict(source=source))['parse_state']=='available'
    assert not path.exists()


def test_server_graph_fallback_and_nested_json():
    a=execution('exec-0001')
    a['detail']['contexts']['execution'].pop('ascir_sources')
    a['diagnostics']={'ascir_graphs':[dict(shape_index=2,source=SOURCE)]}
    a['detail']['contexts']['execution']['diagnostics']=json.dumps(a['detail']['contexts']['execution']['diagnostics'])
    snap=c.snapshot(a)
    assert snap['coverage']['candidates']==1
    assert snap['fusion_graphs'][0]['shape_index']==2


def test_shape_results_match_by_index_not_order():
    a,b=execution('exec-0001'),execution('exec-0002')
    a['shapes']=[dict(shape_index=0,accuracy_status='pass'),dict(shape_index=1,accuracy_status='fail')]
    b['shapes']=list(reversed(a['shapes']))
    assert c.compare(a,b)['sections']['results']['state']=='equal'
    b['case_key']='another'
    assert c.compare(a,b)['same_case'] is False


def test_large_diffs_are_bounded_and_full_is_explicit():
    a,b=execution('exec-0001'),execution('exec-0002')
    a['env']={str(i):'a' for i in range(100)}
    b['env']={str(i):'b' for i in range(100)}
    out=c.compare(a,b)['sections']['environment']
    assert out['difference_count']==100 and out['returned_difference_count']==0 and out['truncated']
    section=c.compare(a,b,section='environment')
    assert list(section['sections']) == ['environment']
    assert len(section['sections']['environment']['changes']) == 100
    assert 'snapshots' not in section
    assert len(c.compare(a,b,full=True)['sections']['environment']['changes'])==100


@pytest.mark.parametrize('ids',[[],['exec-0001'],['exec-0001']*2,['exec-0001','../badid'],['exec-0001','exec-0002','exec-0003']])
def test_validate_before_http(monkeypatch,ids):
    monkeypatch.setattr(platform,'execution_detail',lambda *a:pytest.fail('must not query'))
    with pytest.raises(ValueError):c.query({},ids)


def test_cli_platform_only_and_two_reads(platform_cfg,monkeypatch,capsys):
    scopes=[]
    monkeypatch.setattr(config,'config',lambda path,scope:scopes.append(scope) or platform_cfg)
    monkeypatch.setattr(jobs,'local_preflight',lambda *a:pytest.fail('no NPU'))
    seen=[]
    monkeypatch.setattr(platform,'execution_detail',lambda cfg,identity:seen.append(identity) or execution(identity))
    monkeypatch.setattr(sys,'argv',['afxx','case','compare','--exec-uuids','exec-0001','exec-0002'])
    assert cli.cli()==0
    out=json.loads(capsys.readouterr().out)
    assert out['command']=='case compare' and out['data']['sections']['coverage']['state']=='equal'
    assert scopes==['platform'] and seen==['exec-0001','exec-0002']


def test_mcp_compare_uses_cli(monkeypatch):
    seen=[]
    async def invoke(args):
        seen.append(args)
        return 0,json.dumps(dict(ok=True,data={},error=None))
    monkeypatch.setattr(mcp_server,'invoke',invoke)
    out=call(mcp_server.create_server('/config'),'afxx_case',dict(action='compare',exec_uuids=['exec-0001','exec-0002'],full=True))
    assert not out.isError
    assert seen==[['case','compare','--config','/config','--exec-uuids','exec-0001','exec-0002','--full']]
    assert call(mcp_server.create_server(),'afxx_case',dict(action='compare',exec_uuids=['exec-0001','exec-0002'],case_key='seed')).isError
    assert call(mcp_server.create_server(),'afxx_case',dict(action='history',case_key='seed',exec_uuids=['exec-0001','exec-0002'])).isError


def test_uninstalled_probe_is_not_proof_of_zero_coverage():
    a=execution('exec-0001')
    diag=json.loads(a['detail']['contexts']['execution']['diagnostics'])
    diag['autofuse_coverage'].update(installed=False,candidates=0)
    a['detail']['contexts']['execution']['diagnostics']=diag
    out=c.compare(a,a)['sections']['coverage']
    assert out['state']=='incomplete' and out['probe_installed']=={'left':False,'right':False}


def test_failed_platform_read_is_not_reported_as_equal(monkeypatch):
    def read(cfg,identity):
        if identity=='exec-0002':
            raise c.common.WorkflowError('PLATFORM_HTTP_ERROR','not found')
        return execution(identity)
    monkeypatch.setattr(platform,'execution_detail',read)
    with pytest.raises(c.common.WorkflowError,match='not found'):
        c.query({},['exec-0001','exec-0002'])


@pytest.mark.parametrize('section', c.SECTIONS)
def test_sections_match_full_differences(section):
    a,b=execution('exec-0001'),execution('exec-0002','post8')
    b['shapes'][0]['accuracy_status']='fail'
    full=c.compare(a,b,full=True)
    selected=c.compare(a,b,section=section)
    assert selected['sections'] == {section:full['sections'][section]}
    assert selected['available_sections'] == list(c.SECTIONS)
    assert 'snapshots' not in selected


def test_many_shapes_and_parse_errors_do_not_expand_default():
    a,b=execution('exec-0001'),execution('exec-0002')
    for raw,status in ((a,'pass'),(b,'fail')):
        raw['shapes']=[{'shape_index':i,'accuracy_status':status,'log_summary':'x'*2000} for i in range(1000)]
        raw['detail']['contexts']['execution']['ascir_sources']=[
            {'shape_index':i,'graph':'g','source':'not python!'} for i in range(1000)]
    before=copy.deepcopy((a,b))
    summary=c.compare(a,b)
    graphs=summary['sections']['fusion_graphs']
    results=summary['sections']['results']
    assert graphs['parse_error_count']=={'left':1000,'right':1000}
    assert graphs['state']=='incomplete' and 'parse_errors' not in graphs
    assert results['changed_shape_count']==1000 and results['changes']==[]
    assert results['truncated'] and results['difference_count']==1000
    assert len(json.dumps(summary)) < 4000
    assert len(c.compare(a,b,section='fusion_graphs')['sections']['fusion_graphs']['parse_errors']['left'])==1000
    assert (a,b)==before


def test_key_environment_values_are_bounded_with_complete_full_snapshot():
    a,b=execution('exec-0001'),execution('exec-0002','x'*3000)
    change=c.compare(a,b)['sections']['environment']['changes'][0]
    assert change['path']=='/torch_npu' and change['right']['value_omitted']
    assert c.compare(a,b,full=True)['snapshots']['right']['environment']['torch_npu']=='x'*3000


@pytest.mark.parametrize('kwargs', [{'section':'invalid'}, {'section':'coverage','full':True}])
def test_invalid_compare_view_never_requests_platform(monkeypatch, kwargs):
    monkeypatch.setattr(platform,'execution_detail',lambda *a:pytest.fail('must not query'))
    with pytest.raises(ValueError):
        c.query({},['exec-0001','exec-0002'],**kwargs)


@pytest.mark.parametrize('section', c.SECTIONS)
def test_cli_section_routes(platform_cfg, monkeypatch, capsys, section):
    monkeypatch.setattr(config,'config',lambda *a:platform_cfg)
    monkeypatch.setattr(platform,'execution_detail',lambda cfg,identity:execution(identity))
    monkeypatch.setattr(sys,'argv',['afxx','case','compare','--exec-uuids','exec-0001','exec-0002','--section',section])
    assert cli.cli()==0
    assert list(json.loads(capsys.readouterr().out)['data']['sections'])==[section]


def test_mcp_compare_section_and_exclusivity(monkeypatch):
    seen=[]
    async def invoke(args):
        seen.append(args)
        return 0,json.dumps(dict(ok=True,data={},error=None))
    monkeypatch.setattr(mcp_server,'invoke',invoke)
    server=mcp_server.create_server('/config')
    args=dict(action='compare',exec_uuids=['exec-0001','exec-0002'],section='results')
    assert not call(server,'afxx_case',args).isError
    assert seen==[['case','compare','--config','/config','--exec-uuids','exec-0001','exec-0002','--section','results']]
    assert call(server,'afxx_case',dict(args,full=True)).isError
    assert call(server,'afxx_case',dict(action='history',case_key='seed',section='results')).isError
    assert len(seen)==1


def test_cli_full_section_conflict_before_http(platform_cfg, monkeypatch, capsys):
    monkeypatch.setattr(config,'config',lambda *a:platform_cfg)
    monkeypatch.setattr(platform,'execution_detail',lambda *a:pytest.fail('must not query'))
    monkeypatch.setattr(sys,'argv',['afxx','case','compare','--exec-uuids','exec-0001','exec-0002',
                                  '--section','results','--full'])
    assert cli.cli()==2
    assert json.loads(capsys.readouterr().out)['error']['code']=='INVALID_ARGUMENT'
