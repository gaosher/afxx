"""Reuse requires exact source bytes and verified installed provenance."""
import copy
import subprocess
import sys
from pathlib import Path
import pytest
from afxx import source, common, execution, jobs
from afxx.environment import runtime
from test_afxx import job_snapshot


@pytest.mark.parametrize('command', ['deploy', 'test'])
@pytest.mark.parametrize('changed', [False, True])
def test_reuse_without_snapshot_rechecks_before_build(cfg, tmp_path, monkeypatch, changed, command):
    remote, _ = source.sync_source(cfg, job_snapshot(cfg, tmp_path/'first'))
    local = job_snapshot(cfg, tmp_path/'local-job')
    manifest = common.read(local/'source.json')
    job = tmp_path/'remote-job'
    request = {'command': command, 'execution_id': 'new'}
    monkeypatch.setattr(source.shutil, 'copy2', lambda *a, **k: pytest.fail('must not copy source'))
    assert source.prepare_reuse(cfg, job, manifest, request)
    assert not (job/'snapshot').exists()
    common.write(job/'source.json', dict(manifest, reuse_workspace=True))
    monkeypatch.setattr(common, 'run', lambda *a, **k: pytest.fail('must not rsync or build'))
    if changed:
        (remote/'build.sh').write_text('subsequent deploy')
        with pytest.raises(common.WorkflowError) as error:
            source.sync_source(cfg, job)
        assert error.value.code == 'SOURCE_CHANGED'
        assert f'重新提交 {command}' in str(error.value)
        assert (remote/'build.sh').read_text() == 'subsequent deploy'
    else:
        source.sync_source(cfg, job)
        assert common.read(job/'result.json')['source_sync']['state'] == 'reused'
    assert not (job/'snapshot').exists()


@pytest.mark.parametrize('change', ['content', 'mode', 'missing', 'extra', 'link'])
def test_source_comparison_detects_all_drift(cfg, tmp_path, change):
    remote, _ = source.sync_source(cfg, job_snapshot(cfg, tmp_path/'first'))
    local = job_snapshot(cfg, tmp_path/'local-job')
    target = remote/'old.cpp'
    if change == 'content': target.write_text('drift')
    elif change == 'mode': target.chmod(0o755)
    elif change == 'missing': target.unlink()
    elif change == 'extra': (remote/'extra.cpp').write_text('extra')
    else:
        target.unlink(); target.symlink_to('build.sh')
    assert not source.prepare_reuse(cfg, tmp_path/'new', common.read(local/'source.json'), {})


def test_identical_source_skips_rsync_but_ignores_build_products(cfg, tmp_path, monkeypatch):
    remote, _ = source.sync_source(cfg, job_snapshot(cfg, tmp_path/'first'))
    (remote/'build').mkdir(); (remote/'build/object').write_text('cached')
    second = job_snapshot(cfg, tmp_path/'second')
    monkeypatch.setattr(common, 'run', lambda *a, **k: pytest.fail('must not rsync'))
    source.sync_source(cfg, second)
    assert common.read(second/'result.json')['source_sync']['state'] == 'reused'
    assert (remote/'build/object').read_text() == 'cached'


@pytest.mark.parametrize('command', ['deploy', 'test'])
@pytest.mark.parametrize('matching', [True, False])
def test_submit_excludes_snapshot_only_after_remote_confirmation(cfg, tmp_path, monkeypatch, matching, command):
    monkeypatch.setattr(jobs, "ensure_runtime", lambda *a: None)
    from test_agent_interface import request
    monkeypatch.setattr(jobs, 'query_job', lambda c, job, action: {'state': 'not_found' if action == 'prepare' else 'queued'})
    calls = []
    monkeypatch.setattr(jobs, 'prepare_source_reuse', lambda *a: matching)
    original = common.run
    def run(argv, **kwargs):
        if argv[0] == 'npursync':
            calls.append(argv)
            if '--exclude=/snapshot/' in argv:
                assert common.read(Path(argv[-2])/'source.json')['reuse_workspace'] == matching
            return
        return original(argv, **kwargs)
    monkeypatch.setattr(common, 'run', run)
    jobs.submit(cfg, request(command), 'reuse-test', False)
    assert len(calls) == (1 if matching else 2)
    assert '--exclude=/snapshot/' in calls[0]
    if not matching:
        assert calls[1][-2].endswith('/snapshot/')
        assert '--delete' in calls[1]
        assert any(a.startswith('--rsync-path=') for a in calls[1])


@pytest.fixture
def installed(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, 'registry', lambda c: tmp_path/'registry')
    job = job_snapshot(cfg, tmp_path/'previous')
    manifest = common.read(job/'source.json')
    evidence = {k: {'path': '/installed/'+k, 'sha256': k} for k in ('pyautofuse','adapter','codegen')}
    record = {'state':'success', 'job':'previous', 'environment':cfg['connection']['environment'],
              'install_root':str(Path(cfg['runtime']['install_root']).resolve()),
              'source':{'path':str(job/'source.json'), 'sha256':common.sha(job/'source.json'),
                        'snapshot_sha256':manifest['sha256'], 'base_commit':manifest['base_commit']},
              'build_identity':execution.build_identity(cfg), 'runtime':evidence,
              'client_coordination':{'state':'restored'}, 'package':'/original/package.run'}
    common.write(job/'result.json', record)
    common.write(tmp_path/'registry.json', runtime.deployment_reference(job/'result.json'))
    monkeypatch.setattr(runtime, 'probe', lambda *a, **kw: copy.deepcopy(evidence))
    new = job_snapshot(cfg, tmp_path/'new')
    common.write(new/'result.json', {'source_sync':{'state':'reused'}})
    return new, manifest, evidence, job


def test_installed_reuse_records_current_run_without_installing(cfg, installed, monkeypatch):
    job, manifest, _, previous = installed
    monkeypatch.setattr(common, 'run', lambda *a, **k: pytest.fail('no build or install'))
    assert execution.reuse_installed(cfg, job, manifest, {})
    record = runtime.current_deployment(cfg, job/'result.json')
    assert record['installation_state'] == 'reused'
    assert record['reused_from'] == str((previous/'result.json').resolve())
    assert 'client_coordination' not in record


def test_failed_reuse_probe_keeps_traceback_in_file(cfg, installed, monkeypatch, capfd):
    job, manifest, _, previous = installed
    reference = (runtime.registry(cfg).with_suffix('.json')).read_bytes()

    def probe(c, env, job, *, stderr, require_mlir):
        return common.capture(
            [sys.executable, '-c', "raise ValueError('loaded codegen was built without the MLIR bridge')"],
            stderr=stderr,
        )

    monkeypatch.setattr(runtime, 'probe', probe)
    assert not execution.reuse_installed(cfg, job, manifest, {})
    output = capfd.readouterr()
    assert 'continuing with build' in output.out
    assert str(job / 'reuse-probe.log') in output.out
    assert 'Traceback' not in output.out + output.err
    assert 'Traceback' in (job / 'reuse-probe.log').read_text()
    assert 'without the MLIR bridge' in (job / 'reuse-probe.log').read_text()
    assert runtime.registry(cfg).with_suffix('.json').read_bytes() == reference
    assert 'installation_state' not in common.read(job / 'result.json')


@pytest.mark.parametrize('redirect', [False, True])
def test_runtime_probe_stderr_is_redirected_only_when_requested(cfg, tmp_path, monkeypatch, capfd, redirect):
    capture = common.capture

    def failing_capture(argv, **kwargs):
        return capture([sys.executable, '-c', "raise ValueError('probe failure')"], **kwargs)

    monkeypatch.setattr(common, 'capture', failing_capture)
    with (tmp_path / 'probe.log').open('w') as diagnostics:
        with pytest.raises(subprocess.CalledProcessError):
            runtime.probe(cfg, {}, tmp_path, stderr=diagnostics if redirect else None)
    output = capfd.readouterr()
    assert ('Traceback' in output.err) == (not redirect)
    assert ('Traceback' in (tmp_path / 'probe.log').read_text()) == redirect


@pytest.mark.parametrize('mapped', ['installed', 'foreign', 'missing', 'ambiguous', 'deleted',
                                    'mlir', 'missing_api', 'missing_bridge'])
def test_probe_checks_the_actual_loaded_codegen(cfg, tmp_path, mapped, capfd):
    cfg['build']['enable_mlir'] = True  # Default probes inspect the installed artifacts.
    root = Path(cfg['runtime']['install_root'])
    package = root / 'autofuse'
    package.mkdir(parents=True)
    (package / '__init__.py').touch()
    adapter = package / 'compile_adapter.py'
    adapter.touch()
    debugger = tmp_path / 'autofusex'
    debugger.mkdir()
    (debugger / '__init__.py').touch()
    # Supply process mappings without requiring Linux or real Autofuse libraries.
    codegen = root / 'lib with spaces' / 'libaihac_codegen.so'
    codegen.parent.mkdir()
    codegen.write_text('installed codegen')
    foreign = tmp_path / codegen.name
    foreign.write_text('foreign codegen')
    paths = {
        'installed': [codegen, codegen],
        'foreign': [foreign],
        'missing': [],
        'ambiguous': [codegen, foreign],
        'deleted': [str(codegen) + ' (deleted)'],
    }.get(mapped, [codegen])
    maps = ''.join(f'1000-2000 r-xp 0000 00:00 1 {path}\n' for path in paths)
    extension = package / 'pyautofuse.py'
    extension.write_text(
        'from pathlib import Path\n'
        '_read_text = Path.read_text\n'
        'def read_text(self, *args, **kwargs):\n'
        f'    if str(self) == "/proc/self/maps": return {maps!r}\n'
        '    return _read_text(self, *args, **kwargs)\n'
        'Path.read_text = read_text\n'
    )
    args = (cfg, {'PYTHONPATH': f'{root}:{tmp_path}'}, tmp_path)
    mlir = mapped in ('mlir', 'missing_api', 'missing_bridge')
    if mlir:
        # The stub AFX package has no private backend modules.
        if mapped != 'missing_api':
            adapter.write_text('build_tiling_obj = build_kernel_obj = build_kernel_so = len')
        nm = tmp_path / 'nm'
        symbol = 'Other' if mapped == 'missing_bridge' else 'RunMlirCodegen'
        nm.write_text(f'#!/bin/sh\n[ "$3" = "{codegen}" ] || exit 1\necho "000 T {symbol}"\n')
        nm.chmod(0o755)
        args[1]['PATH'] = str(tmp_path)
    if mapped in ('missing_api', 'missing_bridge'):
        with pytest.raises(subprocess.CalledProcessError):
            runtime.probe(*args, interpreter=sys.executable, require_mlir=True)
        expected = 'missing compile APIs' if mapped == 'missing_api' else 'without the MLIR bridge'
        assert expected in capfd.readouterr().err
    elif mapped in ('installed', 'mlir'):
        evidence = runtime.probe(*args, interpreter=sys.executable, require_mlir=mlir)
        for key, path in {'pyautofuse': extension, 'adapter': adapter, 'codegen': codegen}.items():
            assert evidence[key] == {'path': str(path.resolve()), 'sha256': common.sha(path)}
    elif mapped == 'foreign':
        with pytest.raises(ValueError, match='loaded outside installation: codegen'):
            runtime.probe(*args, interpreter=sys.executable)
    else:
        with pytest.raises(subprocess.CalledProcessError):
            runtime.probe(*args, interpreter=sys.executable)


@pytest.mark.parametrize('change', ['source','config','path','hash','failed','old_record','receipt'])
def test_installed_reuse_rejects_mismatches(cfg, installed, monkeypatch, change):
    job, manifest, evidence, previous = installed
    if change == 'source': manifest = dict(manifest, sha256='different')
    elif change == 'config': cfg['build']['enable_mlir'] = not cfg['build']['enable_mlir']
    elif change in ('path','hash'):
        evidence['pyautofuse']['path' if change == 'path' else 'sha256'] = 'different'
    else:
        record = common.read(previous/'result.json')
        if change == 'failed': record['state'] = 'failed'
        elif change == 'old_record': record.pop('build_identity')
        else: record['package'] = 'tampered'
        common.write(previous/'result.json', record)
        if change != 'receipt':
            common.write(runtime.registry(cfg).with_suffix('.json'), runtime.deployment_reference(previous/'result.json'))
    assert not execution.reuse_installed(cfg, job, manifest, {})


def test_remote_adapter_checks_matching_source_without_copying(cfg, tmp_path, monkeypatch):
    import subprocess
    import sys
    source.sync_source(cfg, job_snapshot(cfg, tmp_path/'first'))
    local = job_snapshot(cfg, tmp_path/'submission')
    from afxx import bundle
    receipt = bundle.prepare(cfg)
    local_runtime = Path(cfg['local']['state_dir']) / 'runtimes' / receipt['sha256']
    common.write(local/'request.json', {'command':'deploy','execution_id':'new', 'runtime': {'path':str(local_runtime)}, 'large_request': 'x' * 300000})
    import json
    def remote(c, argv, **kwargs):
        assert sum(map(len, argv)) < 4096
        return json.loads(subprocess.check_output([sys.executable, *argv[1:]], text=True, **kwargs))
    monkeypatch.setattr(jobs, 'remote', remote)
    remote = tmp_path/'remote-job'
    assert jobs.prepare_source_reuse(cfg, local, remote)
    assert not (remote/'snapshot').exists()


def test_reuse_is_visible_in_deploy_status(cfg, installed, monkeypatch):
    from afxx import deploy_runs
    job, manifest, _, _ = installed
    assert execution.reuse_installed(cfg, job, manifest, {})
    monkeypatch.setattr(jobs, 'query_job', lambda *a: {
        'state':'success', 'task_type':'deploy', 'result.json':common.read(job/'result.json')})
    result = deploy_runs.view(cfg, {'execution':'new','dry_run':False,'run':2})
    assert result['installation_state'] == 'reused'
    assert result['source_sync']['state'] == 'reused'
    assert result['reused_from']


def test_deploy_reuses_install_without_build_or_client_restart(cfg, installed, monkeypatch):
    from afxx.afx import launcher
    job, _, _, _ = installed
    monkeypatch.setattr(execution, 'record_environment', lambda *a: None)
    monkeypatch.setattr(runtime, 'environment', lambda *a, **kw: {})
    monkeypatch.setattr(runtime, 'venv_preflight', lambda *a: None)
    monkeypatch.setattr(launcher, 'control', lambda *a, **k: pytest.fail('must not restart client'))
    original = common.run
    def run(argv, **kwargs):
        assert argv[0] != 'bash', 'must not build or install'
        return original(argv, **kwargs)
    monkeypatch.setattr(common, 'run', run)
    execution.deploy(cfg, job)
    assert common.read(job/'result.json')['installation_state'] == 'reused'
    assert not (job/'packages').exists()


@pytest.mark.parametrize('force', [False, True])
def test_force_uploads_even_matching_source(cfg, tmp_path, monkeypatch, force):
    monkeypatch.setattr(jobs, "ensure_runtime", lambda *a: None)
    from test_agent_interface import request
    monkeypatch.setattr(jobs, 'query_job', lambda c, job, action: {'state': 'not_found' if action == 'prepare' else 'queued'})
    monkeypatch.setattr(jobs, 'prepare_source_reuse', lambda *a: True)
    calls = []
    original = common.run
    def run(argv, **kwargs):
        if argv[0] == 'npursync':
            calls.append(argv)
            if '--exclude=/snapshot/' in argv:
                assert common.read(Path(argv[-2])/'source.json')['reuse_workspace'] == (not force)
            return
        return original(argv, **kwargs)
    monkeypatch.setattr(common, 'run', run)
    jobs.submit(cfg, dict(request('deploy'), force=force), 'force-upload', False)
    assert '--exclude=/snapshot/' in calls[0]
    assert len(calls) == (2 if force else 1)


def test_force_syncs_matching_workspace(cfg, tmp_path, monkeypatch):
    source.sync_source(cfg, job_snapshot(cfg, tmp_path / 'first-force'))
    job = job_snapshot(cfg, tmp_path / 'second-force')
    common.write(job / 'request.json', {'force': True})
    calls = []
    original = common.run
    def run(argv, **kwargs):
        calls.append(argv)
        return original(argv, **kwargs)
    monkeypatch.setattr(common, 'run', run)
    source.sync_source(cfg, job)
    assert calls
    assert common.read(job / 'result.json')['source_sync']['state'] == 'synced'


@pytest.mark.parametrize('clean', [False, True])
def test_rebuild_options_skip_package_reuse_and_clean_only_build(cfg, tmp_path, monkeypatch, clean):
    job = job_snapshot(cfg, tmp_path / 'rebuild')
    common.write(job / 'request.json', {'clean': clean, 'force': not clean})
    remote = Path(cfg['remote']['source_dir'])
    remote.mkdir(parents=True, exist_ok=True)
    (remote / 'build').mkdir()
    (remote / 'build' / 'old-cache').touch()
    (remote / 'keep').touch()
    monkeypatch.setattr(execution, 'record_environment', lambda *a: None)
    monkeypatch.setattr(runtime, 'environment', lambda *a, **kw: {})
    monkeypatch.setattr(runtime, 'venv_preflight', lambda *a: None)
    monkeypatch.setattr(source, 'sync_source', lambda *a: (remote, {}))
    monkeypatch.setattr(execution, 'reuse_installed', lambda *a: pytest.fail('must rebuild'))
    def build(*a, **kw):
        assert (remote / 'build' / 'old-cache').exists() == (not clean)
        assert (remote / 'keep').exists()
        raise RuntimeError('reached build')
    monkeypatch.setattr(common, 'run', build)
    with pytest.raises(RuntimeError, match='reached build'):
        execution.deploy(cfg, job)


def test_clean_refuses_build_symlink(cfg, tmp_path, monkeypatch):
    job = job_snapshot(cfg, tmp_path / 'clean-symlink')
    common.write(job / 'request.json', {'clean': True})
    remote = Path(cfg['remote']['source_dir'])
    remote.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'keep').touch()
    (remote / 'build').symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(execution, 'record_environment', lambda *a: None)
    monkeypatch.setattr(runtime, 'environment', lambda *a, **kw: {})
    monkeypatch.setattr(runtime, 'venv_preflight', lambda *a: None)
    monkeypatch.setattr(source, 'sync_source', lambda *a: (remote, {}))
    with pytest.raises(ValueError, match='symlink'):
        execution.deploy(cfg, job)
    assert (outside / 'keep').exists()


def test_deploy_rechecks_reused_source_after_acquiring_lock(cfg, tmp_path, monkeypatch):
    from contextlib import contextmanager
    remote, _ = source.sync_source(cfg, job_snapshot(cfg, tmp_path/'first-lock'))
    local = job_snapshot(cfg, tmp_path/'local-lock')
    manifest = common.read(local/'source.json')
    job = tmp_path/'remote-lock'
    assert source.prepare_reuse(cfg, job, manifest, {'command': 'deploy'})
    common.write(job/'source.json', dict(manifest, reuse_workspace=True))
    monkeypatch.setattr(execution, 'record_environment', lambda *a: None)
    monkeypatch.setattr(runtime, 'environment', lambda *a, **kw: {})
    monkeypatch.setattr(runtime, 'venv_preflight', lambda *a: None)
    monkeypatch.setattr(execution, 'reuse_installed', lambda *a: pytest.fail('must fail before package reuse'))
    monkeypatch.setattr(common, 'run', lambda *a, **k: pytest.fail('must not build or sync'))
    original_lock = common.lock
    acquired = []

    @contextmanager
    def lock(path, *args, **kwargs):
        with original_lock(path, *args, **kwargs):
            if Path(path).name.startswith('source-'):
                # Another deployment changed the workspace while this run waited.
                (remote/'build.sh').write_text('another deployment')
                acquired.append(path)
            yield

    monkeypatch.setattr(common, 'lock', lock)
    with pytest.raises(common.WorkflowError) as error:
        execution.deploy(cfg, job)
    assert error.value.code == 'SOURCE_CHANGED'
    assert len(acquired) == 1
    assert (remote/'build.sh').read_text() == 'another deployment'
    assert not (job/'snapshot').exists()
    assert not (job/'packages').exists()


@pytest.mark.parametrize('manual', [False, True])
@pytest.mark.parametrize('mismatch', [False, True])
def test_reuse_recovers_failed_client_without_reinstalling(cfg, installed, tmp_path, monkeypatch, manual, mismatch):
    from afxx.afx import launcher
    job, manifest, evidence, previous = installed
    before = dict(state='idle', daemon_running=True, home=str(tmp_path/'client'),
                  active_runs=[], active_operation=None, execution_environment={
                      'python': runtime.python(cfg),
                      'env': {'ASCEND_HOME_PATH': str(Path(cfg['runtime']['install_root'])/'cann')}})
    record = common.read(previous/'result.json')
    record['client_coordination'] = {'state':'restore_failed', 'before':before}
    common.write(previous/'result.json', record)
    common.write(runtime.registry(cfg).with_suffix('.json'), runtime.deployment_reference(previous/'result.json'))
    saved = (previous/'result.json').read_bytes()
    started = manual
    calls = []
    def control(c, action, **kwargs):
        nonlocal started
        calls.append(action)
        if action == 'start':
            started = True
            return dict(before)
        if action == 'shutdown':
            started = False
            return dict(state='stopped', daemon_running=False)
        assert action == 'status'
        return copy.deepcopy(before) if started else dict(state='stopped', daemon_running=False)
    def probe(*a, **kwargs):
        value = copy.deepcopy(evidence)
        if mismatch and kwargs.get('interpreter'):
            value['codegen']['sha256'] = 'wrong'
        return value
    monkeypatch.setattr(launcher, 'control', control)
    monkeypatch.setattr(runtime, 'probe', probe)
    monkeypatch.setattr(common, 'run', lambda *a, **k: pytest.fail('no build/install'))
    if mismatch:
        with pytest.raises(common.WorkflowError) as error:
            execution.reuse_installed(cfg, job, manifest, {})
        assert error.value.code == 'DEPLOY_CLIENT_RESTORE_FAILED'
    else:
        assert execution.reuse_installed(cfg, job, manifest, {})
    result = common.read(job/'result.json')
    assert result['installation_state'] == 'reused'
    assert result['client_coordination']['state'] == ('restore_failed' if mismatch else 'restored')
    if not mismatch:
        assert result['client_coordination']['execution_environment_state'] == 'verified'
        runtime.current_deployment(cfg, job/'result.json')
    else:
        with pytest.raises(common.WorkflowError):
            runtime.current_deployment(cfg, job/'result.json')
    assert calls.count('start') == (0 if manual else 1)
    assert calls.count('shutdown') == (1 if mismatch and not manual else 0)
    assert (previous/'result.json').read_bytes() == saved
