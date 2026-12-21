"""Download test-dev cases, classify by imports, and run them with a framework profile."""
from __future__ import annotations

import ast
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

from afxx import common

DEFAULT_REPO = "https://gitcode.com/cann/test-dev.git"
DEFAULT_REF = "master"
DEFAULT_SUITE = "AutoFuse"
CASE_PATH = re.compile(
    r"^smoke-testing/cann-ge/feature/([^/]+)/([^/]+)/([^/]+)/([^/]+)\.py$"
)
FRAMEWORK_ALIASES = {
    "tf": "TF",
    "tensorflow": "TF",
    "pytorch": "PyTorch",
    "torch": "PyTorch",
    "inductor": "PyTorch",
}
PROFILE_BY_FRAMEWORK = {"TF": "tf", "PyTorch": "inductor"}


def default_cache_dir():
    root = os.environ.get("XDG_CACHE_HOME")
    base = Path(root).expanduser() if root else Path.home() / ".cache"
    return str(base / "afxx" / "testdev")


def default_env_root():
    return str(Path(os.environ.get("AFXX_ROOT", Path.home() / "afxx-workspace")) / "envs")


def normalize_framework(value):
    if value is None or value == "":
        return None
    key = str(value).strip().lower()
    if key not in FRAMEWORK_ALIASES:
        raise common.WorkflowError(
            "INVALID_ARGUMENT",
            "framework must be one of: tf, tensorflow, pytorch, torch, inductor",
        )
    return FRAMEWORK_ALIASES[key]


def profile_for(framework):
    profile = PROFILE_BY_FRAMEWORK.get(framework)
    if profile is None:
        raise common.WorkflowError("FRAMEWORK_REQUIRED", "无法确定框架，请选择 tf 或 pytorch")
    return profile


def _git(cache, args, **kwargs):
    return common.run(["git", "-C", str(cache), *args], **kwargs)


def _capture_git(cache, args, **kwargs):
    return common.capture(["git", "-C", str(cache), *args], **kwargs)


def _commit(cache):
    try:
        return _capture_git(cache, ["rev-parse", "refs/afxx/testdev"]).strip()
    except Exception:
        return _capture_git(cache, ["rev-parse", "HEAD"]).strip()


def sync(repo=DEFAULT_REPO, ref=DEFAULT_REF, cache_dir=None, suite=DEFAULT_SUITE, dry_run=False):
    """Clone or fetch test-dev into a local mirror and return its commit/case count."""
    cache = Path(cache_dir or default_cache_dir()).expanduser().resolve()
    if dry_run:
        return {
            "repo": repo,
            "ref": ref,
            "cache_dir": str(cache),
            "suite": suite,
            "dry_run": True,
        }
    cache.parent.mkdir(parents=True, exist_ok=True)
    if not (cache / ".git").exists():
        if cache.exists() and any(cache.iterdir()):
            raise common.WorkflowError(
                "INVALID_ARGUMENT",
                f"cache directory is not empty and is not a git repository: {cache}",
            )
        argv = ["git", "clone", "--no-checkout", "--depth", "1", "--branch", ref]
        if "://" in str(repo):
            argv += ["--filter=blob:none"]
        argv += [str(repo), str(cache)]
        common.run(argv)
    else:
        common.run(["git", "-C", str(cache), "fetch", "--depth", "1", "origin", ref])
    commit = _capture_git(cache, ["rev-parse", "FETCH_HEAD"]).strip() if (cache / ".git" / "FETCH_HEAD").exists() else _capture_git(cache, ["rev-parse", "HEAD"]).strip()
    # Initial clone has HEAD; fetch has FETCH_HEAD. Store a stable ref for later commands.
    if (cache / ".git" / "FETCH_HEAD").exists():
        fetched = _capture_git(cache, ["rev-parse", "FETCH_HEAD"]).strip()
        if fetched:
            commit = fetched
    common.run(["git", "-C", str(cache), "update-ref", "refs/afxx/testdev", commit])
    cases = list_cases(cache, commit, suite=suite)
    return {
        "repo": repo,
        "ref": ref,
        "commit": commit,
        "cache_dir": str(cache),
        "suite": suite,
        "case_count": len(cases),
    }


def list_cases(cache, commit=None, suite=DEFAULT_SUITE):
    cache = Path(cache).expanduser().resolve()
    if not (cache / ".git").exists():
        raise common.WorkflowError("INVALID_ARGUMENT", f"test-dev cache is not a git repository: {cache}; run `afxx testdev sync` first")
    commit = commit or _commit(cache)
    names = _capture_git(cache, ["ls-tree", "-r", "--name-only", commit]).splitlines()
    cases = []
    for path in names:
        match = CASE_PATH.fullmatch(path)
        if not match:
            continue
        case_suite, iter_name, feature_name, case_name = match.groups()
        if case_name == "__init__":
            continue
        if suite and case_suite != suite:
            continue
        cases.append({
            "path": path,
            "suite": case_suite,
            "iter": iter_name,
            "feature": feature_name,
            "case": case_name,
        })
    return sorted(cases, key=lambda item: item["path"])


def read_source(cache, commit, path):
    return _capture_git(cache, ["show", f"{commit}:{path}"])


def classify_source(source, path=""):
    """Return (TF|PyTorch|UNKNOWN, evidence) based on static import/usage analysis."""
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        return "UNKNOWN", {"imports": [], "reason": f"syntax error: {error.msg}"}
    imports = set()
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                imports.add(root)
                aliases[alias.asname or root] = root
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            imports.add(root)
            for alias in node.names:
                aliases[alias.asname or alias.name] = root
    usage = {"tensorflow": 0, "torch": 0, "torch_npu": 0}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            root = aliases.get(node.id)
            if root in usage:
                usage[root] += 1
    has_tf = "tensorflow" in imports
    has_torch = "torch" in imports or "torch_npu" in imports
    tf_used = usage["tensorflow"] > 0
    torch_used = usage["torch"] + usage["torch_npu"] > 0
    if has_tf and not has_torch:
        return "TF", {"imports": sorted(imports)}
    if has_torch and not has_tf:
        return "PyTorch", {"imports": sorted(imports)}
    if has_tf and has_torch:
        if tf_used and not torch_used:
            return "TF", {"imports": sorted(imports), "reason": "torch imported but unused"}
        if torch_used and not tf_used:
            return "PyTorch", {"imports": sorted(imports), "reason": "tensorflow imported but unused"}
        lower = str(path).lower()
        tf_hint = bool(re.search(r"(^|[/_.-])tf\d*([/_.-]|$)", lower))
        torch_hint = "torch" in lower or "inductor" in lower
        if tf_hint and not torch_hint:
            return "TF", {"imports": sorted(imports), "reason": "path hints TF"}
        if torch_hint and not tf_hint:
            return "PyTorch", {"imports": sorted(imports), "reason": "path hints PyTorch"}
        return "UNKNOWN", {"imports": sorted(imports), "reason": "both tensorflow and torch used"}
    return "UNKNOWN", {"imports": sorted(imports), "reason": "no tensorflow/torch import"}


def classify_case(cache, commit, path):
    framework, evidence = classify_source(read_source(cache, commit, path), path)
    return framework, evidence


def _find_case(cache, commit, selector, suite):
    cases = list_cases(cache, commit, suite=suite)
    selector = selector.replace("\\", "/")
    matches = [item for item in cases if item["path"] == selector or item["case"] == selector]
    if not matches:
        suffix = "/" + selector.lstrip("/")
        matches = [item for item in cases if item["path"].endswith(suffix)]
    if not matches:
        raise common.WorkflowError("CASE_NOT_FOUND", f"test-dev case not found: {selector}")
    if len(matches) > 1:
        names = ", ".join(item["path"] for item in matches[:5])
        raise common.WorkflowError("INVALID_ARGUMENT", f"case selector is ambiguous: {names}")
    return matches[0]


def _choose_framework(framework, detected, interactive=None):
    chosen = normalize_framework(framework)
    if chosen:
        return chosen
    if detected != "UNKNOWN":
        return detected
    if interactive is None:
        interactive = sys.stdin.isatty()
    if not interactive:
        raise common.WorkflowError(
            "FRAMEWORK_REQUIRED",
            "无法从 import 识别用例框架，请通过 --framework 指定 tf 或 pytorch",
        )
    answer = input("无法识别用例框架，请选择 [tf/pytorch]: ").strip()
    chosen = normalize_framework(answer)
    if not chosen:
        raise common.WorkflowError("FRAMEWORK_REQUIRED", "请选择 tf 或 pytorch")
    return chosen


def _materialize(cache, commit, case, work_dir):
    work = Path(work_dir).expanduser().resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    paths = [
        "smoke-testing/cann-ge/libs",
        "smoke-testing/cann-ge/config",
        "smoke-testing/cann-ge/xfusion_fmk.py",
        case["path"],
    ]
    archive = subprocess.run(
        ["git", "-C", str(cache), "archive", commit, *paths],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar.getmembers():
            target = (work / member.name).resolve()
            if not str(target).startswith(str(work) + os.sep) and target != work:
                raise common.WorkflowError("INVALID_ARGUMENT", "unsafe path in git archive")
        tar.extractall(work)
    xman = work / "smoke-testing" / "cann-ge" / "config" / "xman.ini"
    xman.parent.mkdir(parents=True, exist_ok=True)
    if xman.exists():
        text = xman.read_text(encoding="utf-8")
        if re.search(r"^service_under_test\s*=", text, re.M):
            text = re.sub(r"^service_under_test\s*=.*$", f"service_under_test = {case['suite']}", text, flags=re.M)
        else:
            text = f"[COMMON]\nservice_under_test = {case['suite']}\n" + text
    else:
        text = f"[COMMON]\nservice_under_test = {case['suite']}\n"
    xman.write_text(text, encoding="utf-8")
    return work


def _python_for(env_root, framework, python=None):
    if python:
        return str(Path(python).expanduser())
    profile = profile_for(framework)
    return str(Path(env_root).expanduser() / profile / "venv" / "bin" / "python")


def _environment_for(env_root, framework):
    env = dict(os.environ)
    if framework == "TF":
        tf_dir = Path(env_root).expanduser() / "tf"
        plugin = tf_dir / "tfplugin"
        if not plugin.is_dir() and (tf_dir / "env.json").is_file():
            try:
                plugin = Path(common.read(tf_dir / "env.json").get("tf_plugin_dir", plugin))
            except Exception:
                pass
        if plugin.is_dir():
            env["TFPLUGIN_INSTALL_PATH"] = str(plugin)
            env["PYTHONPATH"] = str(plugin) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def run_case(
    cache_dir=None,
    case=None,
    framework=None,
    env_root=None,
    python=None,
    work_dir=None,
    device="0",
    suite=DEFAULT_SUITE,
    dump=False,
    dry_run=False,
    interactive=None,
    commit=None,
):
    cache = Path(cache_dir or default_cache_dir()).expanduser().resolve()
    if not (cache / ".git").exists():
        raise common.WorkflowError("INVALID_ARGUMENT", f"test-dev cache is not a git repository: {cache}; run `afxx testdev sync` first")
    commit = commit or _commit(cache)
    item = _find_case(cache, commit, case, suite)
    source = read_source(cache, commit, item["path"])
    detected, evidence = classify_source(source, item["path"])
    chosen = _choose_framework(framework, detected, interactive=interactive)
    profile = profile_for(chosen)
    env_root = str(Path(env_root or default_env_root()).expanduser())
    python = _python_for(env_root, chosen, python)
    work = Path(work_dir).expanduser().resolve() if work_dir else Path(cache).parent / "runs" / f"{item['case']}-{commit[:8]}"
    argv = [python, "xfusion_fmk.py", item["iter"], item["feature"], item["case"], str(device)]
    cwd = work / "smoke-testing" / "cann-ge"
    plan = {
        "case": item,
        "commit": commit,
        "framework": chosen,
        "detected_framework": detected,
        "evidence": evidence,
        "profile": profile,
        "python": python,
        "env_root": env_root,
        "work_dir": str(work),
        "command": argv,
        "cwd": str(cwd),
    }
    if dry_run:
        plan["dry_run"] = True
        return plan
    if not Path(python).is_file():
        raise common.WorkflowError(
            "ENVIRONMENT_MISSING",
            f"{profile} profile Python not found: {python}; prepare it with scripts/install_tf115_env.sh (tf) or afxx env init (inductor)",
            plan,
        )
    work = _materialize(cache, commit, item, work)
    env = _environment_for(env_root, chosen)
    log_dir = cwd / "feature" / item["suite"] / item["iter"] / item["feature"] / item["case"] / "log"
    log_dir.mkdir(parents=True, exist_ok=True)
    env["ASCEND_PROCESS_LOG_PATH"] = str(log_dir)
    if dump:
        env["DUMP_GE_GRAPH"] = "2"
        env["DUMP_GRAPH_LEVEL"] = "1"
    if item["suite"] == "AutoFuse":
        env["AUTOFUSE_FLAGS"] = "--enable_autofuse=true;--autofuse_enable_pass=reduce,concat,slice,transpose,gather,split"
    log = work / "run.log"
    with log.open("wb") as output:
        completed = subprocess.run(argv, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT)
    result = dict(plan, returncode=completed.returncode, log=str(log))
    if completed.returncode != 0:
        raise common.WorkflowError(
            "TESTDEV_RUN_FAILED",
            f"test-dev case failed with exit code {completed.returncode}; see {log}",
            result,
        )
    return result


def work(c, *, cache_dir=None, env_root=None, machine_id=None, max_tasks=10, dry_run=False):
    """Claim platform test-dev tasks, execute with the framework's profile, and report back."""
    from afxx.afx import platform
    import socket

    machine_id = machine_id or socket.gethostname()
    data = platform.call(c, "POST", "/api/testdev/tasks/claim", {
        "machine_id": machine_id,
        "limit": max_tasks,
    })
    tasks = data.get("tasks") or []
    results = []
    for task in tasks:
        try:
            result = run_case(
                cache_dir=cache_dir,
                case=task["case_path"],
                framework=task["framework"],
                env_root=env_root,
                dry_run=dry_run,
                commit=task.get("source_commit"),
            )
            completion = {"result": "pass", "log": str(result.get("log", ""))}
        except common.WorkflowError as error:
            result = {"error": str(error), "code": error.code}
            completion = {"result": "fail", "log": f"{error.code}: {error}"[:100000]}
        try:
            platform.call(c, "POST", f"/api/testdev/tasks/{task['task_id']}/complete", completion)
            completed = True
        except Exception as error:
            completed = False
            result = dict(result, report_error=str(error))
        results.append({"task_id": task["task_id"], "framework": task["framework"], "completed": completed, "result": result})
    return {"machine_id": machine_id, "claimed": len(tasks), "results": results}


def dispatch(args):
    """Entry point called by the afxx CLI for `testdev` subcommands."""
    if args.command == "testdev-sync":
        return sync(
            repo=args.repo,
            ref=args.ref,
            cache_dir=args.cache_dir,
            suite=args.suite,
            dry_run=args.dry_run,
        )
    if args.command == "testdev-list":
        cache = Path(args.cache_dir or default_cache_dir()).expanduser().resolve()
        if not (cache / ".git").exists():
            raise common.WorkflowError("INVALID_ARGUMENT", f"test-dev cache is not a git repository: {cache}; run `afxx testdev sync` first")
        commit = _commit(cache)
        cases = list_cases(cache, commit, suite=args.suite)
        if args.classify:
            output = []
            limit = args.limit if args.limit is not None else len(cases)
            for item in cases[:limit]:
                framework, evidence = classify_case(cache, commit, item["path"])
                if args.framework:
                    wanted = normalize_framework(args.framework)
                    if framework != wanted:
                        continue
                output.append(dict(item, framework=framework, evidence=evidence))
            cases = output
        return {"commit": commit, "cache_dir": str(cache), "suite": args.suite, "total": len(cases), "cases": cases}
    if args.command == "testdev-work":
        from afxx import config as workflow_config
        c = workflow_config.config(args.config)
        return work(
            c,
            cache_dir=args.cache_dir,
            env_root=args.env_root,
            machine_id=args.machine_id,
            max_tasks=args.limit,
            dry_run=args.dry_run,
        )
    if args.command == "testdev-run":
        return run_case(
            cache_dir=args.cache_dir,
            case=args.case,
            framework=args.framework,
            env_root=args.env_root,
            python=args.python,
            work_dir=args.work_dir,
            device=args.device,
            suite=args.suite,
            dump=args.dump,
            dry_run=args.dry_run,
            interactive=False if args.non_interactive else None,
        )
    raise common.WorkflowError("INVALID_ARGUMENT", f"unknown testdev command: {args.command}")
