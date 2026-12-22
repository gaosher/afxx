#!/usr/bin/env python3
"""Runtime environment probes and deployment identity checks."""

import json
import os
import re
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
from afxx import common as workflow_common


def registry(c):
    directory = Path(tempfile.gettempdir()) / ("af-workflow-" + str(os.getuid()))
    directory.mkdir(mode=0o700, exist_ok=True)
    workflow_common.require(
        directory.stat().st_uid == os.getuid() and not directory.is_symlink(),
        "unsafe lock directory",
    )
    return directory / workflow_common.digest(
        str(Path(c["runtime"]["install_root"]).resolve())
    )


def venv_lock(c):
    return registry(c).parent / (
        "venv-"
        + workflow_common.digest(str(Path(c["runtime"]["venv_dir"]).resolve()))
        + ".lock"
    )


def managed_environment_key(key):
    return key in {'PATH', 'LD_LIBRARY_PATH', 'LD_PRELOAD', 'LIBRARY_PATH',
        'PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV', 'CONDA_PREFIX', 'CC', 'CXX',
        'CMAKE_PREFIX_PATH', 'CPATH', 'CPLUS_INCLUDE_PATH'} or key.startswith(('ASCEND_', 'CANN_', 'TOOLCHAIN_'))


def environment(c, *, clean=False, mlir_toolchain=False):
    root = Path(c["runtime"]["install_root"]) / "cann"
    venv = Path(c["runtime"]["venv_dir"])
    # Source vendor scripts without nounset; use the selected interpreter to serialize env.
    script = 'source "$1" && source "$2" && "$3" -c "import os,json; print(json.dumps(dict(os.environ)))"'
    base_env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"}
    }
    if clean:
        from afxx.environment import cann
        base_env = {k: v for k, v in base_env.items() if not managed_environment_key(k)}
        base_env["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        drivers = c.get("cann", {}).get("driver_library_dirs") or cann.driver_library_dirs()
        if drivers:
            base_env["LD_LIBRARY_PATH"] = os.pathsep.join(drivers)
    text = workflow_common.capture(
        [
            "bash",
            "-c",
            script,
            "workflow",
            root / "set_env.sh",
            venv / "bin/activate",
            venv / "bin/python",
        ],
        env=base_env,
    )
    env = json.loads(text.splitlines()[-1])
    env.update(
        ASCEND_HOME_PATH=str(root),
        ASCEND_INSTALL_PATH=str(root),
    )
    for name, key in (("LLVM_BUILD_DIR", "llvm_build_dir"), ("LLD_BIN", "lld_bin")):
        env.pop(name, None)
        if mlir_toolchain:
            env[name] = c["build"][key]
    gcc_bin_dir = c["build"].get("gcc_bin_dir")
    if gcc_bin_dir:
        env["CC"] = str(Path(gcc_bin_dir) / "gcc")
        env["CXX"] = str(Path(gcc_bin_dir) / "g++")
        env["PATH"] = os.pathsep.join([str(gcc_bin_dir), *[
            entry for entry in env.get("PATH", "").split(os.pathsep)
            if entry and entry != str(gcc_bin_dir)
        ]])
    env["PYTHONPATH"] = (
        str(root / "python/site-packages") + os.pathsep + env.get("PYTHONPATH", "")
    )
    return env


def python(c):
    return str(Path(c["runtime"]["venv_dir"]) / "bin/python")


def dependency_checks(module, scope):
    """Explicit imports supplement installed distribution metadata (pip check)."""
    modules = ["numpy", "sympy"]
    if scope != "deploy":
        modules += ["torch", "torch_npu", module]
    if scope in ("replay", "full"):
        modules += ["nnsmith", "z3"]
    if scope in ("deploy", "full"):
        modules = ["pip", "build", "wheel", "setuptools", "packaging"] + modules
    checks = []
    for name in modules:
        script = (
            "import importlib,json; m=importlib.import_module(" + repr(name) + "); "
            'print(json.dumps({"module":m.__name__,"file":getattr(m,"__file__",None),'
            '"version":str(getattr(m,"__version__","unknown"))}))'
        )
        checks.append((name, [sys.executable, "-c", script]))
    if scope in ("replay", "full"):
        checks.append(("replay-cli", [sys.executable, "-m", "afx", "replay", "--help"]))
        checks.append(("afx-contracts", [sys.executable, "-m", "afx", "results", "list", "--help"]))
        checks.append(("afx>=0.4.1", [sys.executable, "-c",
            "from importlib.metadata import version; from packaging.version import Version; "
            "v=version('autofusex'); assert Version(v)>=Version('0.4.1'),v; print(v)"]))
    if scope in ("deploy", "full"):
        checks.append(
            (
                "setuptools>=68",
                [
                    sys.executable,
                    "-c",
                    "from importlib.metadata import version; from packaging.version import Version; "
                    'v=version("setuptools"); assert Version(v)>=Version("68"), v; print(v)',
                ],
            )
        )
    if scope in ("replay", "full"):
        checks.append(
            (
                "sqlite>=3.35",
                [
                    sys.executable,
                    "-c",
                    "import sqlite3; assert sqlite3.sqlite_version_info >= (3,35,0), sqlite3.sqlite_version; print(sqlite3.sqlite_version)",
                ],
            )
        )
        gate = """import importlib,importlib.util,json
prefix+='.generation.'
name=prefix+'runtime'
m=importlib.import_module(name)
print(json.dumps(m.source_evidence()))
"""
        checks.append(("nnsmith-source-and-z3", [sys.executable, "-c", "prefix='autofusex.workloads.fuzz'\n" + gate]))
    if scope == "full":
        checks.append(("pip-check", [sys.executable, "-I", "-m", "pip", "check"]))
    return checks


def python_dependency_report(module, scope, expected_venv):
    report = {
        "interpreter": sys.executable,
        "prefix": sys.prefix,
        "scope": scope,
        "checks": [],
    }
    valid = (
        Path(sys.prefix).resolve() == Path(expected_venv).resolve()
        and sys.prefix != sys.base_prefix
    )
    report["checks"].append(
        {
            "name": "venv-interpreter",
            "passed": valid,
            "detail": "expected prefix: " + expected_venv,
        }
    )
    for name, command in dependency_checks(module, scope):
        try:
            result = workflow_common.run(
                command,
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=60,
            )
            report["checks"].append(
                {
                    "name": name,
                    "passed": result.returncode == 0,
                    "exit_code": result.returncode,
                    "stdout": result.stdout[-12000:],
                    "stderr": result.stderr[-12000:],
                }
            )
        except subprocess.TimeoutExpired:
            report["checks"].append(
                {
                    "name": name,
                    "passed": False,
                    "detail": "import/check timed out after 60s",
                }
            )
    report["passed"] = all(item["passed"] for item in report["checks"])
    return report


def venv_preflight(c, env, job, scope):
    workflow_common.phase(job, "python_dependencies")
    result = workflow_common.run(
        [
            python(c),
            "-m",
            "afxx.environment.runtime",
            "_python_check",
            "autofusex",
            scope,
            c["runtime"]["venv_dir"],
        ],
        env=env,
        cwd=Path(__file__).resolve().parents[2],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        report = json.loads(result.stdout)
    except (ValueError, TypeError):
        report = {
            "passed": False,
            "checks": [],
            "error": "dependency checker could not run",
            "stderr": result.stderr[-12000:],
            "exit_code": result.returncode,
        }
    workflow_common.update_record(job / "environment.json", dependencies=report)
    failed = [item["name"] for item in report["checks"] if not item["passed"]]
    workflow_common.require(
        result.returncode == 0 and report["passed"],
        "Python dependency preflight failed: "
        + ", ".join(failed)
        + "; see environment.json",
    )
    return report


def requires_mlir_bridge(c, provenance):
    return 'ci_package' not in provenance and c['build']['enable_mlir']


def probe(c, env, job, *, interpreter=None, stderr=None, require_mlir=False):
    """Identify loaded Autofuse artifacts and check the bridge when requested."""
    code = r"""
import importlib
import json
from pathlib import Path
import re
import sys

pyautofuse = importlib.import_module('autofuse.pyautofuse')
adapter = importlib.import_module('autofuse.compile_adapter')
libraries = set()
for line in Path('/proc/self/maps').read_text().splitlines():
    fields = line.split(maxsplit=5)
    if len(fields) != 6:
        continue
    path = fields[5]
    name = Path(path.removesuffix(' (deleted)')).name
    if re.fullmatch(r'libaihac_codegen\.so(?:\.\d+)*', name):
        libraries.add(path)
if len(libraries) != 1:
    raise ValueError('expected exactly one loaded codegen library')
codegen = libraries.pop()
if codegen.endswith(' (deleted)'):
    raise ValueError('loaded codegen library was deleted')
if '--enable-mlir' in sys.argv[1:]:
    import subprocess
    required = ('build_tiling_obj', 'build_kernel_obj', 'build_kernel_so')
    missing = [name for name in required if not callable(getattr(adapter, name, None))]
    if missing:
        raise ValueError('missing compile APIs: ' + ', '.join(missing))
    symbols = subprocess.run(['nm', '-D', '--defined-only', codegen], stdout=subprocess.PIPE,
                             text=True, timeout=15, check=True).stdout
    if 'RunMlirCodegen' not in symbols:
        raise ValueError('loaded codegen was built without the MLIR bridge')
print(json.dumps({'pyautofuse': pyautofuse.__file__, 'adapter': adapter.__file__, 'codegen': codegen,
                  'debugger': importlib.import_module('autofusex').__file__}))
"""
    argv = [interpreter or python(c), "-c", code]
    if require_mlir:
        argv.append("--enable-mlir")
    paths = json.loads(
        workflow_common.capture(argv, env=env, cwd=job, stderr=stderr).splitlines()[-1]
    )
    root = Path(c["runtime"]["install_root"]).resolve()
    for key in ("pyautofuse", "adapter", "codegen"):
        workflow_common.require(
            workflow_common.inside(Path(paths[key]).resolve(), root),
            "loaded outside installation: " + key,
        )
    evidence = {
        k: {"path": str(Path(v).resolve()), "sha256": workflow_common.sha(v)}
        for k, v in paths.items()
    }
    package = Path(paths["debugger"]).resolve().parent
    evidence["debugger"]["tree_sha256"] = workflow_common.digest(
        {
            str(p.relative_to(package)): workflow_common.sha(p)
            for p in package.rglob("*.py")
        }
    )
    return evidence


def packaged_libraries(build):
    """Use the package component's install manifest, not unrelated CANN libraries."""
    manifest = Path(build) / "install_manifest_graph-autofusion.txt"
    names = {Path(line).name for line in manifest.read_text().splitlines()
             if re.search(r"\.so(?:\.|$)", Path(line).name)}
    workflow_common.require(names, "AF package library manifest is empty")
    return names


def check_idle(install_root, *, library_names=None):
    """Reject visible processes using the installation before overwriting its libraries."""
    root = str(Path(install_root).resolve()) + "/"
    busy = []
    for process in Path("/proc").iterdir():
        if not process.name.isdecimal() or int(process.name) == os.getpid():
            continue
        try:
            argv = (process / "cmdline").read_bytes().decode(errors="replace").split("\0")
        except (OSError, ValueError):
            argv = []
        try:
            executable = os.readlink(process / "exe")
        except OSError:
            executable = ""
        paths = set()
        # argv[0] retains the venv path even when /proc/exe resolves to base Python.
        if library_names is None:
            for path in [executable, *(argv[:1])]:
                if path.startswith(root):
                    paths.add(path)
        try:
            maps = (process / "maps").read_text()
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            maps = ""
        for line in maps.splitlines():
            fields = line.split(None, 5)
            if len(fields) < 6:
                continue
            path = fields[5].removesuffix(" (deleted)")
            if path.startswith(root) and (library_names is None or Path(path).name in library_names):
                paths.add(path)
        if paths:
            # Do not expose arbitrary arguments, which may contain credentials.
            busy.append({"pid": int(process.name), "command": argv[0] if argv else executable,
                         "paths": sorted(paths)})
    if busy:
        busy.sort(key=lambda item: item["pid"])
        raise workflow_common.WorkflowError(
            "ENVIRONMENT_IN_USE",
            "installation in use by processes: " + ", ".join(str(item["pid"]) for item in busy)
            + "; stop these processes before retrying; no processes were terminated",
            {"processes": busy, "path": root.rstrip("/")})


def deployment_reference(path):
    path = Path(path).resolve()
    deployment = workflow_common.read(path)
    return {
        "state": deployment["state"],
        "job": deployment["job"],
        "deployment": {"path": str(path), "sha256": workflow_common.sha(path)},
    }


def current_deployment(c, path, *, allow_restore_failed=False):
    path = Path(path).resolve()
    deployment = workflow_common.read(path)
    coordination = deployment.get("client_coordination")
    workflow_common.require_code(not coordination or coordination.get("state") in ("restored", "unchanged")
                                 or (allow_restore_failed and coordination.get("state") == "restore_failed"),
                                 "DEPLOY_CLIENT_NOT_READY", "deployment client coordination did not complete")
    current = workflow_common.read(registry(c).with_suffix(".json"))
    if "deployment" in current:
        workflow_common.require(
            current == deployment_reference(path),
            "deployment is no longer current or changed",
        )
        if deployment.get("ci_package"):
            package = Path(deployment["package"])
            workflow_common.require(package.is_file() and workflow_common.sha(package) == deployment["package_sha256"],
                                    "CI package missing or changed")
        else:
            source = deployment["source"]
            manifest_path = Path(source["path"])
            workflow_common.require(
                manifest_path.is_file()
                and workflow_common.sha(manifest_path) == source["sha256"],
                "source manifest missing or changed",
            )
            manifest = workflow_common.read(manifest_path)
            workflow_common.require(
                manifest["sha256"]
                == source["snapshot_sha256"]
                == workflow_common.digest(manifest["files"])
                and manifest["base_commit"] == source["base_commit"],
                "source manifest identity mismatch",
            )
    else:
        # Existing installed deployments keep their historical self-contained records.
        workflow_common.require(
            current == deployment, "deployment is no longer current"
        )
    workflow_common.require(
        deployment["state"] == "success"
        and deployment["environment"] == c["connection"]["environment"]
        and deployment["install_root"]
        == str(Path(c["runtime"]["install_root"]).resolve()),
        "deployment/config mismatch",
    )
    return deployment


def env_manifest_path(c):
    return Path(c["python_env"]["state_dir"]) / "current.json"


def resolve_env_tools(settings):
    paths = {}
    for key, name in (("base_python", "python3.11"), ("uv_bin", "uv")):
        configured = settings.get(key)
        if key == "uv_bin" and configured is None:
            continue
        if configured is not None:
            workflow_common.require(
                isinstance(configured, str)
                and Path(configured).is_absolute()
                and ".." not in Path(configured).parts,
                "invalid python_env." + key,
            )
        if key == "base_python" and configured is None:
            managed = Path(settings["python_dir"]) / "bin/python3.11"
            configured = str(managed)
        path = shutil.which(configured or name)
        workflow_common.require(
            path,
            f"远端找不到可执行的 {name}，请在 python_env.{key} 填写其远端绝对路径。",
        )
        paths[key] = path
    return paths


def check_main(args):
    def interrupted(signum, frame):
        raise RuntimeError("dependency check interrupted by signal " + str(signum))

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    report = python_dependency_report(*args)
    print(json.dumps(report))
    return 0 if report["passed"] else 1


def backend_versions(c, env=None):
    """Read platform-compatible backend identities from the selected live runtime."""
    try:
        result = workflow_common.run(
            [python(c), "-m", "afx", "env", "versions"],
            env=environment(c) if env is None else env, timeout=120, check=False,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise workflow_common.WorkflowError(
            "AFX_ENV_VERSIONS_FAILED", "Could not run afx env versions: " + str(error)) from error
    try:
        response = json.loads(result.stdout)
    except (ValueError, TypeError) as error:
        raise workflow_common.WorkflowError(
            "AFX_ENV_VERSIONS_FAILED", "afx env versions returned no valid JSON; check the installed AFX version") from error
    workflow_common.require_code(isinstance(response, dict) and response.get("schema_version") == 1,
                                 "AFX_ENV_VERSIONS_FAILED", "Invalid afx env versions response")
    if response.get("ok") is not True or result.returncode != 0:
        error = response.get("error") or {}
        message = error.get("message") if isinstance(error, dict) else str(error)
        raise workflow_common.WorkflowError("AFX_ENV_VERSIONS_FAILED", message or "afx env versions failed")
    versions = response.get("data")
    workflow_common.require_code(isinstance(versions, dict), "AFX_ENV_VERSIONS_FAILED",
                                 "afx env versions data must be a backend identity map")
    for backend, identity in versions.items():
        workflow_common.require_code(
            isinstance(identity, dict) and isinstance(identity.get("version"), str)
            and bool(identity["version"].strip()) and isinstance(identity.get("sha256"), str)
            and re.fullmatch("[0-9a-f]{64}", identity["sha256"]),
            "AFX_ENV_VERSIONS_FAILED", "Invalid backend identity: " + backend)
    return versions


def af_identity(versions):
    """Read the shared Autofuse package identity from AFX's backend map."""
    identities = [
        {"version": versions[backend]["version"], "sha256": versions[backend]["sha256"]}
        for backend in ("af-legacy", "af-mlir") if backend in versions
    ]
    workflow_common.require_code(identities, "AF_BACKEND_UNAVAILABLE",
                                 "afx env versions did not report an Autofuse package identity; verify cannot be submitted")
    workflow_common.require_code(len(identities) == 1 or identities[0] == identities[1],
                                 "AFX_ENV_VERSIONS_FAILED",
                                 "afx env versions reported different package identities for af-legacy and af-mlir")
    return identities[0]


if __name__ == "__main__":
    sys.exit(check_main(sys.argv[2:]))
