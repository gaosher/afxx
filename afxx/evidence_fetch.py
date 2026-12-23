"""Fetch selected replay artifacts to an integrity-checked temporary cache."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from afxx import common, evidence_bundle
from afxx.evidence_files import file_digest


def cache_root():
    return Path('/tmp/afxx-evidence')


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    common.require(not path.is_symlink() and path.stat().st_uid == os.getuid()
                   and path.stat().st_mode & 0o077 == 0, 'unsafe evidence cache directory')


def fetch(c, job_id, workflow_id, run, path, *, max_bytes=536870912, max_files=10000):
    from afxx import jobs, config
    common.require_code(type(max_bytes) is int and max_bytes > 0 and type(max_files) is int and max_files > 0,
                        'INVALID_ARGUMENT', 'max_bytes and max_files must be positive integers')
    if (common.local_job(c, job_id) / 'config.yaml').exists():
        c = config.frozen_config(c, job_id)
    value = jobs.query_evidence(c, job_id, 'fetch', path=path, max_bytes=max_bytes, max_files=max_files)
    if value['state'] == 'limit_exceeded':
        raise common.WorkflowError('EVIDENCE_LIMIT_EXCEEDED',
                                   'Selection exceeds limits; narrow --path or explicitly increase --max-bytes/--max-files', value)
    if not value['files']:
        raise common.WorkflowError('EVIDENCE_UNAVAILABLE', 'No supported artifacts in selection', value)
    root = cache_root()
    private_directory(root)
    for part in (workflow_id, 'run-' + str(run)):
        common.require('/' not in part and part not in ('.', '..'), 'invalid cache identity')
        root = root / part
        private_directory(root)
    identity = common.digest([c['connection']['environment'], str(common.remote_job(c, job_id)), path])[:24]
    destination = root / identity
    lock = root / (identity + '.lock')
    common.require(not lock.is_symlink(), 'unsafe evidence lock')
    with common.lock(lock):
        common.require(not destination.is_symlink(), 'unsafe evidence destination')
        if evidence_bundle.valid_cache(destination):
            previous = common.read(destination / 'evidence.json')
            signature = lambda record: [(r['relative_path'], r['size_bytes'], r['sha256'], r.get('associations')) for r in record['files']]
            if signature(previous) == signature(value) and previous.get('skipped') == value['skipped']:
                return result(destination, previous, True)
        common.require_code(shutil.which('npursync'), 'DEPENDENCY_MISSING', 'Fetching evidence requires npursync')
        staging = Path(tempfile.mkdtemp(prefix=identity + '.partial-', dir=root))
        try:
            target = staging / 'files'
            target.mkdir(mode=0o700)
            for row in value['files']:
                relative = Path(row['relative_path'])
                common.require(not relative.is_absolute() and '..' not in relative.parts and '\0' not in str(relative),
                               'unsafe evidence path')
            listing = staging / 'selection.files'
            listing.write_bytes(b''.join(row['relative_path'].encode() + b'\0' for row in value['files']))
            common.run(['npursync', '-rt', '--no-links', '--from0', '--files-from=' + str(listing),
                        '--chmod=Du=rwx,Dgo=,Fu=rw,Fgo=',
                        c['connection']['environment'] + ':' + value['remote_root'].rstrip('/') + '/', str(target) + '/'],
                       stdout=subprocess.DEVNULL, stderr=sys.stderr)
            listing.unlink()
            for row in value['files']:
                local = target / row['relative_path']
                common.require(local.is_file() and not any(p.is_symlink() for p in (local, *local.parents) if p != Path('/tmp'))
                               and local.stat().st_size == row['size_bytes']
                               and file_digest(local, row['kind']) == row['sha256'],
                               'artifact changed or incomplete: ' + row['remote_path'])
                row['local_path'] = str(destination / 'files' / row['relative_path'])
            value.update(workflow_id=workflow_id, run=run)
            common.write(staging / 'evidence.json', value)
            if destination.exists():
                shutil.rmtree(destination)
            staging.rename(destination)
        except (OSError, ValueError) as error:
            raise common.WorkflowError('EVIDENCE_FETCH_FAILED', str(error), {'remote_path': path}) from error
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        return result(destination, value, False)


def result(directory, value, reused):
    local = directory / 'files'
    if not value['is_directory']:
        local /= value['files'][0]['relative_path']
    return {'local_path': str(local), 'manifest_path': str(directory / 'evidence.json'),
            'remote_path': value['remote_path'], 'file_count': value['file_count'], 'total_bytes': value['total_bytes'],
            'skipped_count': len(value['skipped']), 'reused': reused}
