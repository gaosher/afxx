"""Exercise the real rsync receiver protocol locally, without npussh or an NPU."""
from pathlib import Path
import re
import shlex
import subprocess
import sys

import pytest
from afxx import common, source


@pytest.mark.parametrize('force', [False, True])
def test_rsync_receiver_reuses_basis_without_modifying_it(cfg, tmp_path, force):
    basis = Path(cfg['remote']['source_dir'])
    basis.mkdir(parents=True)
    (basis/'.af-workflow').write_text('{}')
    (basis/'unchanged').write_bytes(b'x' * 1024 * 1024)
    (basis/'changed').write_text('old')
    (basis/'removed').write_text('old')
    incoming = tmp_path/'incoming source'
    incoming.mkdir()
    (incoming/'unchanged').write_bytes((basis/'unchanged').read_bytes())
    (incoming/'changed').write_text('new')
    (incoming/'added').write_text('added')
    (incoming/'link').symlink_to('added')
    job = tmp_path/'remote-job'
    common.write(job/'config.yaml', cfg)
    common.write(job/'request.json', {'force': force})
    (job/'snapshot').mkdir()
    (job/'snapshot'/'stale').write_text('interrupted upload')
    transport = tmp_path/'local-transport'
    transport.write_text('#!/bin/sh\nshift\nexec /bin/sh -c "$*"\n')
    transport.chmod(0o755)
    receiver = shlex.join([sys.executable, str(Path(source.__file__)), str(job)])
    result = subprocess.run([
        'rsync', '-a', '--checksum', '--delete', '--stats', '-e', str(transport),
        '--rsync-path=' + receiver, str(incoming)+'/',
        'local:' + shlex.quote(str(job/'snapshot')+'/'),
    ], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    target = job/'snapshot'
    assert source.inventory(target) == source.inventory(incoming)
    for name in source.inventory(incoming):
        assert source.entry(target/name) == source.entry(incoming/name)
    assert (basis/'changed').read_text() == 'old'
    assert (basis/'removed').exists()
    assert (target/'unchanged').stat().st_ino != (basis/'unchanged').stat().st_ino
    count = re.search(r'Total transferred file size: ([\d,]+)', result.stdout)
    assert count, result.stdout
    transferred = int(count[1].replace(',', ''))
    assert (transferred > 1024 * 1024) == force
    (basis/'unchanged').write_text('later deployment')
    assert (target/'unchanged').read_bytes() == b'x' * 1024 * 1024


def test_receiver_holds_source_lock_and_first_upload_has_no_basis(cfg, tmp_path, monkeypatch):
    from contextlib import contextmanager
    job = tmp_path/'job'
    common.write(job/'config.yaml', cfg)
    common.write(job/'request.json', {})
    active = []
    @contextmanager
    def lock(path):
        assert Path(path).name.startswith('source-')
        active.append(path)
        try:
            yield
        finally:
            active.pop()
    def run(argv):
        assert active
        assert argv == ['rsync', '--server', 'args']
        return subprocess.CompletedProcess(argv, 23)
    monkeypatch.setattr(common, 'lock', lock)
    monkeypatch.setattr(source.subprocess, 'run', run)
    assert source.receive_snapshot(job, ['--server', 'args']) == 23
    assert not active


def test_snapshot_transfer_failure_never_launches_and_keeps_local_input(cfg, monkeypatch):
    from afxx import jobs
    monkeypatch.setattr(jobs, "ensure_runtime", lambda *a: None)
    from test_agent_interface import request
    def query(c, job, action):
        assert action == 'prepare', 'must not launch an incomplete snapshot'
        return {'state': 'not_found'}
    monkeypatch.setattr(jobs, 'query_job', query)
    monkeypatch.setattr(jobs, 'prepare_source_reuse', lambda *a: False)
    original = common.run
    uploads = []
    def run(argv, **kwargs):
        if argv[0] != 'npursync':
            return original(argv, **kwargs)
        uploads.append(argv)
        if len(uploads) == 2:
            raise subprocess.CalledProcessError(23, argv)
    monkeypatch.setattr(common, 'run', run)
    with pytest.raises(common.WorkflowError) as error:
        jobs.submit(cfg, request('deploy'), 'interrupted-delta', False)
    assert error.value.code == 'TRANSFER_FAILED'
    assert len(uploads) == 2
    assert (Path(error.value.data['local'])/'snapshot'/'build.sh').is_file()
