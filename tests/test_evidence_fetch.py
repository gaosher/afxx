"""Selective evidence download: scope, limits, integrity and temporary cache reuse."""
import json
from pathlib import Path
import shutil
import pytest
from afxx import common, evidence_fetch, jobs, query_views
from afxx.afx.replay import fetch_manifest
from afxx.evidence_files import file_digest


@pytest.fixture
def selection(tmp_path, monkeypatch):
    job = tmp_path / 'remote/job'
    dump = job / 'dump'
    dump.mkdir(parents=True)
    common.write(job / 'result.json', {'results_dir': str(job)})
    (dump / 'nested').mkdir()
    (dump / 'nested/graph.txt').write_text('node {}')
    (dump / 'nested/graph.pbtxt').write_text('node {}')
    (dump / 'outputs.npz').write_bytes(b'PK\x03\x04\0data')
    (dump / 'kernel.so').write_bytes(b'ELF')
    (dump / 'sync.json').write_text('secret')
    (dump / 'empty.log').write_text('')
    cfg = {'connection': {'environment': 'test'}, 'remote': {'state_dir': str(job.parent)},
           'local': {'state_dir': str(tmp_path / 'state')}}
    monkeypatch.setattr(evidence_fetch, 'cache_root', lambda: tmp_path / 'cache')
    monkeypatch.setattr(jobs, 'query_evidence', lambda c, job_id, action, **kw: fetch_manifest(job, **kw))
    monkeypatch.setattr(shutil, 'which', lambda name: '/bin/npursync')
    calls = []
    def transfer(argv, **kw):
        calls.append(argv)
        listing = Path(next(a.split('=', 1)[1] for a in argv if a.startswith('--files-from=')))
        source = Path(argv[-2].split(':', 1)[1])
        target = Path(argv[-1])
        for name in listing.read_bytes().split(b'\0'):
            if name:
                relative = name.decode()
                dest = target / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / relative, dest)
    monkeypatch.setattr(common, 'run', transfer)
    return cfg, job, dump, calls


def test_directory_fetch_filters_and_preserves_structure(selection):
    cfg, job, dump, calls = selection
    result = evidence_fetch.fetch(cfg, job.name, 'repair', 1, str(dump))
    local = Path(result['local_path'])
    assert result['file_count'] == 2 and result['skipped_count'] == 4
    assert (local / 'nested/graph.txt').read_text() == 'node {}'
    assert (local / 'outputs.npz').read_bytes() == (dump / 'outputs.npz').read_bytes()
    manifest = common.read(result['manifest_path'])
    assert all(Path(row['local_path']).is_file() for row in manifest['files'])
    assert {row['kind'] for row in manifest['files']} == {'text', 'tensor'}
    assert not (local / 'nested/graph.pbtxt').exists()
    assert next(r for r in manifest['skipped'] if r['path'].endswith('.pbtxt'))['reason'] == 'redundant_pbtxt'
    assert not (local / 'sync.json').exists()
    assert not (local / 'kernel.so').exists()


def test_cache_reuses_and_refreshes_changed_remote_or_corrupt_local(selection):
    cfg, job, dump, calls = selection
    path = dump / 'nested/graph.txt'
    fetch = lambda: evidence_fetch.fetch(cfg, job.name, 'repair', 1, str(path))
    first = fetch()
    assert fetch()['reused'] and len(calls) == 1
    Path(first['local_path']).write_text('corrupted')
    assert not fetch()['reused'] and len(calls) == 2
    path.write_text('updated')
    assert not fetch()['reused'] and len(calls) == 3
    assert Path(first['local_path']).read_text() == 'updated'


@pytest.mark.parametrize('limits', [{'max_bytes': 1}, {'max_files': 1}])
def test_limit_preflight_never_transfers(selection, limits):
    cfg, job, dump, calls = selection
    with pytest.raises(common.WorkflowError) as error:
        evidence_fetch.fetch(cfg, job.name, 'repair', 1, str(dump), **limits)
    assert error.value.code == 'EVIDENCE_LIMIT_EXCEEDED'
    assert error.value.data['file_count'] == 2
    assert not calls


def test_changed_transfer_is_not_published(selection, monkeypatch):
    cfg, job, dump, calls = selection
    transfer = common.run
    def corrupted(argv, **kw):
        transfer(argv, **kw)
        (Path(argv[-1]) / 'outputs.npz').write_bytes(b'changed')
    monkeypatch.setattr(common, 'run', corrupted)
    with pytest.raises(ValueError, match='changed or incomplete'):
        evidence_fetch.fetch(cfg, job.name, 'repair', 1, str(dump))
    assert not list(evidence_fetch.cache_root().rglob('evidence.json'))
    assert not list(evidence_fetch.cache_root().rglob('*.partial-*'))


def test_symlink_entries_skipped_and_selected_symlink_rejected(selection):
    cfg, job, dump, calls = selection
    (dump / 'link.txt').symlink_to(job / 'result.json')
    (dump / 'linked-dir').symlink_to(job, target_is_directory=True)
    manifest = fetch_manifest(job, str(dump))
    assert any(row['path'].endswith('link.txt') for row in manifest['skipped'])
    with pytest.raises(ValueError, match='symlink'):
        fetch_manifest(job, str(dump / 'linked-dir'))


def test_job_directory_and_parent_traversal_rejected(selection):
    cfg, job, dump, calls = selection
    for path in (str(job), str(dump / '..' / 'result.json')):
        with pytest.raises(ValueError):
            fetch_manifest(job, path)


def test_default_and_full_list_classify_same_as_fetch(selection):
    cfg, job, dump, calls = selection
    raw = {'files': [{'path': str(p), 'size_bytes': p.stat().st_size} for p in dump.rglob('*') if p.is_file()]}
    compact = query_views.evidence_list(raw)
    assert {r['kind'] for r in compact['files']} == {'text', 'tensor'}
    assert len(compact['files']) == 2
    full = query_views.evidence_list(raw, full=True)
    assert len(full['files']) == 6
    assert next(r for r in full['files'] if r['path'].endswith('.so'))['reason'] == 'unsupported_type'


def test_binary_disguised_as_text_rejected(selection):
    cfg, job, dump, calls = selection
    path = dump / 'binary.txt'
    path.write_bytes(b'bad\x00text')
    with pytest.raises(ValueError, match='binary'):
        fetch_manifest(job, str(path))


def test_cache_symlink_is_not_followed(selection):
    cfg, job, dump, calls = selection
    evidence_fetch.cache_root().symlink_to(dump, target_is_directory=True)
    with pytest.raises(ValueError, match='unsafe'):
        evidence_fetch.fetch(cfg, job.name, 'repair', 1, str(dump))
    assert not calls


def test_pbtxt_excluded_from_directory_counts_even_without_txt(selection):
    from afxx.afx.replay import directory_evidence
    from afxx.evidence_files import evidence_type
    cfg, job, dump, calls = selection
    (dump / 'only.pbtxt').write_text('node {}')
    view = directory_evidence(job, job, True, str(dump))
    entries = view['directories'][0]['entries']
    assert [n['name'] for n in entries] == ['nested', 'outputs.npz']
    assert entries[0]['file_count'] == 1
    assert evidence_type('GRAPH.PBTXT')['reason'] == 'redundant_pbtxt'
    manifest = fetch_manifest(job, str(dump / 'only.pbtxt'))
    assert manifest['files'] == []
    assert manifest['skipped'][0]['reason'] == 'redundant_pbtxt'
