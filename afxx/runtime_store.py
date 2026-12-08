"""Standard-library-only verification and atomic publication of immutable runtimes."""
import fcntl
import hashlib
import json
from pathlib import Path
import re
import shutil


def sha(data):
    return hashlib.sha256(data).hexdigest()


def identity(files):
    return sha(json.dumps(files, sort_keys=True, separators=(',', ':')).encode())


def verify(directory, expected):
    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError('runtime directory missing or unsafe')
    manifest = directory / 'runtime.json'
    if manifest.is_symlink():
        raise ValueError('unsafe runtime manifest')
    record = json.loads(manifest.read_text())
    files = record['files']
    if not files or record['sha256'] != expected or identity(files) != expected:
        raise ValueError('runtime identity mismatch')
    for name, checksum in files.items():
        relative = Path(name)
        if relative.is_absolute() or '..' in relative.parts or not relative.parts or relative.parts[0] != 'afxx':
            raise ValueError('unsafe runtime file path')
        path = directory / relative
        if any(p.is_symlink() for p in (path, *path.parents) if p != directory and directory in p.parents):
            raise ValueError('runtime contains symlink')
        if sha(path.read_bytes()) != checksum:
            raise ValueError('runtime file checksum mismatch: ' + name)
    if any(p.is_symlink() for p in directory.rglob('*')):
        raise ValueError('runtime contains symlink')
    actual = {str(p.relative_to(directory)) for p in directory.rglob('*')
              if p.is_file() and '__pycache__' not in p.parts and p.name != 'runtime.json'}
    if actual != set(files):
        raise ValueError('runtime file set mismatch')
    return record


def publish(root, expected, staged):
    root, staged = Path(root), Path(staged)
    if not re.fullmatch('[0-9a-f]{64}', expected):
        raise ValueError('invalid runtime identity')
    if not staged.is_relative_to(root) or staged == root / expected:
        raise ValueError('invalid runtime staging directory')
    root.mkdir(parents=True, exist_ok=True)
    with (root / '.publish.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        verify(staged, expected)
        target = root / expected
        if target.exists() or target.is_symlink():
            verify(target, expected)
            shutil.rmtree(staged)
        else:
            staged.rename(target)
    return target


def control(root, action, expected, stage=None):
    root = Path(root)
    if not re.fullmatch('[0-9a-f]{64}', expected):
        raise ValueError('invalid runtime identity')
    target = root / expected
    if action == 'check':
        if not target.exists() and not target.is_symlink():
            return {'state': 'not_found'}
        verify(target, expected)
    elif action == 'prepare':
        if not re.fullmatch(r'\.upload-[0-9a-f]{32}', stage or ''):
            raise ValueError('invalid runtime stage')
        (root / stage).mkdir(parents=True, mode=0o700)
    elif action == 'publish':
        if not re.fullmatch(r'\.upload-[0-9a-f]{32}', stage or ''):
            raise ValueError('invalid runtime stage')
        publish(root, expected, root / stage)
    else:
        raise ValueError('unknown runtime action')
    return {'state': 'success', 'sha256': expected}
