"""Artifact failures retain actionable diagnostics without server response secrets."""
import urllib.error
import pytest
from afxx import common
from afxx.environment import python as env


@pytest.mark.parametrize('status', [401, 403, 404, 429, 500, 503])
def test_http_download_error(tmp_path, monkeypatch, status):
    url = 'https://packages.example/Daily/20261202.1/torch.tar.gz'
    def fail(*args, **kwargs):
        raise urllib.error.HTTPError(url + '?secret=hidden', status, 'hidden-secret', {}, None)
    monkeypatch.setattr(env.urllib.request, 'urlopen', fail)
    with pytest.raises(common.WorkflowError) as caught:
        env.fetch(url, tmp_path/'package.tar.gz')
    error = caught.value
    assert error.code == 'ARTIFACT_DOWNLOAD_FAILED'
    assert error.data['http_status'] == status
    assert error.data['url'] == url
    assert f'HTTP {status}' in str(error)
    assert 'hidden' not in str(error) + str(error.data)
    if status == 404:
        assert '不存在' in str(error) and 'latest' in str(error)


def test_connection_failure(tmp_path, monkeypatch):
    def fail(*a, **kw):
        raise urllib.error.URLError(TimeoutError('private proxy credential'))
    monkeypatch.setattr(env.urllib.request, 'urlopen', fail)
    with pytest.raises(common.WorkflowError) as caught:
        env.fetch('https://packages.example/wheel', tmp_path/'wheel')
    assert caught.value.data['error_type'] == 'TimeoutError'
    assert 'private' not in str(caught.value)


def test_structured_download_failure_saved_for_worker(tmp_path, monkeypatch):
    error = common.WorkflowError('ARTIFACT_DOWNLOAD_FAILED', 'HTTP 404', {'http_status': 404})
    def fail(*a):
        raise error
    monkeypatch.setattr(env, 'execute_environment', fail)
    with pytest.raises(common.WorkflowError):
        env.execute({}, tmp_path, 'init', None)
    report = common.read(tmp_path/'result.json')
    assert report['error_code'] == error.code
    assert report['error'] == str(error)
    assert report['error_details'] == error.data
