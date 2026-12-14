import io
import json
import sys
import subprocess

import pytest
import yaml

from afxx import cli, config, common, jobs
from afxx.environment import runtime


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def npu_list(monkeypatch):
    listing = ('账号\t环境名称\t状态\t环境 ID\tDevStage ID\n'
               'alice\tDevEnv_test\t异常\tenv-a\tstage-a\n'
               'bob\ttrain\t运行中\tenv-b\tstage-b\n'
               'bob\ttrain\t运行中\tenv-c\tstage-c\n')
    def run(argv, **kwargs):
        assert argv == ['npussh', 'list']
        return subprocess.CompletedProcess(argv, 0, listing, '')
    monkeypatch.setattr(common, 'run', run)


def test_multi_environment_default_shares_history(tmp_path, monkeypatch, npu_list):
    from afxx import run_groups
    output = tmp_path / 'config.yaml'
    monkeypatch.setenv('HOME', str(tmp_path))
    source = tmp_path / 'src'
    source.mkdir()
    answers = ['2,3', 'dev', 'dev', 'debug', 'missing', 'debug', 'n'] + [''] * 11
    monkeypatch.setattr(sys, 'stdin', Terminal('\n'.join(answers) + '\n'))
    config.write_template(source, output, interactive=True, afxx_root='/mnt/work', mlir=False)
    raw = config.read_config(output)
    assert 'connection' not in raw and raw['default_environment'] == 'debug'
    assert raw['environments'] == {'dev': {'account': 'bob', 'environment': 'env-b'},
                                   'debug': {'account': 'bob', 'environment': 'env-c'}}
    c = config.config(output)
    assert c == config.config(output, env_name='debug')
    assert config.config(output, 'platform')['local'] == config.config(output, 'history', env_name='debug')['local']
    jobs.check_login(c['connection'])
    workflow = run_groups.auto_workflow_id(c, 'deploy')
    history = config.config(output, 'history', env_name='debug')
    assert run_groups.history_config(history, workflow, 'deploy')['connection']['environment'] == 'env-c'
    with pytest.raises(common.WorkflowError):
        run_groups.history_config(config.config(output, 'history', env_name='dev'), workflow, 'deploy')


def test_select_all_and_default_alias(monkeypatch, npu_list):
    monkeypatch.setattr(sys, 'stdin', Terminal('\n\nsecond\nthird\n\n'))
    default, targets = config._choose_environments(None)
    assert default == 'DevEnv_test' and len(targets) == 3
    assert targets[default] == {'account': 'alice', 'environment': 'DevEnv_test'}


def test_list_failure_does_not_write_config(tmp_path, monkeypatch):
    monkeypatch.setattr(common, 'run', lambda *a, **kw: subprocess.CompletedProcess([], 1, '', '尚未登录'))
    output = tmp_path / 'config.yaml'
    with pytest.raises(common.WorkflowError, match='npussh login'):
        config.write_template(tmp_path, output, interactive=True)
    assert not output.exists()


@pytest.mark.parametrize('mlir', [True, False])
def test_terminal_init_fills_required_fields(tmp_path, monkeypatch, capsys, mlir, npu_list):
    output = tmp_path / 'config.yaml'
    answers = f'{tmp_path}\n1\n\n\n' + ('y\n/mnt/llvm\n/usr/bin/ld.lld-14\n' if mlir else 'n\n') + 'n\n' + '\n' * 11 + 'n\n'
    monkeypatch.setattr(sys, 'stdin', Terminal(answers))
    monkeypatch.setattr(sys, 'argv', ['afxx', 'config', 'init', '--output', str(output)])
    assert cli.cli() == 0
    streams = capsys.readouterr()
    assert json.loads(streams.out)['data']['ready'] is True
    assert 'NPU' in streams.err
    loaded = config.config(output)
    assert loaded['build']['enable_mlir'] is mlir
    assert loaded['connection']['environment'] == 'DevEnv_test'
    assert loaded['python_env']['triton_ascend'] == {'version': 'latest'}
    if not mlir:
        assert 'llvm_build_dir' not in yaml.safe_load(output.read_text())['build']
        assert loaded['build']['llvm_build_dir'] is None


def test_interactive_retries_invalid_input_and_eof_leaves_no_file(tmp_path, monkeypatch, npu_list):
    output = tmp_path / 'config.yaml'
    monkeypatch.setattr(sys, 'stdin', Terminal('4\n1,1\n1\nenv\nbad env\nDevEnv_ok\nrelative\n/mnt/work\nmaybe\nn\nn\n' + '\n' * 11))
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
        '--environment', 'DevEnv_ok', '--afxx-root', '/mnt/workflow', '--no-mlir',
        '--non-interactive', '--output', str(output)])
    assert cli.cli() == 0
    assert json.loads(capsys.readouterr().out)['data']['ready']
    assert not config.config(output)['build']['enable_mlir']
    assert config.config(output)['python_env']['triton_ascend'] == {'version': 'latest'}


def test_existing_config_checked_before_prompt(tmp_path, monkeypatch):
    output = tmp_path / 'config.yaml'; output.write_text('keep')
    monkeypatch.setattr(sys, 'stdin', Terminal(''))
    with pytest.raises(FileExistsError):
        config.write_template(None, output, interactive=True)
    assert output.read_text() == 'keep'


def test_no_mlir_config_init_keeps_toolchain_for_tests(tmp_path, monkeypatch, capsys):
    output = tmp_path / 'config.yaml'
    monkeypatch.setattr(sys, 'argv', ['afxx', 'config', 'init', '--source', str(tmp_path),
        '--environment', 'DevEnv_ok', '--afxx-root', '/mnt/workflow', '--no-mlir',
        '--llvm-build-dir', '/opt/llvm/build', '--lld-bin', '/usr/bin/ld.lld',
        '--non-interactive', '--output', str(output)])
    assert cli.cli() == 0
    assert json.loads(capsys.readouterr().out)['data']['ready']
    build = config.config(output)['build']
    assert not build['enable_mlir']
    assert (build['llvm_build_dir'], build['lld_bin']) == ('/opt/llvm/build', '/usr/bin/ld.lld')


def test_general_environment_ignores_mlir_build_setting(cfg, monkeypatch):
    cfg['build'].update(enable_mlir=True, llvm_build_dir=None, lld_bin=None)
    config.validate_config(cfg)
    monkeypatch.setattr(common, 'capture', lambda *a, **k: json.dumps({
        'LLVM_BUILD_DIR': '/old/llvm', 'LLD_BIN': '/old/lld'}))
    env = runtime.environment(cfg)
    assert 'LLVM_BUILD_DIR' not in env and 'LLD_BIN' not in env
    with pytest.raises(common.WorkflowError, match='build.llvm_build_dir and build.lld_bin'):
        config.require_mlir_toolchain(cfg)


def test_no_toolchain_config_is_ready_for_general_commands(tmp_path):
    output = tmp_path / 'config.yaml'
    result = config.write_template(tmp_path, output, environment='DevEnv_ok', afxx_root='/mnt/workflow', mlir=True)
    assert result['ready']
    loaded = config.config(output)
    assert loaded['build']['enable_mlir']
    assert loaded['build']['llvm_build_dir'] is None and loaded['build']['lld_bin'] is None


def test_mirror_prompt_accepts_custom_and_default(tmp_path, monkeypatch):
    output = tmp_path / 'config.yaml'
    monkeypatch.setattr(sys, 'stdin', Terminal('y\nhttps://mirror.example/pypi\n\n' + '\n' * 11))
    config.write_template(tmp_path, output, environment='test', afxx_root='/mnt/work',
                          mlir=False, interactive=True)
    settings = config.config(output)['python_env']
    assert settings['uv_download_mirror'] == 'https://mirror.example/pypi'
    assert settings['python_install_mirror'] is None


def test_config_init_offers_login_by_default(tmp_path, monkeypatch, capsys):
    from afxx import credentials
    monkeypatch.setattr(sys, 'stdin', Terminal('n\n' + '\n' * 12))
    monkeypatch.setattr(sys, 'argv', ['afxx', 'config', 'init', '--source', str(tmp_path),
        '--environment', 'test', '--afxx-root', '/mnt/work', '--no-mlir',
        '--output', str(tmp_path / 'config.yaml')])
    calls = []
    monkeypatch.setattr(credentials, 'login', lambda c, *, sync_remote=False: calls.append((c, sync_remote)) or {'state': 'ready'})
    assert cli.cli() == 0
    assert len(calls) == 1
    assert calls[0][1] is True
    assert calls[0][0]['connection']['environment'] == 'test'
    assert '是否提供平台 token？(y/n) [y]' in capsys.readouterr().err


def test_all_component_overrides(tmp_path, monkeypatch):
    output = tmp_path / 'custom.yaml'
    answers = ['n', '/mnt/gcc/bin', '2.9.0+cpu', '20261120', '0.12.0',
               'y', '3.2.0', '/mnt/custom/Ascend', '20261125', 'A3', 'y', 'my-agent']
    monkeypatch.setattr(sys, 'stdin', Terminal('\n'.join(answers) + '\n'))
    config.write_template(tmp_path, output, environment='test', afxx_root='/mnt/work', mlir=False, interactive=True)
    c = config.config(output)
    assert c['build']['gcc_bin_dir'] == '/mnt/gcc/bin'
    assert 'torch==2.9.0+cpu' in c['python_env']['stable_requirements']
    assert c['python_env']['torch_npu']['date'] == '20261120'
    assert c['python_env']['afx']['version'] == '0.12.0'
    assert c['python_env']['triton_ascend']['version'] == '3.2.0'
    assert yaml.safe_load(output.read_text())['cann']['install_root'] == '/mnt/custom/Ascend'
    assert c['runtime']['install_root'] == '/mnt/custom/Ascend'
    assert c['cann']['date'] == '20261125'
    assert c['cann']['ops'] == 'A3' and c['cann']['nnal'] is True
    assert c['platform']['agent_id'] == 'my-agent'
    assert c['platform']['url'] == 'https://autofuse.online'


def test_new_and_null_config_defaults_use_huawei(tmp_path):
    output = tmp_path / 'config.yaml'
    config.write_template(tmp_path, output, environment='test', afxx_root='/mnt/work', mlir=False)
    c = config.config(output)
    assert c['python_env']['index_url'] == config.package_source('python_index')
    assert c['python_env']['uv_download_mirror'] == config.package_source('uv_download_mirror')


def test_root_legacy_compatibility_and_conflict(tmp_path):
    output = tmp_path / 'config.yaml'
    config.write_template(tmp_path, output, environment='test', afxx_root='/mnt/custom', mlir=False)
    raw = yaml.safe_load(output.read_text())
    current = config.normalize_config(raw)
    legacy = dict(raw)
    legacy['workflow_root'] = legacy.pop('afxx_root')
    assert config.normalize_config(legacy) == current
    legacy['afxx_root'] = '/mnt/another'
    with pytest.raises(ValueError, match='not both'):
        config.normalize_config(legacy)


def test_displayed_defaults_and_saved_cann_path(tmp_path, monkeypatch, capsys):
    output = tmp_path / 'config.yaml'
    monkeypatch.setattr(sys, 'stdin', Terminal('y\n' + '\n' * 13))
    config.write_template(tmp_path, output, environment='test', afxx_root='/mnt/custom', mlir=False, interactive=True)
    text = capsys.readouterr().err
    assert 'uv wheel 镜像根地址（默认华为云） [https://repo.huaweicloud.com/repository/pypi]' in text
    assert 'CANN 安装根目录 [/mnt/custom/Ascend]' in text
    assert yaml.safe_load(output.read_text())['cann']['install_root'] == '/mnt/custom/Ascend'


def test_config_token_failure_preserves_config_and_retry(tmp_path, monkeypatch, capsys):
    from afxx import credentials
    output = tmp_path / 'config.yaml'
    monkeypatch.setattr(sys, 'stdin', Terminal('n\n' + '\n' * 12))
    monkeypatch.setattr(sys, 'argv', ['afxx', 'config', 'init', '--source', str(tmp_path),
        '--environment', 'test', '--afxx-root', '/mnt/work', '--no-mlir', '--output', str(output)])
    def fail(*args, **kwargs):
        raise common.WorkflowError('PLATFORM_UNAVAILABLE', '平台连接或响应异常')
    monkeypatch.setattr(credentials, 'login', fail)
    assert cli.cli() == 2
    result = json.loads(capsys.readouterr().out)
    assert output.is_file()
    assert result['data']['config'] == str(output)
    assert 'platform login --sync --config' in result['data']['auth']['retry_command']
    assert '配置文件已保存' in result['error']['message']


def test_interactive_can_disable_triton_ascend(tmp_path, monkeypatch):
    output = tmp_path / 'config.yaml'
    answers = ['n', '', '', '', '', 'n', '', '', '', '', '']
    monkeypatch.setattr(sys, 'stdin', Terminal('\n'.join(answers) + '\n'))
    config.write_template(tmp_path, output, environment='test', afxx_root='/mnt/work',
                          mlir=False, interactive=True)
    assert yaml.safe_load(output.read_text())['python_env']['triton_ascend'] is None
    assert config.config(output)['python_env']['triton_ascend'] is None
