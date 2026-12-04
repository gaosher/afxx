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
