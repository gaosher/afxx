"""Offline contract for npussh 0.2.6's multi-account listing."""
import json
import subprocess
import sys

import pytest
import yaml

from afxx import cli, common, config, jobs, run_groups


LISTING = ('账号\t环境名称\t状态\t环境 ID\tDevStage ID\n'
           'alice\ttrain\trunning\tenv-a\tstage-a\n'
           'bob\ttrain\trunning\tenv-b\tstage-b\n')


def test_account_config_and_frozen_destination(tmp_path, monkeypatch):
    path = tmp_path / 'target.yaml'
    monkeypatch.setattr(sys, 'argv', ['afxx', 'config', 'init', '--non-interactive', '--source', str(tmp_path),
        '--account', 'bob', '--environment', 'train', '--afxx-root', '/mnt/work', '--output', str(path)])
    cli.main()
    c = config.config(path)
    c['local']['state_dir'] = str(tmp_path / 'state')
    monkeypatch.setattr(common, 'run', lambda argv, **kw: subprocess.CompletedProcess(argv, 0, LISTING, ''))
    jobs.check_login(c['connection'])
    workflow = run_groups.auto_workflow_id(c, 'deploy')
    assert config.config(path)['connection'] == {'account': 'bob', 'environment': 'train'}
    c['connection'] = {'environment': 'env-a'}
    assert run_groups.history_config(c, workflow, 'deploy')['connection'] == {'environment': 'env-b'}


@pytest.mark.parametrize('selector', ['env-a', 'stage-a'])
def test_unique_selector_without_account(selector):
    connection = {'environment': selector}
    jobs.resolve_environment(connection, LISTING, '')
    assert connection == {'environment': 'env-a'}


@pytest.mark.parametrize('account,listing,errors,code', [
    (None, LISTING, '', 'NPUSSH_ENVIRONMENT_AMBIGUOUS'),
    ('missing', LISTING, '', 'NPUSSH_ENVIRONMENT_NOT_FOUND'),
    ('bob', LISTING.replace('env-a', 'env-b'), '', 'NPUSSH_ENVIRONMENT_AMBIGUOUS'),
    ('bob', LISTING, '账号 alice 的环境列表读取失败：secret', 'NPUSSH_LIST_INCOMPLETE'),
    ('bob', '旧版列表', '', 'NPUSSH_ACCOUNT_UNAVAILABLE'),
])
def test_no_fallback_or_account_disclosure(account, listing, errors, code):
    connection = {'environment': 'train', 'account': account}
    with pytest.raises(common.WorkflowError) as exc:
        jobs.resolve_environment(connection, listing, errors)
    assert exc.value.code == code
    assert 'alice' not in str(exc.value) and 'secret' not in str(exc.value)
    assert connection['environment'] == 'train'


@pytest.fixture
def shared_config(tmp_path, monkeypatch):
    path = tmp_path / 'config.yaml'
    monkeypatch.setattr(config, 'default_config_path', lambda: str(path))
    path.write_text(yaml.safe_dump({
        'local': {'source_dir': str(tmp_path), 'state_dir': str(tmp_path.parent / (tmp_path.name + '-state'))},
        'connection': {'environment': 'original', 'account': 'default'},
        'afxx_root': '/mnt/work', 'python_env': {},
        'environments': {'one': {'account': 'alice', 'environment': 'train'},
                         'two': {'environment': 'env-b', 'afxx_root': '/mnt/other'}},
    }))
    return path


def test_named_update(shared_config, monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['afxx', 'two', 'env', 'update', '--afx', 'latest', '--dry-run'])
    monkeypatch.setattr(jobs, 'local_preflight', lambda *a: None)
    assert cli.cli() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['command'] == 'env'
    assert '/environments/two/' in payload['data']['local']
    c = config.config(shared_config, env_name='two')
    assert c['connection'] == {'environment': 'env-b'} and 'environments' not in c
    assert c['remote']['state_dir'] == '/mnt/other/workflow-state'
    assert config.config(shared_config)['connection']['environment'] == 'original'


def test_named_history(shared_config, monkeypatch):
    monkeypatch.setattr(jobs, 'submit', lambda *a: {'state': 'queued'})
    for name in ('one', 'two'):
        c = config.config(shared_config, env_name=name)
        jobs.resolve_environment(c['connection'], LISTING, '')
        assert run_groups.submit(c, {}, 'F001', kind='deploy')['run'] == 1
    raw = yaml.safe_load(shared_config.read_text())
    del raw['environments']
    shared_config.write_text(yaml.safe_dump(raw))
    for name, target in [('one', 'env-a'), ('two', 'env-b')]:
        history = config.config(shared_config, 'history', env_name=name)
        assert run_groups.history_config(history, 'F001', 'deploy')['connection']['environment'] == target


@pytest.mark.parametrize('name', ['missing', '../other', 'env', '--config'])
def test_bad_alias_never_uses_default(shared_config, name):
    with pytest.raises(ValueError):
        config.config(shared_config, env_name=name)
