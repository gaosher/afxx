import contextlib
import json
import shlex
import subprocess
import sys

import pytest
from afxx import common, jobs, verify_transport
from afxx.afx import platform
from afxx.environment import runtime


def test_local_submit_reuses_key_and_uses_local_token_path(tmp_path, monkeypatch):
    c = {'local': {'state_dir': str(tmp_path)}}
    package = {'version': '9.3', 'sha256': 'a' * 64}
    lease = {'id': 'F2808', 'lease_id': 'lease'}
    held = []
    versions = iter([{'af-legacy': package}, {'af-mlir': package}, {'af-legacy': package, 'af-mlir': package}])
    @contextlib.contextmanager
    def probe(c):
        held.append(True)
        try:
            yield runtime.af_identity(next(versions))
        finally:
            held.pop()
    monkeypatch.setattr(verify_transport, 'installed_package', probe)
    monkeypatch.setattr(jobs, 'client_control', lambda *a: None)
    calls = []
    def post(c, method, path, body, **kw):
        assert held and kw == {'remote': False}
        calls.append(dict(body))
        if len(calls) == 1:
            raise common.WorkflowError('PLATFORM_UNAVAILABLE', 'lost response')
        return {'issue_id': 'F2808', 'round_no': 2}
    monkeypatch.setattr(platform, 'call', post)
    with pytest.raises(common.WorkflowError):
        jobs.verify_current(c, lease)
    first = jobs.verify_current(c, lease)
    assert jobs.verify_current(c, lease) == first
    assert calls[0] == calls[1] and len(calls) == 2
    assert not held


@pytest.mark.parametrize('fail', [False, True])
@pytest.mark.parametrize('backends', [('af-legacy',), ('af-mlir',), ('af-legacy', 'af-mlir')])
def test_remote_probe_holds_locks_until_caller_finishes(tmp_path, monkeypatch, fail, backends):
    import fcntl
    venv = tmp_path / 'venv'
    (venv / 'bin').mkdir(parents=True)
    (venv / 'bin/python').symlink_to(sys.executable)
    (venv / 'bin/activate').write_text(':\n')
    cann = tmp_path / 'Ascend/cann'
    cann.mkdir(parents=True)
    fake = tmp_path / 'fake'
    (fake / 'afx').mkdir(parents=True)
    (fake / 'afx/__init__.py').write_text('')
    package = {'version': '9.3', 'sha256': 'a' * 64}
    response = {'schema_version': 1, 'ok': True, 'data': dict.fromkeys(backends, package)}
    (fake / 'afx/__main__.py').write_text(
        "import sys\nassert sys.argv[1:] == ['env', 'versions']\n"
        f"print({json.dumps(response)!r})\n"
    )
    (cann / 'set_env.sh').write_text('export PYTHONPATH=' + shlex.quote(str(fake)) + '\n')
    c = {'connection': {'environment': 'test'}, 'runtime': {'venv_dir': str(venv), 'install_root': str(cann.parent)},
         'build': {'jobs': None, 'enable_mlir': False, 'llvm_build_dir': None, 'lld_bin': None}}
    popen = subprocess.Popen
    def local(argv, **kw):
        assert argv[0] == 'npussh' and len(argv[2]) < 8192
        return popen(shlex.split(argv[2]), **kw)
    monkeypatch.setattr(verify_transport.subprocess, 'Popen', local)
    lock = runtime.registry(c).with_suffix('.lock')
    def operation():
        with verify_transport.installed_package(c) as identity:
            assert identity == package
            with lock.open('a') as stream:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if fail:
                raise RuntimeError('post failed')
    if fail:
        with pytest.raises(RuntimeError):
            operation()
    else:
        operation()
    with lock.open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


@pytest.mark.parametrize("change", ["issue", "lease", "package"])
def test_local_verify_receipt_identity(tmp_path, monkeypatch, change):
    c = {"local": {"state_dir": str(tmp_path)}}
    lease = {"id": "F001", "lease_id": "lease-a"}
    package = {"version": "9.3", "sha256": "a" * 64}
    calls = []
    def post(c, method, path, body, **kw):
        calls.append((path, dict(body)))
        return {"issue_id": path.split("/")[-2], "round_no": len(calls)}
    monkeypatch.setattr(platform, "call", post)
    first = platform.submit_current_local(c, lease, package)
    assert platform.submit_current_local(c, dict(lease), dict(package)) == first
    assert len(calls) == 1 and "workflow_id" not in first
    assert list((tmp_path / "verification" / "F001").glob("*.json"))
    if change == "issue":
        lease = dict(lease, id="F002")
    elif change == "lease":
        lease = dict(lease, lease_id="lease-b")
    else:
        package = dict(package, sha256="b" * 64)
    second = platform.submit_current_local(c, lease, package)
    assert second["round_no"] == 2
    assert calls[0][1]["request_key"] != calls[1][1]["request_key"]


@pytest.mark.parametrize("submitted", [False, True])
def test_verify_reuses_legacy_workflow_receipt(tmp_path, monkeypatch, submitted):
    c = {"local": {"state_dir": str(tmp_path)}}
    lease = {"id": "F001", "lease_id": "lease"}
    package = {"version": "9.3", "sha256": "a" * 64}
    key = common.digest({"lease": lease, "package": package})
    old = tmp_path / "verification" / "old-workflow" / (key + ".json")
    state = {"state": "submitted" if submitted else "prepared", "issue_id": "F001",
             "body": {"lease_id": "lease", "fix_version": "9.3", "fix_sha256": "a" * 64,
                      "request_key": "existing-key"}}
    if submitted:
        state.update(round_no=4, response={"issue_id": "F001", "round_no": 4})
    common.write(old, state)
    calls = []
    def post(c, method, path, body, **kw):
        calls.append(body)
        assert body["request_key"] == "existing-key"
        return {"issue_id": "F001", "round_no": 4}
    monkeypatch.setattr(platform, "call", post)
    result = platform.submit_current_local(c, lease, package)
    assert result["round_no"] == 4 and len(calls) == (0 if submitted else 1)
    assert common.read(old) == state
    assert common.read(tmp_path / "verification" / "F001" / (key + ".json"))["state"] == "submitted"


def test_verify_ambiguous_legacy_receipts_do_not_post(tmp_path, monkeypatch):
    c = {"local": {"state_dir": str(tmp_path)}}
    lease = {"id": "F001", "lease_id": "lease"}
    package = {"version": "9.3", "sha256": "a" * 64}
    key = common.digest({"lease": lease, "package": package})
    for group in ("one", "two"):
        common.write(tmp_path / "verification" / group / (key + ".json"),
                     {"state": "prepared", "issue_id": "F001",
                      "body": {"lease_id": "lease", "request_key": group}})
    monkeypatch.setattr(platform, "call", lambda *a, **kw: pytest.fail("must not POST"))
    with pytest.raises(common.WorkflowError) as exc:
        platform.submit_current_local(c, lease, package)
    assert exc.value.code == "VERIFY_RECEIPT_CONFLICT"
