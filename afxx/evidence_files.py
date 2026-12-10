"""Shared evidence classification and bounded remote fetch inventories."""
import codecs
import hashlib
from pathlib import Path


def evidence_type(path, size=None):
    path = Path(path)
    if path.suffix.lower() == '.pbtxt':
        return {'kind': 'excluded', 'fetchable': False, 'reason': 'redundant_pbtxt'}
    if path.name == 'sync.json':
        return {'kind': 'excluded', 'fetchable': False, 'reason': 'credentials'}
    if path.suffix == '.lock':
        return {'kind': 'excluded', 'fetchable': False, 'reason': 'lock_file'}
    if path.suffix == '.log' and size == 0:
        return {'kind': 'excluded', 'fetchable': False, 'reason': 'empty_log'}
    if path.suffix.lower() in {'.npz', '.npy', '.pt', '.pth'}:
        return {'kind': 'tensor', 'fetchable': True, 'reader': 'numpy' if path.suffix.lower() in {'.npz', '.npy'} else 'torch_weights_only'}
    if path.suffix.lower() in {'.log', '.txt', '.mlir', '.py', '.cpp', '.cc', '.c', '.h', '.hpp',
                                '.json', '.jsonl', '.csv', '.yaml', '.yml'}:
        return {'kind': 'text', 'fetchable': True, 'reader': 'text'}
    return {'kind': 'excluded', 'fetchable': False, 'reason': 'unsupported_type'}


def file_digest(path, kind):
    """Hash the original bytes and reject mislabeled binary text."""
    digest = hashlib.sha256()
    decoder = codecs.getincrementaldecoder('utf-8')('strict') if kind == 'text' else None
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1048576), b''):
            if decoder is not None:
                if b'\0' in block:
                    raise ValueError('binary content in text artifact: ' + str(path))
                decoder.decode(block)
            digest.update(block)
        if decoder is not None:
            decoder.decode(b'', final=True)
    return digest.hexdigest()
