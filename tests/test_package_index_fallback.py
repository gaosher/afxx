"""Exercise version-level fallback with real uv and local, offline indexes."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib
import zipfile

import pytest
from afxx.environment import python as env
from test_af_python_env import env_cfg


@pytest.mark.parametrize('primary', ['https://pypi.org/simple', 'https://pypi.org/simple/'])
def test_official_primary_not_duplicated(env_cfg, primary):
    env_cfg['python_env']['index_url'] = primary
    assert env.ordinary_indexes(env_cfg) == [
        {'name':'pypi','url':'https://pypi.org/simple','default':True}]
    assert 'UV_INDEX' not in env.uv_env(env_cfg)


@pytest.mark.parametrize('primary_missing', [False, True])
@pytest.mark.parametrize('configured', [False, True])
@pytest.mark.parametrize('requirement,expected', [('probe-package==2.0','2.0'), ('probe-package>=1.0','1.0')])
def test_real_uv_prefers_primary_and_falls_back_by_version(env_cfg, tmp_path, monkeypatch, configured, requirement, expected, primary_missing):
    uv = shutil.which('uv')
    if not uv:
        pytest.skip('uv executable needed for offline index contract')
    for index, version in [('primary','1.0'), ('fallback','2.0')]:
        if index == 'primary' and primary_missing:
            (tmp_path/index).mkdir()
            continue
        directory = tmp_path/index/'probe-package'
        directory.mkdir(parents=True)
        filename = f'probe_package-{version}-py3-none-any.whl'
        with zipfile.ZipFile(directory/filename, 'w') as archive:
            metadata = f'probe_package-{version}.dist-info'
            archive.writestr(metadata+'/METADATA', f'Metadata-Version: 2.1\nName: probe-package\nVersion: {version}\n')
            archive.writestr(metadata+'/WHEEL', 'Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
            archive.writestr(metadata+'/RECORD', '')
        (directory/'index.html').write_text(f'<a href="{filename}">{filename}</a>')
    primary, fallback = [(tmp_path/name).as_uri() for name in ('primary','fallback')]
    original = env.workflow_config.package_source
    monkeypatch.setattr(env.workflow_config, 'package_source',
        lambda name: fallback if name == 'python_fallback_index' else original(name))
    env_cfg['python_env'].update(index_url=primary, uv_bin=uv)
    project = tmp_path/'pyproject.toml'
    project.write_text('[project]\nname="test-env"\nversion="0"\ndependencies='+json.dumps([requirement])+'\n')
    if configured:
        indexes = env.ordinary_indexes(env_cfg)
        (tmp_path/'uv.toml').write_text('index-strategy="unsafe-first-match"\n' + ''.join(
            '[[index]]\n'+''.join(k+'='+json.dumps(v)+'\n' for k,v in index.items()) for index in indexes))
    if configured:
        with project.open('a') as stream:
            stream.write((tmp_path/'uv.toml').read_text().replace('[[index]]', '[[tool.uv.index]]')
                         .replace('index-strategy="unsafe-first-match"\n', ''))
    calls = []
    original_run = env.workflow_common.run

    def record_run(argv, **kwargs):
        if '--config-file' in argv:
            settings = tomllib.loads(Path(argv[argv.index('--config-file')+1]).read_text())
            calls.append([i['url'] for i in settings['index'] if not i.get('explicit')])
        else:
            variables = kwargs['env']
            calls.append([*([variables['UV_INDEX']] if 'UV_INDEX' in variables else []),
                          variables['UV_DEFAULT_INDEX']])
        return original_run(argv, **kwargs)

    monkeypatch.setattr(env.workflow_common, 'run', record_run)
    output = tmp_path/'requirements.txt'
    env.uv(env_cfg, ['pip','compile',str(project),'--python',sys.executable,'--output-file',str(output)], tmp_path)
    expected = '2.0' if primary_missing else expected
    assert f'probe-package=={expected}' in output.read_text()
    assert calls == ([[primary], [primary, fallback]] if expected == '2.0' else [[primary]])
    if configured:
        # A dedicated source binding must not escape to the official fallback.
        project.write_text('[project]\nname="test-env"\nversion="0"\ndependencies=["probe-package==2.0"]\n'
                           '[tool.uv.sources]\nprobe-package={index="dedicated"}\n')
        with (tmp_path/'uv.toml').open('a') as stream:
            stream.write('[[index]]\nname="dedicated"\nexplicit=true\nurl='+json.dumps(primary)+'\n')
        with pytest.raises(subprocess.CalledProcessError):
            env.uv(env_cfg, ['pip','compile',str(project),'--python',sys.executable], tmp_path)


@pytest.mark.parametrize('diagnostic', [
    'error: Failed to fetch: network timeout',
    'error: 401 Unauthorized',
    'No solution found: package-a requires package-b<1, but package-c requires package-b>=2',
])
def test_non_availability_errors_do_not_retry(env_cfg, tmp_path, monkeypatch, diagnostic):
    calls = []
    # A missing-version error from an earlier invocation must not trigger retry.
    (tmp_path/'uv.log').write_text('No solution found: there is no version of old==1\n')

    def fail(argv, **kwargs):
        calls.append(argv)
        kwargs['stdout'].write(diagnostic)
        raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(env.workflow_common, 'run', fail)
    with pytest.raises(subprocess.CalledProcessError):
        env.uv(env_cfg, ['pip', 'compile', 'pyproject.toml'], tmp_path)
    assert len(calls) == 1
