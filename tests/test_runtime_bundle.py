"""Shared runtimes are immutable, independently executable, and uploaded once."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from afxx import bundle, common, jobs, runtime_store


def local_runtime(cfg, receipt):
    return Path(cfg['local']['state_dir']) / 'runtimes' / receipt['sha256']


def test_runtime_identity_tracks_code_not_task_config(cfg, monkeypatch):
    first = bundle.prepare(cfg)
    cfg['build']['enable_mlir'] = False
    assert bundle.prepare(cfg) == first
    original = Path.read_bytes
    def changed(path):
        value = original(path)
        if path == Path(bundle.__file__).parent / 'worker.py':
            return value + b'\n# changed editable runtime\n'
        return value
    monkeypatch.setattr(Path, 'read_bytes', changed)
    second = bundle.prepare(cfg)
    assert second['sha256'] != first['sha256']
    assert runtime_store.verify(local_runtime(cfg, first), first['sha256'])
    assert runtime_store.verify(local_runtime(cfg, second), second['sha256'])


def test_commands_share_one_upload_and_retry_keeps_pinned_runtime(cfg, tmp_path, monkeypatch):
    uploads = []
    def remote(c, argv):
        completed = subprocess.run([sys.executable, *argv[1:]], capture_output=True, text=True, check=True)
        return json.loads(completed.stdout)
    def transfer(argv, **kwargs):
        assert argv[:3] == ['npursync', '-a', '--checksum']
        uploads.append(argv)
        shutil.copytree(argv[-2], argv[-1].split(':', 1)[1], dirs_exist_ok=True)
    monkeypatch.setattr(jobs, 'remote', remote)
    monkeypatch.setattr(common, 'run', transfer)
    receipt = bundle.prepare(cfg)
    for command in ('deploy', 'test', 'replay', 'init', 'update', 'check'):
        job = tmp_path / command
        common.write(job / 'request.json', {'command': command, 'runtime': receipt})
        jobs.ensure_runtime(cfg, job)
        assert not (job / 'afxx').exists()
    assert len(uploads) == 1
    assert runtime_store.verify(receipt['path'], receipt['sha256'])
    # Retry reads the frozen receipt; it must not regenerate code from the installed package.
    monkeypatch.setattr(bundle, 'prepare', lambda *a: pytest.fail('must use pinned runtime'))
    jobs.ensure_runtime(cfg, tmp_path / 'deploy')
    assert len(uploads) == 1


def test_publish_concurrent_and_corrupt_upload_never_visible(cfg, tmp_path):
    receipt = bundle.prepare(cfg)
    root = tmp_path / 'remote-runtimes'
    staged = [root / ('.upload-' + str(i) * 32) for i in range(2)]
    for directory in staged:
        shutil.copytree(local_runtime(cfg, receipt), directory)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda p: runtime_store.publish(root, receipt['sha256'], p), staged))
    assert results[0] == results[1] == root / receipt['sha256']
    assert all(not p.exists() for p in staged)
    assert runtime_store.verify(results[0], receipt['sha256'])
    other = tmp_path / 'incomplete'
    shutil.copytree(local_runtime(cfg, receipt), other / 'stage')
    (other / 'stage/afxx/worker.py').write_text('truncated')
    with pytest.raises(ValueError, match='checksum'):
        runtime_store.publish(other, receipt['sha256'], other / 'stage')
    assert not (other / receipt['sha256']).exists()


def test_child_process_uses_frozen_runtime_outside_job_directory(cfg, tmp_path):
    receipt = bundle.prepare(cfg)
    directory = local_runtime(cfg, receipt)
    # The child keeps execution environment variables while explicitly selecting code.
    script = """import os,sys,subprocess
sys.path.insert(0,sys.argv[1])
from afxx.common import runtime_command
command=runtime_command(sys.executable,'afxx.runtime_store')
command[1:1]=['-S']
result=subprocess.run(command,cwd=sys.argv[2],env=dict(os.environ,PYTHONPATH=sys.argv[2]))
raise SystemExit(result.returncode)
"""
    shadow = tmp_path / 'shadow'
    (shadow / 'afxx').mkdir(parents=True)
    (shadow / 'afxx/__init__.py').write_text("raise RuntimeError('wrong runtime')")
    completed = subprocess.run([sys.executable, '-I', '-S', '-c', script, str(directory), str(shadow)],
                               capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr


def test_runtime_namespace_reserved():
    with pytest.raises(common.WorkflowError):
        common.validate_job_id('runtimes')


def test_standalone_worker_records_failure_without_cli_or_site_packages(cfg, tmp_path):
    receipt = bundle.prepare(cfg)
    directory = local_runtime(cfg, receipt)
    job = tmp_path / 'independent-job'
    common.write(job / 'config.yaml', cfg)
    common.write(job / 'request.json', {'command': 'unsupported', 'runtime': receipt})
    completed = subprocess.run([sys.executable, '-I', '-S', str(directory / 'afxx/worker.py'), str(job)],
                               cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert completed.returncode == 1, completed.stderr
    assert common.read(job / 'status.json')['error_code'] == 'INVALID_ARGUMENT'
    assert 'unsupported worker command' in completed.stderr
    assert not (job / 'afxx').exists()


def test_runtime_corruption_blocks_reuse(cfg, tmp_path, monkeypatch):
    receipt = bundle.prepare(cfg)
    shutil.copytree(local_runtime(cfg, receipt), receipt['path'])
    (Path(receipt['path']) / 'afxx/worker.py').write_text('broken')
    job = tmp_path / 'job'
    common.write(job / 'request.json', {'runtime': receipt})
    def remote(c, argv):
        return runtime_store.control(*argv[3:])
    monkeypatch.setattr(jobs, 'remote', remote)
    monkeypatch.setattr(common, 'run', lambda *a, **k: pytest.fail('must not overwrite damaged runtime'))
    with pytest.raises(ValueError, match='checksum'):
        jobs.ensure_runtime(cfg, job)
