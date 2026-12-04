import sys
import pytest
from afxx import cli, common, config
from afxx.afx.fuzz_replay import validate_options


@pytest.mark.parametrize('flag', ['--upload'])
def test_upload_switches_removed(monkeypatch, capsys, flag):
    monkeypatch.setattr(sys, 'argv', ['afxx', 'replay', '--seed', 'seed', flag])
    assert cli.cli() == 2
    assert 'INVALID_ARGUMENT' in capsys.readouterr().out


def test_upload_configuration_removed(cfg):
    cfg['upload'] = {'enabled': False}
    with pytest.raises((ValueError, common.WorkflowError)):
        config.normalize_config(cfg)


@pytest.mark.parametrize('value', [False, True, None])
def test_upload_request_override_rejected(cfg, value):
    with pytest.raises(common.WorkflowError):
        validate_options(cfg, {'upload': value})


def test_no_upload_uses_private_database_without_platform(cfg, tmp_path, monkeypatch):
    import types
    from afxx.afx import fuzz_replay as m, managed_client
    job = tmp_path / 'workflow-state' / 'F001' / 'replay' / 'run-2'
    job.mkdir(parents=True)
    paths = types.ModuleType('autofusex.client.paths')
    paths.data_home = lambda: tmp_path
    paths.results_database = lambda home: pytest.fail('must not use shared results')
    monkeypatch.setitem(sys.modules, paths.__name__, paths)
    monkeypatch.setattr(managed_client, 'selected_client', lambda: {'home': str(tmp_path)})
    monkeypatch.setattr(m, 'public', lambda *a: pytest.fail('must not inspect upload sessions'))
    monkeypatch.setattr(m.config, 'platform_settings', lambda *a: pytest.fail('must not require platform'))
    monkeypatch.setattr(m, 'upload_results', lambda *a: pytest.fail('must not upload'))
    monkeypatch.setattr(common, 'capture', lambda *a: '[["123",1]]')
    cfg['replay'].update(results_dir=str(tmp_path / 'results'), dump=False)
    common.write(job / 'config.yaml', cfg)
    common.write(job / 'request.json', {'seeds': ['seed'], 'backends': ['cpu'], 'no_upload': True})
    def invoke(argv, timeout, log):
        assert '--save' in argv
        assert '--no-upload' in argv and '--standalone' in argv
        database = argv[argv.index('--database') + 1]
        assert database == str(job / 'results.sqlite')
        return 0, [{'debug_directories': [str(tmp_path / 'debug' / 'batch')]}, {'attempts': [{'attempt_id': 'one'}]}]
    monkeypatch.setattr(m, 'invoke', invoke)
    def read(database, identity):
        assert database == job / 'results.sqlite'
        return {'id': identity, 'seed': '123', 'backend': 'cpu', 'status': 'ok',
                'shape_results': [{'shape_index': 0}]}
    monkeypatch.setattr(m, 'read_attempt', read)
    m.execute(job)
    result = common.read(job / 'result.json')
    assert result['debug_directories'] == [str(tmp_path / 'debug' / 'batch')]
    assert result['results_dir'] == str(job)
    assert result['references'][0]['database'] == str(job / 'results.sqlite')
    assert not (tmp_path / 'results').exists()
    assert result['batch']['complete']
    assert result['upload']['enabled'] is False
    assert result['upload']['state'] == 'disabled'


def test_cli_preserves_no_upload_request(cfg, tmp_path, monkeypatch):
    import yaml
    from afxx import replay_runs
    path = tmp_path / 'config.yaml'
    path.write_text(yaml.safe_dump(cfg))
    seen = []
    monkeypatch.setattr(replay_runs, 'submit', lambda c, request, *args: seen.append(request) or {})
    monkeypatch.setattr(sys, 'argv', ['afxx', 'replay', '--config', str(path), '--seed', 'seed', '--no-upload'])
    cli.main()
    assert seen[0]['no_upload'] is True
