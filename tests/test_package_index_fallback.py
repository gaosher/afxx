"""Exercise version-level fallback with real uv and local, offline indexes."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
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


@pytest.mark.parametrize('configured', [False, True])
@pytest.mark.parametrize('requirement,expected', [('probe-package==2.0','2.0'), ('probe-package>=1.0','1.0')])
def test_real_uv_prefers_primary_and_falls_back_by_version(env_cfg, tmp_path, monkeypatch, configured, requirement, expected):
    uv = shutil.which('uv')
    if not uv:
        pytest.skip('uv executable needed for offline index contract')
    for index, version in [('primary','1.0'), ('fallback','2.0')]:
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
    output = tmp_path/'requirements.txt'
    env.uv(env_cfg, ['pip','compile',str(project),'--python',sys.executable,'--output-file',str(output)], tmp_path)
    assert f'probe-package=={expected}' in output.read_text()
    if configured:
        # A dedicated source binding must not escape to the official fallback.
        project.write_text('[project]\nname="test-env"\nversion="0"\ndependencies=["probe-package==2.0"]\n'
                           '[tool.uv.sources]\nprobe-package={index="dedicated"}\n')
        with (tmp_path/'uv.toml').open('a') as stream:
            stream.write('[[index]]\nname="dedicated"\nexplicit=true\nurl='+json.dumps(primary)+'\n')
        with pytest.raises(subprocess.CalledProcessError):
            env.uv(env_cfg, ['pip','compile',str(project),'--python',sys.executable], tmp_path)
