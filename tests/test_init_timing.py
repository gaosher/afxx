import pytest

from afxx import common, jobs
from afxx.environment import bootstrap


def test_phase_timing_uses_elapsed_time(tmp_path, monkeypatch, capsys):
    ticks = iter([10, 12, 20, 35])
    monkeypatch.setattr(common.time, 'monotonic', lambda: next(ticks))
    common.task_timing(tmp_path, start=True)
    common.phase(tmp_path, 'python_bootstrap')
    common.phase(tmp_path, 'package_install')
    common.task_timing(tmp_path, finish=True)
    record = common.read(tmp_path / 'timing.json')
    assert record['total_seconds'] == 25
    assert record['phases'] == [
        {'phase': 'python_bootstrap', 'seconds': 8},
        {'phase': 'package_install', 'seconds': 15},
    ]
    assert '总耗时: 25.0 秒' in capsys.readouterr().out


@pytest.mark.parametrize('failure', [None, 'bootstrap', 'installer'])
def test_worker_always_summarizes_init(cfg, tmp_path, monkeypatch, capsys, failure):
    job = tmp_path / 'job'
    common.write(job / 'config.yaml', cfg)
    common.write(job / 'request.json', {'command': 'init'})
    monkeypatch.setattr(jobs.workflow_config, 'validate_config', lambda c: c)
    def prepare(*args):
        if failure == 'bootstrap':
            raise RuntimeError('bootstrap failed')
        return '/python'
    def run(*args, **kwargs):
        common.phase(job, 'package_install')
        if failure == 'installer':
            raise RuntimeError('install failed')
    monkeypatch.setattr(bootstrap, 'prepare', prepare)
    monkeypatch.setattr(common, 'run', run)
    assert jobs.worker(job) == (1 if failure else 0)
    record = common.read(job / 'timing.json')
    assert record['finished']
    assert record['total_seconds'] >= 0
    assert 'python_bootstrap' in [r['phase'] for r in record['phases']]
    assert capsys.readouterr().out.count('耗时摘要') == 1


def test_other_tasks_do_not_create_timing(tmp_path):
    common.phase(tmp_path, 'build')
    assert not (tmp_path / 'timing.json').exists()


@pytest.mark.parametrize('failure', [False, True])
def test_deploy_worker_logs_elapsed_time(cfg, tmp_path, monkeypatch, capsys, failure):
    job = tmp_path / 'deploy'
    common.write(job / 'config.yaml', cfg)
    common.write(job / 'request.json', {'command': 'deploy'})
    monkeypatch.setattr(jobs.workflow_config, 'validate_config', lambda c: c)
    def deploy(*args):
        common.phase(job, 'build')
        if failure:
            raise RuntimeError('build failed')
    monkeypatch.setattr(jobs.workflow_execution, 'deploy', deploy)
    assert jobs.worker(job) == int(failure)
    record = common.read(job / 'timing.json')
    assert record['task'] == 'deploy' and record['finished']
    assert '[deploy] 总耗时:' in capsys.readouterr().out
