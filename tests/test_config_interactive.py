import io
import json
import sys

import pytest
import yaml

from afxx import cli, config, common
from afxx.environment import runtime


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.mark.parametrize('mlir', [True, False])
def test_terminal_init_fills_required_fields(tmp_path, monkeypatch, capsys, mlir):
    output = tmp_path / 'config.yaml'
    answers = f'{tmp_path}\nDevEnv_test\n\n' + ('y\n/mnt/llvm\n/usr/bin/ld.lld-14\n' if mlir else 'n\n')
    monkeypatch.setattr(sys, 'stdin', Terminal(answers))
    monkeypatch.setattr(sys, 'argv', ['afxx', 'config', 'init', '--output', str(output)])
    assert cli.cli() == 0
    streams = capsys.readouterr()
    assert json.loads(streams.out)['data']['ready'] is True
    assert 'NPU' in streams.err
    loaded = config.config(output)
    assert loaded['build']['enable_mlir'] is mlir
    assert loaded['connection']['environment'] == 'DevEnv_test'
    if not mlir:
        assert 'llvm_build_dir' not in yaml.safe_load(output.read_text())['build']
        assert loaded['build']['llvm_build_dir'] is None


def test_interactive_retries_invalid_input_and_eof_leaves_no_file(tmp_path, monkeypatch):
    output = tmp_path / 'config.yaml'
    monkeypatch.setattr(sys, 'stdin', Terminal('bad env\nDevEnv_ok\nrelative\n/mnt/work\nmaybe\nn\n'))
    result = config.write_template(tmp_path, output, interactive=True)
    assert result['ready']
    monkeypatch.setattr(sys, 'stdin', Terminal(''))
    with pytest.raises(ValueError, match='输入已结束'):
        config.write_template(None, tmp_path / 'missing.yaml', interactive=True)
    assert not (tmp_path / 'missing.yaml').exists()


def test_noninteractive_complete_config_does_not_prompt(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, 'stdin', Terminal(''))
    output = tmp_path / 'config.yaml'
    monkeypatch.setattr(sys, 'argv', ['afxx', 'config', 'init', '--source', str(tmp_path),
        '--environment', 'DevEnv_ok', '--workflow-root', '/mnt/workflow', '--no-mlir',
        '--non-interactive', '--output', str(output)])
    assert cli.cli() == 0
    assert json.loads(capsys.readouterr().out)['data']['ready']
    assert not config.config(output)['build']['enable_mlir']


def test_existing_config_checked_before_prompt_and_no_mlir_conflict(tmp_path, monkeypatch):
    output = tmp_path / 'config.yaml'; output.write_text('keep')
    monkeypatch.setattr(sys, 'stdin', Terminal(''))
    with pytest.raises(FileExistsError):
        config.write_template(None, output, interactive=True)
    assert output.read_text() == 'keep'
    with pytest.raises(ValueError, match='不能同时'):
        config.write_template(tmp_path, tmp_path/'other.yaml', mlir=False, lld_bin='/usr/bin/lld')
    assert not (tmp_path/'other.yaml').exists()


def test_disabled_mlir_clears_inherited_toolchain(cfg, monkeypatch):
    cfg['build'] = {'enable_mlir': False, 'llvm_build_dir': None, 'lld_bin': None, 'jobs': None, 'gcc_bin_dir': None}
    config.validate_config(cfg)
    monkeypatch.setattr(common, 'capture', lambda *a, **k: json.dumps({
        'LLVM_BUILD_DIR': '/old/llvm', 'LLD_BIN': '/old/lld'}))
    env = runtime.environment(cfg)
    assert 'LLVM_BUILD_DIR' not in env and 'LLD_BIN' not in env
    cfg['build']['enable_mlir'] = True
    with pytest.raises(ValueError):
        config.validate_config(cfg)
