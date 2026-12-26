"""Remote task execution, independent of the local CLI and transport."""
import os
from pathlib import Path
import signal
import subprocess
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from afxx import common as workflow_common
from afxx import config as workflow_config
from afxx import execution as workflow_execution
from afxx.environment import runtime as workflow_runtime


def worker(job):
    job = Path(job).resolve()
    timed_job = False
    os.umask(0o077)

    def interrupted(signum, frame):
        raise RuntimeError("interrupted by signal " + str(signum))

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    try:
        c = workflow_config.validate_config(workflow_common.read(job / "config.yaml"))
        request = workflow_common.read(job / "request.json")
        if request.get("command") in ("init", "deploy", "test"):
            workflow_common.task_timing(job, start=True, task=request["command"])
            timed_job = True
        workflow_common.require_code(
            request.get("command") in ("deploy", "test", "init", "update", "replay", "check"),
            "INVALID_ARGUMENT", "unsupported worker command",
        )
        source = Path(c["remote"]["source_dir"]).resolve()
        for value in (
            str(workflow_common.remote_workspace(c) / "runtimes"),
            c["remote"]["state_dir"],
            c["runtime"]["install_root"],
            c["runtime"]["venv_dir"],
            c["replay"]["results_dir"],
        ):
            other = Path(value).resolve()
            workflow_common.require(
                not workflow_common.inside(other, source)
                and not workflow_common.inside(source, other),
                "resolved remote paths overlap",
            )
        if (request["command"] == "test" and request.get("module") == "mlir"
                or request["command"] == "deploy" and not request.get("ci_package") and c["build"]["enable_mlir"]):
            workflow_config.require_mlir_toolchain(c)
            for key in ("llvm_build_dir", "lld_bin"):
                workflow_common.require(
                    not workflow_common.inside(Path(c["build"][key]).resolve(), source),
                    "resolved toolchain overlaps source",
                )
        workflow_common.phase(job, "starting")
        if request["command"] == "deploy":
            workflow_execution.deploy(c, job)
        elif request["command"] == "test":
            from afxx.testing import execute
            execute(c, job, request)
        elif request["command"] in ("init", "update"):
            workflow_common.phase(job, request["command"])
            from afxx.environment import bootstrap

            workflow_common.phase(job, "python_bootstrap")
            interpreter = bootstrap.prepare(c, job)
            workflow_common.phase(job, request["command"])
            try:
                workflow_common.run(
                    workflow_common.runtime_command(interpreter, "afxx.environment.python",
                                                    "_" + request["command"] + "_job", str(job)),
                    cwd=job,
                )
            except subprocess.CalledProcessError:
                report = workflow_common.read(job / "result.json") if (job / "result.json").is_file() else {}
                if report.get("error_code") or report.get("error"):
                    previous_status = workflow_common.read(job / "status.json") if (job / "status.json").is_file() else {}
                    raise workflow_common.WorkflowError(
                        report.get("error_code") or phase_error(previous_status.get("phase")),
                        report.get("error") or "environment command failed",
                        report.get("error_details"),
                    )
                raise
        elif request["command"] == "replay":
            workflow_execution.replay(c, job, request)
        else:
            with (
                workflow_common.lock(workflow_runtime.venv_lock(c), shared=True),
                workflow_common.lock(
                    workflow_runtime.registry(c).with_suffix(".lock"), shared=True
                ),
            ):
                workflow_execution.record_environment(c, job)
                workflow_runtime.venv_preflight(
                    c, workflow_runtime.environment(c), job, "full"
                )
        workflow_common.write(
            job / "status.json",
            {
                "job": workflow_common.execution_id(job),
                "state": "success",
                "pid": os.getpid(),
                "artifact": str(
                    job
                    / (
                        {
                            "init": "result.json",
                            "update": "result.json",
                            "deploy": "result.json",
                            "test": "result.json",
                            "replay": "result.json",
                            "check": "environment.json",
                        }[request["command"]]
                    )
                ),
                "log": str(job / "job.log"),
            },
        )
        return 0
    except Exception as exc:
        previous = (
            workflow_common.read(job / "status.json")
            if (job / "status.json").exists()
            else {}
        )
        workflow_common.write(
            job / "status.json",
            {
                "job": workflow_common.execution_id(job),
                "state": "failed",
                "phase": previous.get("phase"),
                "error": str(exc),
                "error_code": exc.code if isinstance(exc, workflow_common.WorkflowError) else phase_error(previous.get("phase")),
                "error_details": exc.data if isinstance(exc, workflow_common.WorkflowError) else None,
                "exit_code": getattr(exc, "returncode", 1),
                "pid": os.getpid(),
            },
        )
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        if timed_job:
            workflow_common.task_timing(job, finish=True)


def phase_error(phase):
    if phase in {"cann_hardware_detect", "cann_release_select"} or (phase or "").startswith(("cann_download_", "cann_check_")):
        return "CANN_PREPARE_FAILED"
    return {
        "platform_verify": "PLATFORM_VERIFY_FAILED",
        "environment_snapshot": "ENVIRONMENT_SNAPSHOT_FAILED",
        "python_dependencies": "REMOTE_DEPENDENCY_FAILED",
        "python_bootstrap": "PYTHON_BOOTSTRAP_FAILED",
        "sync": "SOURCE_SYNC_FAILED",
        "build": "BUILD_FAILED",
        "package_download": "PACKAGE_DOWNLOAD_FAILED",
        "package_check": "PACKAGE_CHECK_FAILED",
        "install": "INSTALL_FAILED",
        "verify_install": "INSTALL_VERIFY_FAILED",
        "replay": "REPLAY_FAILED",
        "tf_environment": "TF_ENVIRONMENT_FAILED",
        "fuzz": "FUZZ_FAILED",
        "replay_prepare": "REPLAY_PREPARE_FAILED",
        "cann_preflight": "CANN_PREPARE_FAILED",
        "cann_install": "CANN_INSTALL_FAILED",
    }.get(phase, "WORKER_FAILED")


if __name__ == "__main__":
    raise SystemExit(worker(sys.argv[1]))
