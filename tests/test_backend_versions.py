"""Use AFX's platform identity unchanged; never derive it from one AF library."""
import json
import subprocess

import pytest

from afxx import common, query_views
from afxx.environment import runtime, snapshot


@pytest.mark.parametrize('data', [{}, {
    'af-legacy': {'version': '9.2', 'sha256': 'a' * 64},
    'af-mlir': {'version': '9.2', 'sha256': 'a' * 64},
    'eager-npu': {'version': '2.10', 'sha256': 'b' * 64},
    'triton-npu': {'version': '3.6', 'sha256': 'c' * 64},
}])
def test_versions_uses_selected_runtime_and_preserves_identities(cfg, monkeypatch, data):
    env = {'MARKER': 'selected environment'}
    monkeypatch.setattr(runtime, 'environment', lambda c: env)
    def run(argv, **kwargs):
        assert argv == [runtime.python(cfg), '-m', 'afx', 'env', 'versions']
        assert kwargs['env'] is env and kwargs['check'] is False
        return subprocess.CompletedProcess(argv, 0, json.dumps({'schema_version': 1, 'ok': True, 'data': data}), '')
    monkeypatch.setattr(common, 'run', run)
    assert runtime.backend_versions(cfg) == data


@pytest.mark.parametrize('code,payload', [
    (2, {'schema_version': 1, 'ok': False, 'error': {'message': 'probe failed'}}),
    (2, {'schema_version': 1, 'ok': True, 'data': {}}),
    (0, {'schema_version': 2, 'ok': True, 'data': {}}),
    (0, {'schema_version': 1, 'ok': True, 'data': []}),
    (0, {'schema_version': 1, 'ok': True, 'data': {'af-mlir': {'version': '9.2', 'sha256': 'bad'}}}),
    (0, {'schema_version': 1, 'ok': True, 'data': {'af-mlir': {'sha256': 'a' * 64}}}),
    (2, 'usage: afx env: invalid choice versions'),
])
def test_versions_failure_never_falls_back(cfg, monkeypatch, code, payload):
    output = payload if isinstance(payload, str) else json.dumps(payload)
    monkeypatch.setattr(common, 'run', lambda *a, **k: subprocess.CompletedProcess(a, code, output, ''))
    with pytest.raises(common.WorkflowError) as error:
        runtime.backend_versions(cfg, {})
    assert error.value.code == 'AFX_ENV_VERSIONS_FAILED'


@pytest.mark.parametrize('backends', [('af-legacy',), ('af-mlir',), ('af-legacy', 'af-mlir')])
def test_verification_uses_the_shared_autofuse_identity(backends):
    package = {'version': '9.2_rc', 'sha256': 'd' * 64}
    versions = {backend: dict(package, backend=backend) for backend in backends}
    assert runtime.af_identity(versions) == package


def test_snapshot_records_version_failure_without_blocking_first_deploy(cfg, monkeypatch):
    monkeypatch.setattr(runtime, 'environment', lambda c: {})
    monkeypatch.setattr(common, 'capture', lambda *a, **k: '{"packages":{}}')
    monkeypatch.setattr(runtime, 'probe', lambda *a: {'codegen': {'sha256': 'a' * 64}})
    def unavailable(*args):
        raise common.WorkflowError('AFX_ENV_VERSIONS_FAILED', 'upgrade AFX')
    monkeypatch.setattr(runtime, 'backend_versions', unavailable)
    report = snapshot.capture(cfg)
    assert {'component': 'backend_versions', 'error': 'upgrade AFX'} in report['errors']
    assert 'backend_versions' not in report
    assert report['af']['codegen']['sha256'] == 'a' * 64


def test_env_summary_exposes_backend_identities_without_full_inventory():
    versions = {'af-mlir': {'version': '9.2', 'sha256': 'd' * 64}}
    report = {'backend_versions': versions, 'python': {'packages': {'unrelated': {}}}, 'errors': []}
    assert query_views.environment_check(report)['backend_versions'] == versions
    assert 'python' not in query_views.environment_check(report)
    assert query_views.environment_check(report, full=True)['backend_versions'] == versions


@pytest.mark.parametrize('failure', [FileNotFoundError('missing interpreter'), subprocess.TimeoutExpired('afx', 120)])
def test_versions_process_failure(cfg, monkeypatch, failure):
    def run(*a, **k):
        raise failure
    monkeypatch.setattr(common, 'run', run)
    with pytest.raises(common.WorkflowError) as error:
        runtime.backend_versions(cfg, {})
    assert error.value.code == 'AFX_ENV_VERSIONS_FAILED'


@pytest.mark.parametrize('versions,code', [
    ({}, 'AF_BACKEND_UNAVAILABLE'),
    ({'eager-npu': {'version': '9.2', 'sha256': 'a' * 64}}, 'AF_BACKEND_UNAVAILABLE'),
    ({'af-legacy': {'version': '9.2', 'sha256': 'a' * 64},
      'af-mlir': {'version': '9.2', 'sha256': 'b' * 64}}, 'AFX_ENV_VERSIONS_FAILED'),
    ({'af-legacy': {'version': '9.2', 'sha256': 'a' * 64},
      'af-mlir': {'version': '9.3', 'sha256': 'a' * 64}}, 'AFX_ENV_VERSIONS_FAILED'),
])
def test_unavailable_or_conflicting_af_identity_prevents_platform_submission(cfg, monkeypatch, versions, code):
    from afxx.afx import platform
    monkeypatch.setattr(runtime, 'backend_versions', lambda c: versions)
    monkeypatch.setattr(platform, 'call', lambda *a, **k: pytest.fail('must not POST without a shared Autofuse identity'))
    with pytest.raises(common.WorkflowError) as error:
        platform.verify_current(cfg, {'id': 'F001', 'lease_id': 'lease'})
    assert error.value.code == code
