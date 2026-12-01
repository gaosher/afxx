from pathlib import Path
import pytest
from afxx import build_resources as b


@pytest.fixture
def proc(tmp_path, monkeypatch):
    root = tmp_path / 'proc'
    (root / 'self').mkdir(parents=True)
    monkeypatch.setattr(b.os, 'cpu_count', lambda: 64)
    monkeypatch.setattr(b.os, 'sched_getaffinity', lambda _: set(range(32)), raising=False)
    return root


def mount(proc, tmp_path, kind='cgroup2', controller='', member='/team/worker', mount_root='/'):
    root = tmp_path / ('cgroup-' + (controller or 'v2'))
    root.mkdir(exist_ok=True)
    with (proc / 'self/cgroup').open('a') as f:
        f.write(f'0:{controller}:{member}\n')
    with (proc / 'self/mountinfo').open('a') as f:
        f.write(f'1 0 0:1 {mount_root} {root} rw - {kind} cgroup rw,{controller}\n')
    leaf = root / member.removeprefix(mount_root).lstrip('/')
    leaf.mkdir(parents=True, exist_ok=True)
    return root, leaf


@pytest.mark.parametrize('host,affinity,expected', [(64,64,32), (64,12,12), (8,32,8), (1,1,1)])
def test_host_affinity_and_cap(proc, monkeypatch, host, affinity, expected):
    monkeypatch.setattr(b.os, 'cpu_count', lambda: host)
    monkeypatch.setattr(b.os, 'sched_getaffinity', lambda _: set(range(affinity)))
    assert b.detect(proc)['jobs'] == expected


def test_v2_parent_quota(proc, tmp_path):
    root, leaf = mount(proc, tmp_path)
    (leaf / 'cpu.max').write_text('max 100000')
    (root / 'cpu.max').write_text('750000 100000')
    result = b.detect(proc)
    assert result['jobs'] == 7 and result['cpu_limit'] == 7


def test_v1_cpu_quota(proc, tmp_path):
    _, cpu = mount(proc, tmp_path, 'cgroup', 'cpu')
    (cpu / 'cpu.cfs_quota_us').write_text('250000')
    (cpu / 'cpu.cfs_period_us').write_text('100000')
    assert b.detect(proc)['jobs'] == 2


@pytest.mark.parametrize('member,mount_root', [('/', '/host/container'),
    ('/host/container/worker', '/host/container'), ('/../../host/container', '/')])
def test_cgroup_namespace_and_subtree_roots(proc, tmp_path, member, mount_root):
    root = tmp_path / 'cg'; root.mkdir()
    (proc / 'self/cgroup').write_text('0::' + member)
    (proc / 'self/mountinfo').write_text(f'1 0 0:1 {mount_root} {root} rw - cgroup2 cgroup rw')
    (root / 'cpu.max').write_text('100000 100000')
    assert b.detect(proc)['jobs'] == 1


@pytest.mark.parametrize('value', ['', 'MemAvailable: invalid kB', 'MemAvailable: 0 kB'])
def test_memory_does_not_limit_jobs(proc, tmp_path, value):
    (proc / 'meminfo').write_text(value)
    root, _ = mount(proc, tmp_path)
    (root / 'memory.max').write_text('1024')
    (root / 'memory.current').write_text('1024')
    result = b.detect(proc)
    assert result['jobs'] == 32 and not result['warnings']


@pytest.mark.parametrize('quota', ['invalid', '100000 0', '0 100000', '-1 100000'])
def test_invalid_cpu_quota_falls_back(proc, tmp_path, quota):
    root, _ = mount(proc, tmp_path)
    (root / 'cpu.max').write_text(quota)
    result = b.detect(proc)
    assert result['jobs'] == 8 and result['warnings']


def test_cpu_count_failure_falls_back(proc, monkeypatch):
    monkeypatch.setattr(b.os, 'cpu_count', lambda: None)
    assert b.detect(proc)['jobs'] == 8


def test_affinity_failure_falls_back(proc, monkeypatch):
    def fail(_):
        raise OSError('unavailable')
    monkeypatch.setattr(b.os, 'sched_getaffinity', fail)
    assert b.detect(proc)['jobs'] == 8


def test_unlimited_cgroups_use_cpu_cap(proc, tmp_path):
    root, _ = mount(proc, tmp_path)
    (root / 'cpu.max').write_text('max 100000')
    assert b.detect(proc)['jobs'] == 32
