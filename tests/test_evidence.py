"""Evidence pagination, confinement and truthful AFX provenance."""
import json
from pathlib import Path
import subprocess
import sys

import pytest
from afxx.afx import replay
from afxx import jobs, cli, config, replay_runs
from afxx.afx.replay import fetch_manifest
from afxx.evidence_files import file_digest


@pytest.fixture
def scene(tmp_path):
    job = tmp_path / ("a" * 32)
    job.mkdir()
    results = tmp_path / "results"
    (results / "dump").mkdir(parents=True)
    (job / "result.json").write_text(json.dumps({"results_dir": str(results), "resources": {"dump": True}}))
    return job, results


def test_fetch_manifest_hash_tracks_changed_file(scene):
    job, results = scene
    path = results / 'dump' / 'a.mlir'
    path.write_text('0123456789')
    first = fetch_manifest(job, str(path))
    assert first['files'][0]['sha256'] == file_digest(path, 'text')
    path.write_text('changed')
    assert fetch_manifest(job, str(path))['files'][0]['sha256'] != first['files'][0]['sha256']


@pytest.mark.parametrize('location', ['outside', 'config', 'link', 'binary'])
def test_fetch_rejects_non_artifact(scene, location):
    job, results = scene
    if location == 'outside':
        path = job.parent / 'secret.log'; path.write_text('secret')
    elif location == 'config':
        path = results / 'sync.json'; path.write_text('secret')
    elif location == 'link':
        target = job.parent / 'secret.log'; target.write_text('secret')
        path = results / 'dump' / 'link.log'; path.symlink_to(target)
    else:
        path = results / 'dump' / 'binary.txt'; path.write_bytes(b'abc\x00')
    with pytest.raises(ValueError):
        fetch_manifest(job, str(path))


def test_list_pagination(scene):
    job, results = scene
    for i in range(140):
        (results / 'dump' / f'{i:03}.mlir').write_text('module {}')
    first = replay.collect_evidence(job, results, True)
    second = replay.collect_evidence(job, results, True, first['next_offset'])
    paths = [row['path'] for page in (first, second) for row in page['files']]
    assert len(set(paths)) == len(paths) == 140
    assert second['next_offset'] is None


def test_associations_require_exact_diagnostic_path(scene):
    job, results = scene
    path = results / 'dump' / 'kernel.mlir'; path.write_text('module {}')
    unrelated = results / 'dump' / 'other.mlir'; unrelated.write_text('module {}')
    attempts = [{'id': 'attempt-1', 'seed': 'seed1', 'backend': 'af-mlir', 'status': 'error',
        'shape_results': [{'shape_index': 2, 'correctness': 'error', 'error_stage': 'compile'}],
        'contexts': {'execution': {'diagnostics': json.dumps({'shapes': {'2': {'error': 'failed at ' + str(path)}}})}}},
        {'id': 'attempt-2', 'seed': 'seed2', 'backend': 'af-mlir', 'status': 'error',
         'contexts': {'execution': {'diagnostics': {'error': str(path) + '.other'}}}}]
    data = replay.associate_evidence(replay.collect_evidence(job, results, True), attempts)
    by_path = {row['path']: row for row in data['files']}
    assert by_path[str(path)]['associations'][0]['shape_indices'] == ['2']
    assert len(by_path[str(path)]['associations']) == 1
    assert by_path[str(unrelated)]['association_state'] == 'unassociated'
    assert data['failures'][0]['shape_indices'] == [2]


def test_remote_evidence_protocol_runs_without_installed_forge(scene, monkeypatch):
    job, results = scene
    path = results / 'dump' / 'a.mlir'; path.write_text('test ir')
    def remote(c, argv):
        return json.loads(subprocess.check_output([sys.executable, *argv[1:]], text=True, cwd='/tmp'))
    monkeypatch.setattr(jobs, 'remote', remote)
    cfg = {'remote': {'state_dir': str(job.parent)}, 'local': {'state_dir': str(job.parent / 'local')}}
    assert jobs.query_evidence(cfg, job.name, 'fetch', path=str(path))['files'][0]['sha256'] == file_digest(path, 'text')
    listing = jobs.query_evidence(cfg, job.name, 'list')
    assert listing['directories'][0]['entries'][0]['name'] == 'a.mlir'
    listing = jobs.query_evidence(cfg, job.name, 'list', full=True)
    assert listing['files'][0]['path'] == str(path)
    assert not any(key.startswith('excerpt') for row in listing['files'] for key in row)


@pytest.mark.parametrize('action', ['list', 'fetch'])
def test_cli_routes_evidence_without_platform_claim(scene, monkeypatch, capsys, action):
    job, results = scene
    args = ['afxx', 'replay', 'evidence', action, '--workflow-id', 'repair', '--run', '2']
    if action == 'fetch': args += ['--path', str(results/'dump/a.mlir')]
    monkeypatch.setattr(sys, 'argv', args)
    monkeypatch.setattr(config, 'config', lambda *args: {})
    monkeypatch.setattr(jobs, 'local_preflight', lambda command, *_: None)
    monkeypatch.setattr(replay_runs, 'evidence', lambda c, rid, run, act, **kw: dict(workflow_id=rid, run=run, action=act, **kw))
    assert cli.cli() == 0
    value = json.loads(capsys.readouterr().out)
    assert value['command'] == 'replay evidence ' + action
    if action == 'fetch':
        assert value['data']['action'] == action
    else:
        assert value['data']['offset'] == 0 and value['data']['full'] is False
    assert value['data']['workflow_id'] == 'repair' and value['data']['run'] == 2


def test_explicit_directory_reference_does_not_infer_shape(scene):
    job, results = scene
    folder = results / 'dump' / 'compilation'
    folder.mkdir()
    (folder / 'pass.mlir').write_text('module {}')
    other = results / 'dump' / 'compilation-other'
    other.mkdir()
    (other / 'pass.mlir').write_text('other')
    attempts = [{'id': 'a', 'seed': 'seed', 'backend': 'af-mlir', 'status': 'error',
                 'contexts': {'execution': {'diagnostics': {'error': f'debug trace: {folder}'}}}}]
    data = replay.associate_evidence(replay.collect_evidence(job, results, True), attempts)
    rows = {row['path']: row for row in data['files']}
    link = rows[str(folder / 'pass.mlir')]['associations'][0]
    assert link['basis'] == 'explicit_directory_in_afx_diagnostics'
    assert link['shape_indices'] == [] and link['reference_path'] == str(folder)
    assert rows[str(other / 'pass.mlir')]['association_state'] == 'unassociated'


def test_shared_dump_fetch_manifest_and_symlinks_rejected(scene):
    from afxx.afx import replay
    job, results = scene
    home = job.parent/'client'
    worker = home/'debug/autofuse_compile/worker-test'
    worker.mkdir(parents=True)
    artifact = worker/'kernel.cpp'; artifact.write_text('kernel evidence')
    record=json.loads((job/'result.json').read_text())
    record.update(client_home=str(home),dump_roots=[str(worker)])
    (job/'result.json').write_text(json.dumps(record))
    evidence=replay.collect_evidence(job,results,True)
    assert any(row['path']==str(artifact) for row in evidence['files'])
    assert fetch_manifest(job,str(artifact))['files'][0]['sha256']==file_digest(artifact, 'text')
    link=worker/'other.cpp';link.symlink_to(artifact)
    with pytest.raises(ValueError,match='symlink'):
        fetch_manifest(job,str(link))


@pytest.mark.parametrize('args', [[],['--job-id','old'],['--workflow-id','repair','--job-id','old']])
def test_evidence_cli_rejects_missing_request_or_old_job_id(monkeypatch,capsys,args):
    monkeypatch.setattr(sys,'argv',['afxx','replay','evidence','list',*args])
    assert cli.cli()==2
    assert json.loads(capsys.readouterr().out)['error']['code']=='INVALID_ARGUMENT'


def test_metadata_pages_do_not_read_file_contents(scene, monkeypatch):
    job, results = scene
    for i in range(70):
        (results/'dump'/f'{i:03}.mlir').write_text('large IR' * 1000)
    original = Path.open
    def guard(path, *args, **kwargs):
        if path.suffix == '.mlir':
            pytest.fail('listing must not read artifact contents')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', guard)
    paths, offset = [], 0
    while True:
        page = replay.collect_evidence(job, results, True, offset, excerpts=False, page_size=32)
        assert len(page['files']) <= 32
        assert all('excerpt' not in row for row in page['files'])
        paths.extend(row['path'] for row in page['files'])
        if page['next_offset'] is None:
            break
        assert page['next_offset'] > offset
        offset = page['next_offset']
    assert len(paths) == len(set(paths)) == 70


@pytest.mark.parametrize('seed_short', [None, 'E00000000000000000000000000'])
def test_manifest_links_backends_and_shared_inputs(scene, seed_short):
    job, results = scene
    home = job.parent / 'client'
    root = home / 'debug' / 'replay-20261204-153025'
    seed = '123456789'
    seed_directory = seed_short or seed
    tasks = []
    files = []
    for backend in ('cpu', 'af-mlir'):
        directory = root / seed_directory / backend / ('attempt-' + backend)
        directory.mkdir(parents=True)
        path = directory / 'graph.mlir'
        path.write_text('module {}')
        files.append(path)
        tasks.append(dict(task_id='task-' + backend, attempt_id=backend, backend=backend, directory=str(directory)))
    inputs = root / seed_directory / 'inputs' / 'case'
    inputs.mkdir(parents=True)
    shared = inputs / 'input.json'
    shared.write_text('{}')
    case = {'seed': seed, 'tasks': tasks}
    if seed_short is not None:
        case['seed_short'] = seed_short
        unrelated = root / seed / 'inputs' / 'case' / 'input.json'
        unrelated.parent.mkdir(parents=True)
        unrelated.write_text('{}')
    (root / 'manifest.json').write_text(json.dumps({'cases': {'case': case}}))
    (job / 'result.json').write_text(json.dumps(dict(results_dir=str(results), client_home=str(home), debug_directories=[str(root)])))
    data = replay.associate_evidence(replay.collect_evidence(job, results, True), [])
    rows = {row['path']:row for row in data['files']}
    for path, task in zip(files, tasks):
        row = rows[str(path)]
        assert row['association_state'] == 'referenced'
        assert [a['attempt_id'] for a in row['associations']] == [task['attempt_id']]
        assert row['associations'][0]['basis'] == 'afx_manifest'
        assert fetch_manifest(job, str(path))['files'][0]['sha256'] == file_digest(path, 'text')
    assert {a['backend'] for a in rows[str(shared)]['associations']} == {'cpu', 'af-mlir'}
    assert {a['seed'] for a in rows[str(shared)]['associations']} == {seed}
    if seed_short is not None:
        assert rows[str(unrelated)]['association_state'] == 'unassociated'


def test_manifest_rejects_outside_batch_and_symlink(scene):
    job, results = scene
    home = job.parent / 'client'
    outside = job.parent / 'private'
    outside.mkdir()
    (outside / 'secret.log').write_text('secret')
    (outside / 'manifest.json').write_text('{}')
    debug = home / 'debug'
    debug.mkdir(parents=True)
    link = debug / 'linked'
    link.symlink_to(outside, target_is_directory=True)
    (job / 'result.json').write_text(json.dumps(dict(results_dir=str(results), client_home=str(home), debug_directories=[str(outside), str(link)])))
    assert replay.diagnostic_manifests(job) == []
    with pytest.raises(ValueError):
        fetch_manifest(job, str(outside / 'secret.log'))


def test_compact_inventory_deduplicates_without_losing_provenance():
    import copy
    from afxx import query_views
    association = {'attempt_id':'a', 'task_id':'t', 'seed':'s', 'backend':'af-mlir',
                   'basis':'afx_manifest', 'reference_path':'/remote/attempt', 'shape_indices':[]}
    other = dict(association, shape_indices=[1], basis='explicit_directory_in_afx_diagnostics')
    raw = {'workflow_id':'w','run':1,'dump_enabled':True, 'truncated':True,'next_offset':32,
           'directories':{'missing':{'exists':False}}, 'manifests':['/remote/manifest.json'],
           'errors':[], 'failures':[], 'files':[
               {'path':'/remote/a.mlir','size_bytes':10,'category':'dump','association_state':'referenced',
                'associations':[association, other, association]},
               {'path':'/remote/b.npz','size_bytes':20,'category':'dump','association_state':'referenced',
                'associations':[dict(reversed(list(association.items())))]},
               {'path':'/remote/empty.mlir','size_bytes':0,'category':'dump',
                'association_state':'unassociated','associations':[]},
               {'path':'/remote/.active.lock','size_bytes':4},
               {'path':'/remote/.manifest.lock','size_bytes':0},
               {'path':'/remote/job.log','size_bytes':0},
               {'path':'/remote/output.txt','category':'replay_log','size_bytes':0},
               {'path':'/remote/not-empty.log','size_bytes':1},
               {'path':'/remote/unknown.log','size_bytes':None}]}
    before=copy.deepcopy(raw)
    view=query_views.evidence_list(raw)
    assert view['next_offset']==32 and view['truncated']
    assert view['hidden_file_counts']=={'lock_files':2,'empty_logs':1,'unsupported_files':0}
    assert view['returned_file_count']==6
    assert view['files'][0]['association_refs']==['association_1','association_2']
    assert view['files'][1]['association_refs']==['association_1']
    assert view['associations']['association_1']=={k:v for k,v in association.items() if k!='shape_indices'}
    assert view['associations']['association_2']==other
    assert view['files'][2]['path']=='/remote/empty.mlir'
    assert 'association_refs' not in view['files'][2]
    assert view['files'][2]['association_state']=='unassociated'
    assert all(k not in view for k in ('directories','manifests','errors','failures'))
    assert query_views.evidence_list(raw,full=True)['files'][3]['reason'] == 'lock_file'
    assert raw==before


def test_filtered_empty_page_keeps_cursor_and_errors():
    from afxx import query_views
    raw={'files':[{'path':'/remote/.active.lock','size_bytes':0}], 'next_offset':32,'truncated':True,
         'errors':[{'path':'/remote/missing','error':'missing'}], 'failures':[{'attempt_id':'a'}]}
    result=query_views.evidence_list(raw)
    assert result['files']==[] and result['associations']=={}
    assert result['returned_file_count']==0 and result['next_offset']==32
    assert result['errors']==raw['errors'] and result['failures']==raw['failures']
    empty=query_views.evidence_list({'files':[],'truncated':False,'next_offset':None})
    assert empty['next_offset'] is None and not empty['truncated']


@pytest.mark.parametrize('full',[False,True])
def test_cli_evidence_full(platform_cfg, monkeypatch, capsys, full):
    raw={'workflow_id':'repair','run':2,'files':[{'path':'/remote/.active.lock','size_bytes':0}],
         'directories':{},'next_offset':None,'truncated':False}
    monkeypatch.setattr(config,'config',lambda *a:platform_cfg)
    monkeypatch.setattr(jobs,'local_preflight',lambda *a:None)
    monkeypatch.setattr(replay_runs,'evidence',lambda *a,**kw:raw)
    monkeypatch.setattr(sys,'argv',['afxx','replay','evidence','list','--workflow-id','repair','--run','2']+(['--full'] if full else []))
    assert cli.cli()==0
    result=json.loads(capsys.readouterr().out)['data']
    if full:
        assert result['files'][0]['reason']=='lock_file'
        assert result['workflow_id']==raw['workflow_id']
    else:
        assert result['files']==[] and result['hidden_file_counts']['lock_files']==1
        assert result['workflow_id']=='repair' and result['run']==2


@pytest.mark.parametrize('action', ['list', 'fetch'])
def test_top_level_evidence_removed(monkeypatch, capsys, action):
    monkeypatch.setattr(sys, 'argv', ['afxx', 'evidence', action])
    monkeypatch.setattr(config, 'config', lambda *args: pytest.fail('must reject before loading config'))
    assert cli.cli() != 0
    result = json.loads(capsys.readouterr().out)
    assert result["error"]["code"] == "INVALID_ARGUMENT"


def test_old_evidence_read_command_rejected(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['afxx', 'replay', 'evidence', 'read', '--workflow-id', 'repair', '--path', '/remote/a'])
    monkeypatch.setattr(config, 'config', lambda *args: pytest.fail('must reject before loading config'))
    assert cli.cli() == 2
    assert json.loads(capsys.readouterr().out)['error']['code'] == 'INVALID_ARGUMENT'


def test_directory_browse_counts_filters_and_drills_down(scene):
    job, results = scene
    dump = results / 'dump'
    nested = dump / 'attempt' / 'kernel'
    nested.mkdir(parents=True)
    (nested / 'kernel.cpp').write_text('kernel')
    (nested / 'out.npz').write_bytes(b'tensor')
    (nested / 'object.so').write_bytes(b'unsupported')
    (nested / 'empty.log').touch()
    (nested / 'linked.cpp').symlink_to(nested / 'kernel.cpp')
    (dump / 'manifest.json').write_text('{}')
    view = replay.directory_evidence(job, results, True)
    assert view['directories'] == [dict(path=str(dump), entries=[
        dict(name='attempt', type='directory', file_count=2),
        dict(name='manifest.json', type='file', size_bytes=2)])]
    child = replay.directory_evidence(job, results, True, str(nested))
    assert [n['name'] for n in child['directories'][0]['entries']] == ['kernel.cpp', 'out.npz']
    for path in (str(dump.parent.parent), str(dump / '..'), 'relative', str(nested / 'linked.cpp')):
        with pytest.raises(ValueError):
            replay.directory_evidence(job, results, True, path)


def test_directory_browse_returns_all_entries_with_children_collapsed(scene):
    job, results = scene
    dump = results / 'dump'
    for index in range(70):
        folder = dump / f'case-{index:02}'
        folder.mkdir()
        for name in ('a.mlir', 'b.mlir'):
            (folder / name).write_text('IR')
    view = replay.directory_evidence(job, results, True, str(dump))
    nodes = view['directories'][0]['entries']
    assert [n['name'] for n in nodes] == [f'case-{i:02}' for i in range(70)]
    assert all(n == dict(name=f'case-{i:02}', type='directory', file_count=2)
               for i, n in enumerate(nodes))
    assert 'next_offset' not in view


def test_directory_offset_rejected_before_remote_query(scene, monkeypatch):
    from afxx.common import WorkflowError
    job, results = scene
    cfg = {'remote': {'state_dir': str(job.parent)}, 'local': {'state_dir': str(job.parent / 'local')}}
    monkeypatch.setattr(jobs, 'remote', lambda *args: pytest.fail('must reject before remote call'))
    with pytest.raises(WorkflowError, match='offset requires --full'):
        jobs.query_evidence(cfg, job.name, 'list', offset=32)


def test_full_inventory_removes_redundancy_preserves_evidence():
    from afxx import query_views
    association = dict(attempt_id='a', task_id='t', seed='s', backend='af-mlir',
                       shape_indices=[], basis='afx_manifest', reference_path='/dump')
    raw = dict(workflow_id='w', run=1, dump_enabled=True, next_offset=32, truncated=True,
               manifests=['/dump/manifest.json'], failures=[dict(attempt_id='a', shape_indices=[2])],
               errors=[dict(path='/missing', error='unavailable')], directories={'dump':{}},
               files=[dict(path='/dump/a.mlir', size_bytes=3, category='af_dump',
                           association_state='referenced', associations=[association, association]),
                      dict(path='/dump/b.mlir', size_bytes=4, associations=[association]),
                      dict(path='/dump/b.so', size_bytes=5, associations=[])])
    view = query_views.evidence_list(raw, full=True)
    assert view['files'][0] == dict(path='/dump/a.mlir', size_bytes=3, kind='text', association_refs=['association_1'])
    assert view['files'][1]['association_refs'] == ['association_1']
    assert len(view['associations']) == 1
    assert 'shape_indices' not in view['associations']['association_1']
    assert view['files'][2]['reason'] == 'unsupported_type'
    assert view['errors'] == raw['errors'] and view['failures'] == raw['failures']
    assert view['manifests'] == raw['manifests'] and view['next_offset'] == 32
    assert not {'directories','truncated','returned_file_count','full_available'} & view.keys()
    empty = query_views.evidence_list(dict(files=[], next_offset=None), full=True)
    assert empty == {'files': []}
