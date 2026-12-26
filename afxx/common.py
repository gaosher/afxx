#!/usr/bin/env python3
"""Shared errors, filesystem operations, locking and subprocess helpers."""

from datetime import datetime, timezone
import contextlib
import hashlib
import json
import os
import fnmatch
import re
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid


# Safe single directory component; exclude shared state namespaces.
ISSUE_ID_PATTERN = r"^[A-Z]{1,8}[0-9]{1,9}$"
JOB_ID_PATTERN = r"^(?!\.{1,2}$)(?!(?:runtimes|requests|issues|verification|deploy-groups|replay-groups|test-groups|mcp-operations)$)[A-Za-z0-9_.-]{1,128}$"


def runtime_command(python, module, *arguments):
    """Use this immutable runtime in child interpreters, preserving their CANN environment."""
    return [python, "-c",
            "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); "
            "module=sys.argv.pop(1); runpy.run_module(module,run_name='__main__')",
            str(Path(__file__).resolve().parent.parent), module, *arguments]


def timestamp_id():
    """UTC wall-clock timestamp with microseconds, safe in paths and request IDs."""
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def validate_job_id(value):
    require_code(isinstance(value, str) and re.fullmatch(JOB_ID_PATTERN, value),
                 "INVALID_ARGUMENT", "job/request ID must be 1–128 letters, digits, _, . or -; '.', '..' and state directory names are reserved")
    return value


def grouped_path(request, execution):
    """Shared task layout; allocation remains protected by the local group lock."""
    kind = request.get("command")
    if kind == "update" and execution.startswith("ENV-UPDATE-"):
        return "ENV-UPDATE/" + validate_job_id(execution.removeprefix("ENV-UPDATE-"))
    if kind not in ("deploy", "replay", "test") or "run" not in request:
        return validate_job_id(execution)
    group = validate_job_id(request.get("workflow_id", request.get("request_id")))
    run = request["run"]
    require_code(type(run) is int and run > 0, "INVALID_ARGUMENT", "run must be a positive integer")
    return f"{group}/{kind}/run-{run}"


def remote_workspace(c):
    """Preserve the explicit root; old frozen configs only retain state_dir."""
    value = c['remote'].get('workspace', str(Path(c['remote']['state_dir']).parent))
    require_code(isinstance(value, str) and value.startswith('/') and '\x00' not in value
                 and '..' not in Path(value).parts and len(Path(value).parts) > 1,
                 'INVALID_ARGUMENT', 'invalid remote workspace')
    return Path(value)


def task_directory(c, execution, location):
    validate_job_id(execution)
    record = Path(c["local"]["state_dir"]) / "requests" / (digest(execution) + ".json")
    # Records created before grouped local paths retain their flat directory.
    field = "local_relative" if location == "local" else "remote_relative"
    saved = read(record) if record.exists() else {}
    relative = saved.get(field, execution)
    require_code(isinstance(relative, str), "INVALID_ARGUMENT", "invalid task path")
    parts = Path(relative).parts
    require_code(bool(parts) and not Path(relative).is_absolute()
                 and all(part not in (".", "..") for part in parts),
                 "INVALID_ARGUMENT", "invalid task path")
    base = saved.get("remote_base", "state_dir") if location == "remote" else "state_dir"
    require_code(base in ("state_dir", "workspace"), "INVALID_ARGUMENT", "invalid task base")
    root = remote_workspace(c) if base == "workspace" else Path(c[location][base])
    return root / relative


def local_job(c, execution):
    return task_directory(c, execution, "local")


def remote_job(c, execution):
    return task_directory(c, execution, "remote")


def execution_id(job):
    request = job / "request.json"
    return read(request).get("execution_id", job.name) if request.exists() else job.name


PROTECTED = {
    ".git",
    ".agents",
    ".codex",
    ".claude",
    ".aws",
    ".ssh",
    ".idea",
    ".vscode",
    ".venv",
    "venv",
    "build",
    "build_out",
    "output",
    "dist",
    "__pycache__",
    ".pytest_cache",
    ".artifacts",
    ".deps",
    "open_source",
    ".af-workflow",
}


SOURCE_EXCLUDES = tuple(sorted(PROTECTED)) + (".env*", "*.pem", "*.key", "*.egg-info")


class WorkflowError(ValueError):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.data = data


def require_code(condition, code, message):
    if not condition:
        raise WorkflowError(code, message)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, "duplicate JSON key: " + key)
        result[key] = value
    return result


def read(path):
    return json.loads(Path(path).read_text(), object_pairs_hook=pairs)


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
    temporary.replace(path)


def update_record(path, **fields):
    """Atomically checkpoint fields without discarding earlier stage evidence."""
    path = Path(path)
    value = read(path) if path.exists() else {}
    value.update(fields)
    write(path, value)
    return value


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def inside(path, parent):
    return path == parent or parent in path.parents


def relative(value):
    require(
        isinstance(value, str) and value and "\x00" not in value,
        "invalid relative path",
    )
    p = Path(value)
    require(
        not p.is_absolute() and ".." not in p.parts and value != ".",
        "unsafe relative path: " + value,
    )
    return p


def protected(value):
    p = relative(value)
    return any(
        any(fnmatch.fnmatchcase(x, pattern) for pattern in SOURCE_EXCLUDES)
        for x in p.parts
    )


def run(argv, check=True, timeout=None, **kwargs):
    command = [str(x) for x in argv]
    child = subprocess.Popen(command, start_new_session=True, **kwargs)
    try:
        stdout, stderr = child.communicate(timeout=timeout)
    except BaseException:
        try:
            os.killpg(child.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
        raise
    result = subprocess.CompletedProcess(command, child.returncode, stdout, stderr)
    if check:
        result.check_returncode()
    return result


def capture(argv, **kwargs):
    return run(argv, stdout=subprocess.PIPE, text=True, **kwargs).stdout


@contextlib.contextmanager
def lock(path, shared=False):
    import fcntl

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield


def task_timing(job, name=None, *, start=False, finish=False, task="init"):
    """Track sequential task phases across bootstrap and installer processes."""
    path = job / "timing.json"
    if not start and not path.is_file():
        return
    now = time.monotonic()
    record = {"task": task, "started": now, "since": now, "phases": []} if start else read(path)
    if record.get("finished"):
        return
    if record.get("phase"):
        record["phases"].append({"phase": record["phase"], "seconds": round(now - record["since"], 3)})
    record.update(phase=name, since=now)
    if finish:
        record.update(finished=True, total_seconds=round(now - record["started"], 3))
    write(path, record)
    if finish:
        label = "[" + record.get("task", "init") + "]"
        print(label + " 耗时摘要（远端任务执行，含等待锁；不含本地提交和凭据同步）", flush=True)
        for row in record["phases"]:
            print(label + "   " + row["phase"] + ": " + format(row["seconds"], ".1f") + " 秒", flush=True)
        print(label + " 总耗时: " + format(record["total_seconds"], ".1f") + " 秒", flush=True)


def phase(job, name, **extra):
    task_timing(job, name)
    write(
        job / "status.json",
        {
            "job": execution_id(job),
            "state": "running",
            "phase": name,
            "pid": os.getpid(),
            **extra,
        },
    )
    print(f"[phase] {name}", file=sys.stderr, flush=True)
