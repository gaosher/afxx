import io
import json
from pathlib import Path
import sys
from urllib.error import HTTPError

import pytest

from afxx import ci_package as ci, cli, common, jobs, execution

HEADERS = {'ETag': '"object-1"', 'Last-Modified': 'Sat, 05 Dec 2026 11:04:29 GMT', 'Content-Length': '4'}


class Response(io.BytesIO):
    headers = HEADERS


def fixture_preview(cfg, monkeypatch):
    monkeypatch.setattr(jobs, 'remote', lambda *a: dict(state='success', machine='aarch64', os_id='ubuntu', version='24.04'))
    monkeypatch.setattr(ci, 'urlopen', lambda *a, **k: Response(b'data'))
    return ci.preview(cfg)


@pytest.mark.parametrize('machine,os_id,version,suffix', [
    ('aarch64', 'ubuntu', '24.04', 'aarch64_ubuntu24.run'),
    ('x86_64', 'ubuntu', '22.04', 'x86_64.run'),
])
def test_architecture_mapping(machine, os_id, version, suffix):
    assert ci.artifact_url(machine, os_id, version).endswith(suffix)


def test_unsupported_architecture():
    with pytest.raises(common.WorkflowError, match='没有匹配'):
        ci.artifact_url('aarch64', 'ubuntu', '22.04')


def test_confirmation_required_before_submission(cfg, monkeypatch):
    record = fixture_preview(cfg, monkeypatch)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    with pytest.raises(common.WorkflowError) as error:
        ci.confirm(cfg)
    assert error.value.code == 'PACKAGE_CONFIRMATION_REQUIRED'
    assert error.value.data['ci_package']['updated_at'] == '2026-12-05T11:04:29+00:00'
    assert ci.confirm(cfg, record['confirmation']) == record
    with pytest.raises(common.WorkflowError) as error:
        ci.confirm(cfg, 'old-object')
    assert error.value.code == 'PACKAGE_CHANGED'
    assert ci.confirm(cfg, dry_run=True) == record


def test_interactive_decline_never_submits(cfg, monkeypatch, capsys):
    fixture_preview(cfg, monkeypatch)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: 'n')
    with pytest.raises(common.WorkflowError) as error:
        ci.confirm(cfg)
    assert error.value.code == 'PACKAGE_NOT_CONFIRMED'
    assert 'OBS 包更新时间 (UTC+8): 2026-12-05T19:04:29+08:00' in capsys.readouterr().err


@pytest.mark.parametrize('changed', ['none', 'etag', 'short', 'precondition'])
def test_download_binds_confirmed_object(cfg, tmp_path, monkeypatch, changed):
    record = fixture_preview(cfg, monkeypatch)
    monkeypatch.setattr(ci.platform, 'machine', lambda: 'aarch64')
    monkeypatch.setattr(ci.platform, 'freedesktop_os_release', lambda: {'ID': 'ubuntu', 'VERSION_ID': '24.04'})
    def download(request, **kwargs):
        assert request.get_header('If-match') == record['etag']
        if changed == 'precondition':
            raise HTTPError(record['url'], 412, 'changed', {}, None)
        response = Response(b'x' if changed == 'short' else b'data')
        response.headers = dict(HEADERS)
        if changed == 'etag': response.headers['ETag'] = '"object-2"'
        return response
    monkeypatch.setattr(ci, 'urlopen', download)
    job = tmp_path / 'job'
    job.mkdir()
    if changed == 'none':
        assert ci.download(record, job).read_bytes() == b'data'
    else:
        with pytest.raises(common.WorkflowError): ci.download(record, job)
        assert not list((job / 'packages').glob('*.run'))
    assert not list((job / 'packages').glob('*.partial'))


def test_package_submit_never_freezes_or_syncs_source(cfg, monkeypatch):
    record = fixture_preview(cfg, monkeypatch)
    monkeypatch.setattr(jobs.workflow_source, 'freeze', lambda *a: pytest.fail('no source snapshot'))
    result = jobs.submit(cfg, {'command': 'deploy', 'ci_package': record}, 'pr-package', True)
    local = Path(result['local'])
    assert not (local / 'source.json').exists()
    monkeypatch.setattr(jobs, 'ensure_runtime', lambda *a: None)
    monkeypatch.setattr(jobs, 'prepare_source_reuse', lambda *a: pytest.fail('no source comparison'))
    transfers = []
    monkeypatch.setattr(common, 'run', lambda args, **k: transfers.append(args))
    jobs.upload_task(cfg, common.read(local / 'request.json'), local, result['remote'])
    assert len(transfers) == 1
    assert not any('--rsync-path' in part for part in transfers[0])


def test_cli_preview_and_confirmed_submission(cfg, monkeypatch):
    record = fixture_preview(cfg, monkeypatch)
    monkeypatch.setattr(cli.workflow_config, 'config', lambda *a: cfg)
    monkeypatch.setattr(jobs, 'local_preflight', lambda *a: None)
    monkeypatch.setattr(cli.deploy_runs, 'submit', lambda *a: pytest.fail('preview must not submit'))
    monkeypatch.setattr(sys, 'argv', ['afxx', 'deploy', '--ci-package', '--dry-run'])
    assert cli.main()['ci_package'] == record
    captured = []
    monkeypatch.setattr(cli.deploy_runs, 'submit', lambda c, r, *a: captured.append(r) or {'state': 'queued'})
    monkeypatch.setattr(sys, 'argv', ['afxx', 'deploy', '--ci-package', '--confirm-package', record['confirmation'], '--workflow-id', 'pr3175', '--detach'])
    assert cli.main()['state'] == 'queued'
    assert captured[0]['ci_package'] == record


def test_ci_deploy_uses_shared_installer_without_build(cfg, tmp_path, monkeypatch):
    job = tmp_path / 'ci-job'
    job.mkdir()
    package = job / 'artifact.run'
    package.write_text('package')
    artifact = {'pr': 3175}
    common.write(job / 'request.json', {'command': 'deploy', 'ci_package': artifact})
    monkeypatch.setattr(ci, 'download', lambda *a: package)
    monkeypatch.setattr(execution.workflow_runtime, 'environment', lambda *a: {})
    monkeypatch.setattr(execution, 'record_environment', lambda *a: None)
    monkeypatch.setattr(execution.workflow_source, 'sync_source', lambda *a: pytest.fail('must not sync'))
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        if '--noexec' in args:
            assert '--target' not in args
            assert '--quiet' in args and '--nox11' in args
            root = Path(next(arg.split('=', 1)[1] for arg in args if isinstance(arg, str) and arg.startswith('--extract='))); root.mkdir()
            (root / 'pyautofuse.so').write_text('binary')
    monkeypatch.setattr(common, 'run', run)
    installed = []
    monkeypatch.setattr(execution, 'install_package', lambda *a: installed.append(a))
    execution.deploy(cfg, job)
    assert installed[0][-1]['ci_package'] == artifact
    assert installed[0][-2] == {'pyautofuse.so'}
    assert not any('build.sh' in args for args in calls)


def test_mcp_summary_retains_confirmation_metadata():
    from afxx.query_views import operation_result
    result = operation_result({'ok': False, 'data': {'ci_package': {'confirmation': 'hash', 'updated_at': 'date'}},
                               'error': {'code': 'PACKAGE_CONFIRMATION_REQUIRED', 'message': 'confirm'}})
    assert result['data']['ci_package']['confirmation'] == 'hash'


def test_shared_installer_verifies_ci_files_and_records_provenance(cfg, tmp_path, monkeypatch):
    from contextlib import nullcontext
    from afxx import deploy_client
    runtime = execution.workflow_runtime
    job = tmp_path / 'install-ci'
    job.mkdir()
    package = job / 'artifact.run'
    package.write_text('package bytes')
    extracted = job / 'package-content'
    extracted.mkdir()
    installed = Path(cfg['runtime']['install_root'])
    installed.mkdir()
    evidence = {}
    for name in ('pyautofuse', 'adapter', 'codegen'):
        (extracted / (name + '.so')).write_text(name)
        path = installed / (name + '.so'); path.write_text(name)
        evidence[name] = {'path': str(path), 'sha256': common.sha(path)}
    monkeypatch.setattr(deploy_client, 'coordinate', lambda *a: nullcontext(None))
    monkeypatch.setattr(runtime, 'check_idle', lambda *a, **k: None)
    monkeypatch.setattr(runtime, 'environment', lambda *a: {})
    monkeypatch.setattr(runtime, 'venv_preflight', lambda *a: None)
    cfg['build']['enable_mlir'] = True
    def probe(*args, require_mlir):
        assert require_mlir is False
        return evidence
    monkeypatch.setattr(runtime, 'probe', probe)
    monkeypatch.setattr(runtime, 'registry', lambda *a: tmp_path / 'registry')
    calls = []
    monkeypatch.setattr(common, 'run', lambda args, **kw: calls.append(args))
    artifact = {'pr': 3175, 'etag': '"pinned"'}
    execution.install_package(cfg, job, package, {}, extracted, {'pyautofuse.so'}, {'ci_package': artifact})
    result = common.read(job / 'result.json')
    assert result['ci_package'] == artifact and 'source' not in result
    assert result['package_sha256'] == common.sha(package)
    assert runtime.current_deployment(cfg, job / 'result.json') == result
    assert any('--upgrade' in args for args in calls)
    package.write_text('changed')
    with pytest.raises(ValueError, match='CI package missing or changed'):
        runtime.current_deployment(cfg, job / 'result.json')


@pytest.mark.parametrize('options', [
    ['--ci-package', '--force'], ['--ci-package', '--clean'],
    ['--confirm-package', 'token'], ['--ci-package', '--source', '/some/source'],
])
def test_cli_rejects_conflicting_package_options(cfg, monkeypatch, options):
    monkeypatch.setattr(cli.workflow_config, 'config', lambda *a: cfg)
    monkeypatch.setattr(jobs, 'local_preflight', lambda *a: None)
    monkeypatch.setattr(ci, 'preview', lambda *a: pytest.fail('reject before network'))
    monkeypatch.setattr(sys, 'argv', ['afxx', 'deploy', *options])
    with pytest.raises(common.WorkflowError) as error:
        cli.main()
    assert error.value.code == 'INVALID_ARGUMENT'
