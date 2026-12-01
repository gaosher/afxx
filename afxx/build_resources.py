"""Choose build parallelism from effective CPUs, capped at 32."""
import os
from pathlib import Path
import re

MAX_JOBS = 32
FALLBACK_JOBS = 8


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
        controllers = [""] if kind == "cgroup2" else [c for c in ("cpu",) if c in tail[2].split(",")]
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
    cpu = os.cpu_count()
    if not isinstance(cpu, int) or cpu < 1:
        warnings.append("CPU count unavailable")
        cpu = None
    try:
        affinity = len(os.sched_getaffinity(0))
        if affinity < 1:
            raise ValueError("empty CPU affinity")
        cpu = min(cpu, affinity) if cpu is not None else affinity
    except AttributeError:
        pass  # Not available on every host; use the host count and quota.
    except (OSError, ValueError) as error:
        warnings.append("CPU affinity unavailable: " + str(error))
    quota_limits = []
    for kind, controller, path in cgroups(proc):
        try:
            if kind == "cgroup2":
                quota = read(path / "cpu.max").split()
                if not quota or quota[0] == "max":
                    continue
                limit, period = map(int, quota)
            else:
                quota = read(path / "cpu.cfs_quota_us")
                if not quota or int(quota) == -1:
                    continue
                limit = int(quota)
                period = int(read(path / "cpu.cfs_period_us"))
            if limit <= 0 or period <= 0:
                raise ValueError("invalid CPU quota")
            quota_limits.append(max(1, limit // period))
        except (ValueError, IndexError):
            warnings.append("unreadable CPU quota: " + str(path))
    if quota_limits:
        cpu = min([cpu] + quota_limits) if cpu is not None else min(quota_limits)
    jobs = FALLBACK_JOBS if warnings else min(cpu, MAX_JOBS)
    return {"jobs": jobs, "cpu_limit": cpu, "warnings": warnings}
