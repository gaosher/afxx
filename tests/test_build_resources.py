from pathlib import Path
import pytest
from afxx import build_resources as b


@pytest.fixture
def proc(tmp_path, monkeypatch):
    root = tmp_path / 'proc'
    (root / 'self').mkdir(parents=True)
    (root / 'meminfo').write_text(f'MemAvailable: {160 * b.GIB // 1024} kB\n')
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


def test_host_affinity_and_memory_budget(proc):
    assert b.detect(proc)['jobs'] == 32
    (proc / 'meminfo').write_text(f'MemAvailable: {20 * b.GIB // 1024} kB')
    assert b.detect(proc)['jobs'] == 4


def test_v2_parent_quota_and_remaining_memory(proc, tmp_path):
    root, leaf = mount(proc, tmp_path)
    (leaf / 'cpu.max').write_text('max 100000')
    (root / 'cpu.max').write_text('750000 100000')
    (root / 'memory.max').write_text(str(40 * b.GIB))
    (root / 'memory.current').write_text(str(15 * b.GIB))
    result = b.detect(proc)
    assert result['jobs'] == 5 and result['cpu_limit'] == 7
    assert result['available_memory_bytes'] == 25 * b.GIB


def test_v1_cpu_and_memory_controllers(proc, tmp_path):
    _, cpu = mount(proc, tmp_path, 'cgroup', 'cpu')
    _, mem = mount(proc, tmp_path, 'cgroup', 'memory')
    (cpu / 'cpu.cfs_quota_us').write_text('250000')
    (cpu / 'cpu.cfs_period_us').write_text('100000')
    (mem / 'memory.limit_in_bytes').write_text(str(32 * b.GIB))
    (mem / 'memory.usage_in_bytes').write_text(str(2 * b.GIB))
    assert b.detect(proc)['jobs'] == 2


@pytest.mark.parametrize('member,mount_root', [('/', '/host/container'),
    ('/host/container/worker', '/host/container'), ('/../../host/container', '/')])
def test_cgroup_namespace_and_subtree_roots(proc, tmp_path, member, mount_root):
    root = tmp_path / 'cg'; root.mkdir()
    (proc / 'self/cgroup').write_text('0::' + member)
    (proc / 'self/mountinfo').write_text(f'1 0 0:1 {mount_root} {root} rw - cgroup2 cgroup rw')
    (root / 'cpu.max').write_text('100000 100000')
    assert b.detect(proc)['jobs'] == 1


@pytest.mark.parametrize('value,expected', [('', 8), ('MemAvailable: invalid kB', 8), ('MemAvailable: 0 kB', 1)])
def test_memory_probe_failure_falls_back_but_exhaustion_stays_limited(proc, value, expected):
    (proc / 'meminfo').write_text(value)
    assert b.detect(proc)['jobs'] == expected


def test_cgroup_budget_fallback_and_invalid_quota(proc, tmp_path):
    (proc / 'meminfo').unlink()
    root, _ = mount(proc, tmp_path)
    (root / 'memory.max').write_text(str(40 * b.GIB))
    (root / 'memory.current').write_text(str(10 * b.GIB))
    assert b.detect(proc)['jobs'] == 6
    (root / 'cpu.max').write_text('invalid')
    result = b.detect(proc)
    assert result['jobs'] == 8 and result['warnings']


def test_unlimited_cgroups_use_host_budget(proc, tmp_path):
    root, _ = mount(proc, tmp_path)
    (root / 'memory.max').write_text('max')
    (root / 'cpu.max').write_text('max 100000')
    assert b.detect(proc)['jobs'] == 32
