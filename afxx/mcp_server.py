"""Stdio MCP interface; CLI processes own configuration and workflow execution."""

import argparse
import asyncio
import json
import os
import signal
import uuid
import sys
from typing import Annotated, Literal
from pathlib import Path
import re
from pydantic import Field

from afxx import mcp_operations
from afxx.common import JOB_ID_PATTERN, ISSUE_ID_PATTERN
from afxx.config import default_config_path

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent

Command = Literal[
    "env init",
    "env update",
    "env check",
    "deploy",
    "deploy list",
    "deploy status",
    "deploy wait",
    "replay",
    "replay list",
    "replay status",
    "client status",
    "client start",
    "client stop",
    "client restart",
    "client fuzz start",
    "client fuzz stop",
    "client fuzz status",
    "client retest start",
    "client retest stop",
    "client retest status",
    "doctor",
    "status",
    "issue list",
    "issue cases",
    "platform me",
    "platform summary",
    "issue claim",
    "issue preview",
    "verify status",
    "verify submit",
    "verify wait",
    "issue renew",
    "issue release",
    "case list",
    "case spec",
    "case history",
    "retest list",
    "issue detail",
    "verify tasks",
    "issue submit-summary",
    "case execution",
    "case compare",
    "evidence list",
    "evidence read",
]


async def invoke(arguments):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "afxx.cli",
        *arguments,
        stdout=asyncio.subprocess.PIPE,
        stderr=None,
        start_new_session=True,
    )
    try:
        stdout, _ = await process.communicate()
    finally:
        if process.returncode is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), 5)
            except TimeoutError:
                os.killpg(process.pid, signal.SIGKILL)
                await process.wait()
    return process.returncode, stdout.decode("utf-8", errors="replace")


LONG_COMMANDS = {"deploy wait", "verify wait", "env init", "env update", "deploy",
                 "client start", "client stop", "client restart", "client fuzz start", "client fuzz stop", "client retest start", "client retest stop", "verify submit"}
RequestId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,128}$")]
JobId = Annotated[str, Field(pattern=re.compile(JOB_ID_PATTERN))]
Timeout = Annotated[float, Field(gt=0, le=3600)]


def envelope(command, code, message):
    return {"schema_version":1, "ok":False, "command":command, "data":None,
            "error":{"code":code,"message":message}}


def tool_result(payload, code=0):
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
                          structuredContent=payload, isError=code != 0 or not payload["ok"])


def prepare(command, arguments, config, default_config):
    """Resolve one config path; explicit conflicts are never silently overridden."""
    args = list(arguments or [])
    clean, paths = [], []
    index = 0
    while index < len(args):
        item = args[index]
        if item == "--config":
            index += 1
            if index == len(args) or args[index].startswith("--"):
                raise ValueError("--config requires a path")
            paths.append(args[index])
        elif item.startswith("--config="):
            paths.append(item.split("=",1)[1])
        else:
            clean.append(item)
        index += 1
    if config is not None:
        paths.append(config)
    if any(not p.strip() for p in paths):
        raise ValueError("config path cannot be empty")
    paths = [str(Path(p).expanduser().resolve()) for p in paths]
    if len(set(paths)) > 1:
        raise ValueError("conflicting explicit config paths")
    path = paths[0] if paths else str(Path(default_config or default_config_path()).expanduser().resolve())
    if command in ("env init", "env update", "deploy") and "--detach" not in clean:
        clean.append("--detach")
    return ["--config", path, *clean], path


def create_server(default_config=None):
    server = FastMCP("AFXX", instructions=(
        "Prefer typed tools; afxx_run is for commands without a typed tool. env update accepts explicit --afx VERSION|latest, --torch-npu DATE|latest, --torch VERSION, --triton-ascend [VERSION|latest] and --cann DATE|latest [--ops]; at least one component selector is required. --ops requires --cann. Optional --save-config writes resolved versions to the submitted config on successful status completion. Read afxx_help before constructing unfamiliar CLI arguments. Long commands return a local "
        "invocation receipt: query afxx_operation_status with the returned request_id for the CLI result. env init/update allocate IDs automatically; env check returns directly without a receipt. Do not supply request_id for env commands. "
        "A completed invocation is not necessarily a completed remote job. Use afxx_job_status or "
        "afxx_verify(action=status) next. Replay returns request_id/run directly; query replay status, not operation_status. Disconnecting does not cancel a submitted invocation. "
        "Restart and verify remain separate explicit actions."))

    async def dispatch(command, arguments=None, config=None, request_id=None, request_key=None):
        keyed = command in ("issue release", "issue submit-summary")
        arguments = list(arguments or [])
        if keyed and (request_id is not None or any(a == "--request-id" or a.startswith("--request-id=") for a in arguments)):
            return tool_result(envelope(command, "INVALID_ARGUMENT", "use request_key/--request-key instead of request_id"))
        if request_key is not None:
            if not keyed:
                return tool_result(envelope(command, "INVALID_ARGUMENT", "request_key only applies to issue release/submit-summary"))
            keys = [arguments[i+1] if i+1 < len(arguments) else "" for i,a in enumerate(arguments) if a == "--request-key"]
            keys += [a.split("=", 1)[1] for a in arguments if a.startswith("--request-key=")]
            if any(key != request_key for key in keys):
                return tool_result(envelope(command, "REQUEST_CONFLICT", "tool and CLI request_key differ"))
            if not keys:
                arguments += ["--request-key", request_key]
        if command == "env update" and not any(arg.split("=", 1)[0] in
                {"--afx", "--torch-npu", "--torch", "--triton-ascend", "--cann", "--ops"} for arg in arguments):
            return tool_result(envelope(command, "INVALID_ARGUMENT", "请指定具体组件：--afx、--torch-npu、--torch、--triton-ascend 或 --cann；例如 afxx env update --afx"))
        environment_command = command in ("env init", "env update", "env check")
        if environment_command:
            if request_id is not None or any(arg == "--request-id" or arg.startswith("--request-id=") for arg in (arguments or [])):
                return tool_result(envelope(command, "INVALID_ARGUMENT", "env commands do not accept request_id; init/update allocate IDs and check returns directly"))
        try:
            args, path = prepare(command, arguments, config, default_config)
        except ValueError as error:
            return tool_result(envelope(command, "CONFIG_CONFLICT", str(error)))
        if command in LONG_COMMANDS and not environment_command and (request_id is None or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", request_id)):
            return tool_result(envelope(command, "INVALID_ARGUMENT", "long MCP commands require request_id for recovery"))
        grouped_verify = command == "verify submit" and not any(
            arg in ("--job-id", "--job") or arg.startswith(("--job-id=", "--job=")) for arg in args)
        forwarded = {"deploy", "deploy list", "deploy status",
                     "replay", "replay list", "replay status", "status"}
        if (command in forwarded or grouped_verify) and request_id is not None:
            keys = [args[i + 1] if i + 1 < len(args) else "" for i, arg in enumerate(args) if arg == "--request-id"]
            keys += [arg.split("=", 1)[1] for arg in args if arg.startswith("--request-id=")]
            if keys and any(key != request_id for key in keys):
                return tool_result(envelope(command, "REQUEST_CONFLICT", "tool and CLI request_id differ"))
            if not keys:
                args += ["--request-id", request_id]
        if command in LONG_COMMANDS:
            try:
                operation_id = uuid.uuid4().hex if command == "deploy" or grouped_verify else request_id
                payload = mcp_operations.submit(command, [*command.split(), *args], path, operation_id)
                if command == "deploy" or grouped_verify:
                    payload["data"]["group_request_id"] = request_id
            except (OSError, ValueError) as error:
                return tool_result(envelope(command,"OPERATION_STORAGE_ERROR",str(error)))
            return tool_result(payload)
        code, output = await invoke([*command.split(), *args])
        try:
            payload = json.loads(output)
            if not isinstance(payload, dict) or type(payload.get("ok")) is not bool:
                raise ValueError("invalid CLI envelope")
        except (ValueError, TypeError):
            payload = envelope(command,"CLI_PROTOCOL_ERROR", "CLI returned no valid workflow envelope")
        return tool_result(payload,code)

    @server.tool()
    async def afxx_help(command: Command | Literal["config init", "issue", "config", "evidence", "client", "case", "platform", "retest"] | None = None) -> str:
        """Read CLI help without loading config or contacting the NPU."""
        _, output = await invoke((command.split() if command else []) + ["--help"])
        return output

    @server.tool()
    async def afxx_run(command: Command, arguments: list[str] | None = None,
                       config: str | None = None, request_id: RequestId | None = None,
                       request_key: RequestId | None = None) -> CallToolResult:
        """Fallback for commands without a dedicated typed tool; use afxx_help for arguments.
        config init is CLI-only; initialize configuration in a terminal before using MCP.
        release/submit-summary accept optional request_key, never request_id.
        Arguments are tokens, never shell code. Short commands return the CLI envelope directly.
        Long commands: env init/update, deploy, client start/stop/restart, verify submit.
        Long commands return an invocation receipt; query afxx_operation_status.
        env init/update allocate IDs automatically; env check returns the result directly. All env commands reject request_id; other long commands require it.
        Conflicting explicit config paths are rejected; server config is only a default.
        """
        return await dispatch(command, arguments, config, request_id, request_key)

    @server.tool()
    async def afxx_operation_status(request_id: RequestId, full: bool = False) -> CallToolResult:
        """Read durable local invocation state, with a compact result when completed; full=True is a troubleshooting fallback for the original CLI envelope, never needed for progress.
        No cancellation or resubmission. Works after MCP reconnect on this machine/account.
        data.state describes the local operation; data.result.data.state describes the remote/business result.
        Preserve result.ok/error checks; use result request_id/run or issue_id/round_no to track execution.
        """
        return tool_result(mcp_operations.status(request_id, full=full))

    async def group_query(kind, action, request_id, run, full, config):
        if action == "list" and (run is not None or full):
            return tool_result(envelope(kind + " list", "INVALID_ARGUMENT", "run/full require status"))
        args = ["--request-id", request_id]
        if run is not None: args += ["--run", str(run)]
        if full: args += ["--full"]
        return await dispatch(kind + " " + action, args, config)

    @server.tool()
    async def afxx_deploy(request_id: RequestId, source: str | None = None,
                          config: str | None = None, dry_run: bool = False, ignore_client: bool = False,
                          action: Literal["submit", "list", "status"] = "submit",
                          run: Annotated[int, Field(ge=1)] | None = None, full: bool = False) -> CallToolResult:
        """submit (default) creates a new deploy run; list/status read existing runs.
        status accepts run (omitted selects latest) and full; list accepts neither. Return a local invocation receipt.
        Query operation_status with its ID, then afxx_deploy(action="list|status") with the group request_id.
        source overrides local.source_dir for this deploy only (for example a worktree).
        Deployment records do not select the package used by replay or verify.
        By default stop and restore the unique compatible client around installation.
        ignore_client skips lifecycle coordination, but never bypasses library occupancy checks.
        """
        if action != "submit":
            if source is not None or dry_run or ignore_client:
                return tool_result(envelope("deploy", "INVALID_ARGUMENT", "source/dry_run/ignore_client require submit"))
            return await group_query("deploy", action, request_id, run, full, config)
        if run is not None or full:
            return tool_result(envelope("deploy", "INVALID_ARGUMENT", "run/full require status"))
        args = ["--dry-run"] if dry_run else []
        if source is not None:
            args += ["--source", source]
        if ignore_client:
            args += ["--ignore-client"]
        return await dispatch("deploy",args,config,request_id)

    @server.tool()
    async def afxx_deploy_wait(request_id: RequestId, operation_id: RequestId,
                               run: Annotated[int, Field(ge=1)] | None = None,
                               timeout: Annotated[float, Field(gt=0)] | None = None,
                               config: str | None = None) -> CallToolResult:
        """Wait for a fixed deploy run, polling compact status every 60s in a local worker.
        request_id is the deploy group; operation_id is the idempotent waiter receipt key.
        Omitted run selects latest once when the worker starts. Returns an operation receipt;
        query afxx_operation_status sparingly. Inspect result.data.passed, not just completed.
        Timeout or interruption never cancels deployment. No package installation is triggered.
        """
        args = ["--request-id", request_id]
        if run is not None:
            args += ["--run", str(run)]
        if timeout is not None:
            args += ["--timeout", str(timeout)]
        return await dispatch("deploy wait", args, config, operation_id)

    @server.tool()
    async def afxx_replay(request_id: RequestId, seed: str | None = None,
                         seeds_file: str | None = None, dump: bool = False, no_upload: bool = False,
                         backends: list[Literal["cpu", "cpu-compile", "eager-npu", "triton-npu", "af-legacy", "af-mlir"]] | None = None,
                         config: str | None = None, action: Literal["submit", "list", "status"] = "submit",
                         run: Annotated[int, Field(ge=1)] | None = None, full: bool = False) -> CallToolResult:
        """submit (default) runs replay; list/status read existing runs without submitting.
        status accepts run (omitted selects latest) and full; list accepts neither.
        Run afx fuzz replay using the current AFX queue; specify exactly one of seed or local seeds_file.
        Every call starts a new AFXX run in request_id, without a deployment reference.
        backends selects one or more targets; omitted defaults to CPU + AF-MLIR.
        Uses the configured Python/CANN environment; AFX manages devices and concurrency. dump=True enables task diagnostics; results upload by default. no_upload=True uses an isolated local result database, bypasses the client queue and never syncs results.
        Query with afxx_replay(action="list|status"), optionally run.
        Returns request_id, run and submission state; not an MCP operation receipt.
        """
        if action != "submit":
            if seed is not None or seeds_file is not None or dump or no_upload or backends is not None:
                return tool_result(envelope("replay", "INVALID_ARGUMENT", "seed/seeds_file/dump/no_upload/backends require submit"))
            return await group_query("replay", action, request_id, run, full, config)
        if run is not None or full:
            return tool_result(envelope("replay", "INVALID_ARGUMENT", "run/full require status"))
        if (seed is None) == (seeds_file is None):
            return tool_result(envelope("replay","INVALID_ARGUMENT","provide exactly one of seed or seeds_file"))
        args = (["--seed",seed] if seed is not None else ["--seeds-file",str(Path(seeds_file).expanduser().resolve())])
        if backends is not None:
            if not backends or len(set(backends)) != len(backends):
                return tool_result(envelope("replay", "INVALID_ARGUMENT", "backends must be nonempty and unique"))
            for backend in backends: args += ["--backend", backend]
        if dump: args += ["--dump"]
        if no_upload: args += ["--no-upload"]
        return await dispatch("replay",args,config,request_id)

    @server.tool()
    async def afxx_job_status(request_id: JobId, config: str | None = None,
                              wait: bool = False, since: str | None = None,
                              timeout: Annotated[float, Field(gt=0, le=50)] | None = None,
                              attempt: str | None = None, fields: list[str] | None = None,
                              task_type: Literal["deploy"] | None = None,
                              run: Annotated[int, Field(ge=1)] | None = None) -> CallToolResult:
        """Query job summary, one attempt (optional fields), or wait for changes.
        attempt and wait are exclusive; fields requires attempt; since/timeout require wait.
        task_type selects a deployment group; run defaults to latest and requires task_type.
        For deploy/replay groups prefer afxx_deploy/afxx_replay action=list/status; this legacy entrypoint remains for execution IDs and compatibility.
        Group queries return compact status without downloading evidence.
        Fields are nonempty dotted field names. Ungrouped terminal replay may download evidence.
        """
        if ((since is not None or timeout is not None) and not wait) or (attempt is not None and wait) or (fields is not None and attempt is None):
            return tool_result(envelope("status", "INVALID_ARGUMENT", "attempt conflicts with wait; fields requires attempt; since/timeout require wait"))
        if attempt is not None and not attempt.strip():
            return tool_result(envelope("status", "INVALID_ARGUMENT", "attempt cannot be empty"))
        if fields is not None and (not fields or not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*", f) for f in fields)):
            return tool_result(envelope("status", "INVALID_ARGUMENT", "fields must be nonempty dotted field names"))
        if run is not None and task_type is None:
            return tool_result(envelope("status", "INVALID_ARGUMENT", "run requires task_type"))
        args = ["--request-id", request_id]
        if task_type is not None: args += ["--type", task_type]
        if run is not None: args += ["--run", str(run)]
        if wait: args += ["--wait", "--timeout", str(timeout if timeout is not None else 30)]
        if since is not None: args += ["--since", since]
        if attempt is not None: args += ["--attempt", attempt]
        if fields is not None: args += ["--fields", ",".join(fields)]
        return await dispatch("status", args, config)

    @server.tool()
    async def afxx_client(action: Literal["status", "start", "stop", "restart", "fuzz-start", "fuzz-stop", "fuzz-status", "retest-start", "retest-stop", "retest-status"],
                          request_id: RequestId | None = None, config: str | None = None,
                          timeout: Timeout | None = None, full: bool = False) -> CallToolResult:
        """Manage the existing unique remote client.
        status returns directly (default timeout 30s), does not prove retest readiness,
        and rejects request_id. start/stop/restart require request_id and return a durable
        invocation receipt; query afxx_operation_status (default timeout 300s).
        Start launches only the daemon. Stop delegates to afx stop and leaves the daemon online.
        Restart waits for shutdown, replaces local execution environment, then restores idle/running and verifies registration.
        Restart reuses the same client and does not submit verify.
        fuzz/retest-start/stop submit independent platform controls for the unique live client.
        They return acceptance, not execution completion; fuzz/retest-status reads platform observations.
        No run_id is required. Workload controls keep the daemon alive and leave the other workload unchanged.
        full includes historical runs; default contains only active runs.
        """
        command = "client " + action.replace("-", " ")
        if action.endswith("status") and request_id is not None:
            return tool_result(envelope(command, "INVALID_ARGUMENT", "client status does not accept request_id"))
        if timeout is None:
            timeout = 30 if action.endswith("status") else 300
        return await dispatch(command, ["--timeout", str(timeout)] + (["--full"] if full else []), config, request_id)

    @server.tool()
    async def afxx_issue(action: Literal["claim", "preview", "release"],
                         issue_id: Annotated[str, Field(pattern=ISSUE_ID_PATTERN)],
                         request_id: RequestId | None = None,
                         request_key: RequestId | None = None,
                         full: bool | None = None, config: str | None = None) -> CallToolResult:
        """Claim an issue, preview its seeds, or release its lease.
        claim requires request_id; release accepts optional request_key; preview accepts full.
        Use afxx_verify for submission, status and waiting. Irrelevant parameters are rejected.
        """
        command = "issue " + action
        supplied = {k for k, v in dict(request_id=request_id, request_key=request_key, full=full).items() if v is not None}
        allowed = {"claim": {"request_id"}, "preview": {"full"}, "release": {"request_key"}}[action]
        required = {"request_id"} if action == "claim" else set()
        if supplied - allowed or required - supplied:
            return tool_result(envelope(command, "INVALID_ARGUMENT",
                f"{action}: missing parameters {sorted(required - supplied)}; irrelevant parameters {sorted(supplied - allowed)}"))
        args = ["--issue-id", issue_id]
        if action == "release":
            return await dispatch(command, args, config, request_key=request_key)
        if action == "claim": args += ["--request-id", request_id]
        if full: args += ["--full"]
        return await dispatch(command, args, config)

    @server.tool()
    async def afxx_verify(action: Literal["submit", "status", "wait", "tasks"],
                          issue_id: Annotated[str, Field(pattern=ISSUE_ID_PATTERN)],
                          round_no: Annotated[int, Field(ge=1, le=999999)] | None = None,
                          request_id: RequestId | None = None,
                          timeout: Annotated[float, Field(gt=0)] | None = None,
                          full: bool | None = None,
                          offset: Annotated[int, Field(ge=0)] | None = None,
                          limit: Annotated[int, Field(ge=1, le=100)] | None = None,
                          task_id: Annotated[int, Field(ge=1)] | None = None,
                          status: str | None = None, result: str | None = None,
                          function_status: str | None = None, fail_stage: str | None = None,
                          config: str | None = None) -> CallToolResult:
        """Submit, inspect or wait for platform verification and its associated regression.
        submit requires repair request_id; uses the currently installed NPU package, returns an operation receipt.
        status requires round_no; returns platform states, task counts and non-pass seeds; full expands tasks.
        wait requires round_no and request_id (local operation key); polls every 120s without renewing leases.
        It returns on failure/invalid/cancelled, attention or completion; skip alone continues. Optional timeout.
        submit/wait receipts are queried with afxx_operation_status.
        tasks requires round_no; filters status/result/function_status/fail_stage by exact value,
        paginates with offset/limit (default 0/20), optionally selects task_id. full expands only that page.
        Each task's exec_uuid identifies its latest linked target-backend execution; null means no linked execution.
        Use non-null UUIDs with afxx_case_execution (exec_uuids for batch). Never replace null with latest seed history.
        Parameters belonging to other actions are rejected.
        """
        command = "verify " + action
        values = dict(round_no=round_no, request_id=request_id, timeout=timeout, full=full,
                      offset=offset, limit=limit, task_id=task_id, status=status, result=result,
                      function_status=function_status, fail_stage=fail_stage)
        supplied = {k for k, v in values.items() if v is not None}
        allowed = {"submit": {"request_id"}, "status": {"round_no", "full"},
                   "wait": {"round_no", "request_id", "timeout"},
                   "tasks": {"round_no", "full", "offset", "limit", "task_id", "status", "result", "function_status", "fail_stage"}}[action]
        required = {"request_id"} if action == "submit" else {"round_no", "request_id"} if action == "wait" else {"round_no"}
        if supplied - allowed or required - supplied:
            return tool_result(envelope(command, "INVALID_ARGUMENT",
                f"{action}: missing parameters {sorted(required - supplied)}; irrelevant parameters {sorted(supplied - allowed)}"))
        args = ["--issue-id", issue_id]
        for key, value in values.items():
            if value is None or key == "request_id": continue
            if key == "full":
                if value: args += ["--full"]
            else: args += ["--" + key.replace("_", "-"), str(value)]
        return await dispatch(command, args, config, request_id)

    @server.tool()
    async def afxx_case_execution(exec_uuid: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")] | None = None,
                                   config: str | None = None, full: bool = False,
                                   section: Literal["logs", "ascir", "diagnostics"] | None = None,
                                   offset: Annotated[int, Field(ge=0)] | None = None,
                                   limit: Annotated[int, Field(ge=1, le=65536)] | None = None,
                                   exec_uuids: Annotated[list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")]], Field(min_length=1, max_length=20)] | None = None) -> CallToolResult:
        """Read summary first, including available_sections and shape/error truncation flags.
        Supply exactly one of exec_uuid (single response) or exec_uuids (1..20, up to 4 concurrent reads).
        Batch items preserve input order and each has exec_uuid/ok/data/error; failures do not abort peers.
        Duplicate IDs share one HTTP read but retain their input positions. Check failed and each item.ok.
        Section/full/offset/limit apply to every item. Batch envelope success does not mean every read succeeded.
        Fetch a section only for missing evidence; offset/limit page characters (default 8192).
        Follow next_offset until null; concatenate JSON section content before parsing.
        full is a troubleshooting fallback, exclusive with section; never needed for progress.
        Platform log truncation still applies. This query does not contact the NPU.
        """
        if (exec_uuid is None) == (exec_uuids is None):
            return tool_result(envelope("case execution", "INVALID_ARGUMENT", "supply exactly one of exec_uuid or exec_uuids"))
        args = ["--exec-uuid", exec_uuid] if exec_uuid is not None else ["--exec-uuids", *exec_uuids]
        if full: args += ["--full"]
        if section is not None: args += ["--section", section]
        if offset is not None: args += ["--offset", str(offset)]
        if limit is not None: args += ["--limit", str(limit)]
        return await dispatch("case execution", args, config)

    @server.tool()
    async def afxx_evidence_list(request_id: RequestId, offset: Annotated[int, Field(ge=0)] = 0,
                                 run: Annotated[int, Field(ge=1)] | None = None,
                                 config: str | None = None) -> CallToolResult:
        """List remote replay evidence and failure associations. offset is a file-list cursor.
        Select by request_id/run; omitted run means latest. Pin the returned run for pagination.
        Requires the configured NPU connection; does not start replay or generate missing dumps.
        """
        args = ["--request-id", request_id, "--offset", str(offset)]
        if run is not None: args += ["--run", str(run)]
        return await dispatch("evidence list", args, config)

    @server.tool()
    async def afxx_evidence_read(request_id: RequestId, path: str,
                                 offset: Annotated[int, Field(ge=0)] = 0,
                                 limit: Annotated[int, Field(ge=1, le=65536)] = 8192,
                                 sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None,
                                 run: Annotated[int, Field(ge=1)] | None = None,
                                 config: str | None = None) -> CallToolResult:
        """Read a remote artifact from evidence list in byte-sized pages.
        Select by request_id/run; omitted run means latest. Reuse the run returned by evidence list.
        path is the absolute remote path, never a local path. Reuse sha256 from a previous
        read to reject changed content. CLI enforces allowed evidence roots and symlink restrictions.
        """
        if not path.startswith("/") or ".." in path.split("/"):
            return tool_result(envelope("evidence read", "INVALID_ARGUMENT", "path must be absolute without parent traversal"))
        args = ["--request-id", request_id, "--path", path, "--offset", str(offset), "--limit", str(limit)]
        if run is not None: args += ["--run", str(run)]
        if sha256 is not None:
            args += ["--sha256", sha256]
        return await dispatch("evidence read", args, config)

    @server.tool()
    async def afxx_case(action: Literal["spec", "history", "compare"], case_key: str | None = None,
                        after: Annotated[int, Field(ge=0)] | None = None,
                        limit: Annotated[int, Field(ge=1, le=200)] | None = None,
                        config: str | None = None,
                        exec_uuids: Annotated[list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")]], Field(min_length=2, max_length=2)] | None = None,
                        full: bool | None = None) -> CallToolResult:
        """Read a case's saved graph spec or execution history. Read-only, no NPU required.
        spec/history require case_key. spec returns graph metadata and rejects pagination parameters.
        compare requires two distinct exec_uuids (left, right), rejects case_key/after/limit.
        It returns structured environment, coverage, saved ASCIR construction and result differences.
        Missing evidence is unknown, not zero coverage. full expands normalized snapshots, never raw logs/source.
        Graph summaries describe saved construction, not final fused kernels.
        history defaults to 10 compact executions; full=True returns the complete current page. Pass next_cursor as after.
        Each execution has its own env summary (torch_npu, afx, autofuse_binary, etc.); never share it across rows.
        Use these environments to select records for compare; missing fields remain unknown.
        """
        command = "case " + action
        if action == "compare":
            if exec_uuids is None or len(set(exec_uuids)) != 2 or case_key is not None or after is not None or limit is not None:
                return tool_result(envelope(command, "INVALID_ARGUMENT", "compare requires two distinct exec_uuids; case_key/after/limit are not accepted"))
            args = ["--exec-uuids", *exec_uuids]
            if full: args += ["--full"]
            return await dispatch(command, args, config)
        if not case_key or exec_uuids is not None or (action == "spec" and full is not None):
            return tool_result(envelope(command, "INVALID_ARGUMENT", "spec/history require case_key; exec_uuids is compare-only and full is not accepted by spec"))
        if action == "spec" and (after is not None or limit is not None):
            return tool_result(envelope(command, "INVALID_ARGUMENT", "spec does not accept after/limit"))
        args = ["--case-key", case_key]
        if action == "history":
            args += ["--limit", str(limit if limit is not None else 10)]
            if after is not None: args += ["--after", str(after)]
            if full: args += ["--full"]
        return await dispatch(command, args, config)

    # Reject removed/unknown issue parameters instead of silently ignoring them.
    issue_tool = server._tool_manager.get_tool("afxx_issue")
    issue_model = issue_tool.fn_metadata.arg_model
    issue_model.model_config["extra"] = "forbid"
    issue_model.model_rebuild(force=True)
    issue_tool.parameters = issue_model.model_json_schema()
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(prog="afxx mcp", description=__doc__)
    parser.add_argument("--config", help="default workflow configuration path")
    args = parser.parse_args(argv)
    create_server(args.config).run(transport="stdio")


if __name__ == "__main__":
    main()
