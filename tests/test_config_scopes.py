"""Platform access and historical task reads do not require today's build setup."""
from copy import deepcopy
import sys
import pytest
from afxx import cli, common, config, jobs, deploy_runs, replay_runs, run_groups
from afxx.afx import platform


def platform_file(tmp_path):
    path = tmp_path / 'config.yaml'
    common.write(path, {'platform': {'url': 'https://example.test', 'agent_id': 'agent'},
                        'build': {'lld_bin': None}, 'python_env': {'torch_version': 'invalid'},
                        'connection': {'environment': None}, 'local': {'state_dir': str(tmp_path / 'state')}})
    return path


def test_platform_scope_ignores_environment(tmp_path):
    c = config.config(platform_file(tmp_path), 'platform')
    assert set(c) == {'platform', 'local'}
    assert c['platform']['token_file'].endswith('/.config/afxx/auth/afx.token')
    assert 'remote_token_file' not in c['platform']
    with pytest.raises((ValueError, TypeError)):
        config.config(platform_file(tmp_path))


@pytest.mark.parametrize('command', [
    ['platform', 'me'], ['issue', 'detail', '--issue-id', 'MF2768'],
    ['case', 'spec', '--case-key', 'F0SQR0HF7D3QEYXA8AE8QFGMQ8N'], ['retest', 'list'],
])
def test_platform_cli_without_npu_config(tmp_path, monkeypatch, command):
    path = platform_file(tmp_path)
    monkeypatch.setattr(sys, 'argv', ['afxx', *command, '--config', str(path)])
    monkeypatch.setattr(jobs, 'local_preflight', lambda *a: pytest.fail('must not contact NPU'))
    responses = {'platform':{'user_id':'user', 'role':'developer'},
                 'issue':{'issue_id':'MF2768'}, 'case':{}, 'retest':[]}
    monkeypatch.setattr(platform, 'call', lambda *a, **kw: responses[command[0]])
    cli.main()


def test_platform_claim_minimal_config(tmp_path, monkeypatch):
    path = platform_file(tmp_path)
    monkeypatch.setattr(sys, 'argv', ['afxx', 'issue', 'claim', '--issue-id', 'MF2768', '--config', str(path)])
    monkeypatch.setattr(platform, 'call', lambda *a, **kw: {
        'issue_id':'MF2768', 'lease_id':'lease', 'lease_expires_at':2000000000000, 'repro':{}})
    assert cli.main()['id'] == 'MF2768'


def test_platform_requires_valid_connection(tmp_path):
    path = tmp_path / 'config.yaml'
    common.write(path, {'platform': {'url':'http://unsafe', 'agent_id':'agent'}})
    with pytest.raises(ValueError, match='HTTPS'):
        config.config(path, 'platform')


def test_history_without_current_config(tmp_path, monkeypatch, cfg):
    monkeypatch.setattr(config.Path, 'home', lambda: tmp_path)
    cfg['local']['state_dir'] = str(tmp_path / '.local/state/afxx')
    common.write(common.local_job(cfg, 'ENV-INIT-test') / 'config.yaml', cfg)
    monkeypatch.setattr(sys, 'argv', ['afxx', 'env', 'status', '--job-id', 'ENV-INIT-test'])
    monkeypatch.setattr(jobs, 'local_preflight', lambda *a: None)
    seen=[]
    monkeypatch.setattr(jobs, 'query_status', lambda c,*a,**kw: seen.append(c) or {'state':'running'})
    assert cli.main()['state'] == 'running'
    assert seen[0]['connection'] == cfg['connection']


def test_missing_history_does_not_fall_back_to_current_target(tmp_path, monkeypatch):
    path = platform_file(tmp_path)
    monkeypatch.setattr(sys, 'argv', ['afxx', 'env', 'status', '--job-id', 'ENV-INIT-missing', '--config', str(path)])
    monkeypatch.setattr(jobs, 'local_preflight', lambda *a: None)
    monkeypatch.setattr(jobs, 'remote', lambda *a: pytest.fail('no current target fallback'))
    with pytest.raises(common.WorkflowError) as caught:
        cli.main()
    assert caught.value.code == 'JOB_NOT_FOUND'


@pytest.mark.parametrize('kind', ['deploy', 'replay'])
def test_group_query_keeps_original_target_and_submission_conflicts(cfg, monkeypatch, kind):
    monkeypatch.setattr(jobs, 'submit', lambda *a: {'state':'queued'})
    run_groups.submit(cfg, {'command':kind}, 'F001', kind=kind)
    old = deepcopy(cfg)
    cfg['connection']['environment'] = 'new-environment'
    cfg['remote']['state_dir'] = '/new/state'
    seen=[]
    monkeypatch.setattr(jobs, 'query_job', lambda c,*a: seen.append(c) or {'state':'running'})
    module = deploy_runs if kind == 'deploy' else replay_runs
    query = module.status
    assert query(cfg, 'F001')['state'] == 'running'
    assert seen[0]['connection'] == old['connection']
    assert seen[0]['remote']['state_dir'] == old['remote']['state_dir']
    with pytest.raises(common.WorkflowError) as caught:
        run_groups.submit(cfg, {'command':kind}, 'F001', kind=kind)
    assert caught.value.code == 'CONFIG_CONFLICT'


@pytest.mark.parametrize('query', ['query_job', 'query_status', 'query_evidence'])
def test_query_uses_frozen_config_without_revalidating_old_schema(cfg, monkeypatch, query):
    old = deepcopy(cfg)
    old['build'] = {'obsolete_option':32}
    common.write(common.local_job(cfg, 'run-test') / 'config.yaml', old)
    cfg['connection']['environment'] = 'new-environment'
    cfg['remote']['state_dir'] = '/new/state'
    seen=[]
    def remote(c, args):
        seen.append((c,args))
        return {'state':'success', 'evidence':{}}
    monkeypatch.setattr(jobs, 'remote', remote)
    getattr(jobs, query)(cfg, 'run-test', *(['list'] if query == 'query_evidence' else []))
    assert seen[0][0]['connection'] == old['connection']
    assert str(common.remote_job(old,'run-test')) in seen[0][1]
