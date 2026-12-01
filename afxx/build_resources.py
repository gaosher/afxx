"""Choose build parallelism from the executing host and its cgroup limits."""
import os
from pathlib import Path
import re

GIB = 1024 ** 3
MEMORY_PER_JOB = 4 * GIB


def read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def cgroups(proc):
    """Resolve v1/v2 memberships and visible ancestors, including namespace roots."""
    memberships = {}
    for line in read(proc / "self/cgroup").splitlines():
        parts = line.split(":", 2)
        if len(parts) == 3:
            for controller in parts[1].split(","):
                memberships[controller] = parts[2]
    for line in read(proc / "self/mountinfo").splitlines():
        before, separator, after = line.partition(" - ")
        fields, tail = before.split(), after.split()
        if not separator or len(fields) < 5 or len(tail) < 3:
            continue
        kind = tail[0]
        if kind not in ("cgroup", "cgroup2"):
            continue
        controllers = [""] if kind == "cgroup2" else [c for c in ("cpu", "memory") if c in tail[2].split(",")]
        unescape = lambda s: re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), s)
        mount, mount_root = Path(unescape(fields[4])), Path(unescape(fields[3]))
        for controller in controllers:
            if controller not in memberships:
                continue
            member = Path(memberships[controller])
            if ".." in member.parts:
                relative = Path(".")  # Namespace may hide the host-side membership.
            elif member.is_relative_to(mount_root):
                relative = member.relative_to(mount_root)
            else:
                relative = member.relative_to("/")
            current = mount / relative
            while True:
                yield kind, controller, current
                if current == mount:
                    break
                current = current.parent


def detect(proc=Path("/proc")):
    proc = Path(proc)
    warnings = []
    cpu = os.cpu_count() or 1
    try:
        cpu = min(cpu, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        pass
    cpu = max(1, cpu)
    available = None
    for line in read(proc / "meminfo").splitlines():
        if line.startswith("MemAvailable:"):
            try:
                available = max(0, int(line.split()[1]) * 1024)
            except (ValueError, IndexError):
                warnings.append("invalid MemAvailable")
    quota_limits, memory_limits = [], []
    for kind, controller, path in cgroups(proc):
        try:
            if kind == "cgroup2":
                quota = read(path / "cpu.max").split()
                if quota and quota[0] != "max":
                    quota_limits.append(max(1, int(quota[0]) // int(quota[1])))
                limit, usage = read(path / "memory.max"), read(path / "memory.current")
            elif controller == "cpu":
                quota = read(path / "cpu.cfs_quota_us")
                if quota and int(quota) > 0:
                    quota_limits.append(max(1, int(quota) // int(read(path / "cpu.cfs_period_us"))))
                continue
            else:
                limit, usage = read(path / "memory.limit_in_bytes"), read(path / "memory.usage_in_bytes")
            if limit and limit != "max":
                memory_limits.append(max(0, int(limit) - int(usage)))
        except (ValueError, IndexError, ZeroDivisionError):
            warnings.append("unreadable cgroup budget: " + str(path))
    if quota_limits:
        cpu = min(cpu, *quota_limits)
    if memory_limits:
        available = min([available] + memory_limits) if available is not None else min(memory_limits)
    if available is None:
        warnings.append("available memory unknown; use 8 build jobs")
    memory_jobs = max(1, available * 4 // 5 // MEMORY_PER_JOB) if available is not None else 1
    jobs = 8 if warnings else min(cpu, memory_jobs)
    return {"jobs": jobs, "cpu_limit": cpu, "available_memory_bytes": available,
            "memory_per_job_bytes": MEMORY_PER_JOB, "memory_budget_percent": 80,
            "warnings": warnings}
