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
from afxx.common import ISSUE_ID_PATTERN
from afxx.config import default_config_path, valid_env_name
from afxx.testing import TestModule

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent

Command = Literal[
    "env init",
    "env update",
    "env sync",
    "env check",
    "test",
    "test list",
    "test status",
    "test wait",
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
    "client shutdown",
    "client restart",
    "client fuzz start",
    "client fuzz stop",
    "client fuzz status",
    "client retest start",
    "client retest stop",
    "client retest status",
    "doctor",
    "env status",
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
    "issue submit-summary",
    "case execution",
    "case compare",
    "replay evidence list",
    "replay evidence fetch",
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


LONG_COMMANDS = {"test wait", "deploy wait", "verify wait", "env init", "env update", "env sync", "deploy", "test",
                 "client start", "client stop", "client shutdown", "client restart", "client fuzz start", "client fuzz stop", "client retest start", "client retest stop", "verify submit"}
OperationId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,128}$")]
WorkflowId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,128}$")]
Timeout = Annotated[float, Field(gt=0, le=3600)]


def envelope(command, code, message):
    return {"schema_version":1, "ok":False, "command":command, "data":None,
            "error":{"code":code,"message":message}}


def tool_result(payload, code=0):
    from afxx.business_status import enrich, mcp_next_query
    payload = mcp_next_query(enrich(payload))
    failed = code != 0 or not payload["ok"]
    summary = f"{str(payload.get('command') or 'AFXX')[:80]}：调用{'失败' if failed else '成功'}。"
    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("state"), str):
        summary += f" state={data['state'][:64]}。"
    business = payload.get("summary")
    if isinstance(business, dict):
        summary += f" outcome={business['outcome']} terminal={str(business['terminal']).lower()}。"
    error = payload.get("error")
    if failed and isinstance(error, dict):
        summary += f" {str(error.get('code') or 'ERROR')[:64]}："
        message = str(error.get("message") or "")
        summary += message[:240] + ("…（错误摘要已截断）" if len(message) > 240 else "")
    summary += " 完整结果见 structuredContent；调用成功不代表任务完成或用例通过。"
    return CallToolResult(content=[TextContent(type="text", text=summary)],
                          structuredContent=payload, isError=failed)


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
    if command in ("env init", "env update", "deploy", "test") and "--detach" not in clean:
        clean.append("--detach")
    return ["--config", path, *clean], path


def create_server(default_config=None):
    server = FastMCP("AFXX", instructions=(
        "Use env_name to select an alias in environments for all calls in a workflow. Prefer typed tools; afxx_run is for commands without a typed tool. env update accepts explicit --afx VERSION|latest, --torch-npu DATE|latest, --torch VERSION, --triton-ascend [VERSION|latest], --cann DATE|latest [--ops], --tf and --agent-cli; at least one component selector is required. --ops requires --cann. Optional --save-config writes resolved versions to the submitted config on successful status completion. Read afxx_help before constructing unfamiliar CLI arguments. Long commands return a local "
        "invocation receipt: query afxx_operation_status with the returned operation_id for the CLI result. env init/update/sync allocate IDs automatically; env check returns directly without a receipt. Do not supply workflow_id or operation_id for env commands. "
        "A completed invocation is not necessarily a completed remote job. Use afxx_run(command='env status', arguments=['--job-id', ID]) for environment tasks; use business status tools such as "
        "afxx_verify(action=status) next. Replay returns workflow_id/run directly; query replay status, not operation_status. Disconnecting does not cancel a submitted invocation. "
        "Deploy wait supports blocking=True with wait_timeout up to 300 seconds; resume the same operation_id and request after call timeout. Restart and verify remain separate explicit actions."))

    async def dispatch(command, arguments=None, config=None, workflow_id=None, request_key=None, operation_id=None, *, env_name=None):
        if env_name is not None and not valid_env_name(env_name):
            return tool_result(envelope(command, "INVALID_ARGUMENT", "invalid environment alias"))
        argv = ([env_name] if env_name is not None else []) + command.split()
        arguments = list(arguments or [])
        keyed = command in ("issue claim", "issue release", "issue submit-summary")
        if request_key is not None:
            if not keyed:
                return tool_result(envelope(command, "INVALID_ARGUMENT", "request_key only applies to issue claim/release/submit-summary"))
            keys = [arguments[i+1] if i+1 < len(arguments) else "" for i,a in enumerate(arguments) if a == "--request-key"]
            keys += [a.split("=", 1)[1] for a in arguments if a.startswith("--request-key=")]
            if any(key != request_key for key in keys):
                return tool_result(envelope(command, "REQUEST_CONFLICT", "tool and CLI request_key differ"))
            if not keys:
                arguments += ["--request-key", request_key]
        if command == "env update" and not any(arg.split("=", 1)[0] in
                {"--afx", "--torch-npu", "--torch", "--triton-ascend", "--cann", "--ops", "--tf", "--agent-cli"} for arg in arguments):
            return tool_result(envelope(command, "INVALID_ARGUMENT", "请指定具体组件：--afx、--torch-npu、--torch、--triton-ascend、--cann、--ops、--tf 或 --agent-cli；例如 afxx env update --afx"))
        environment_command = command in ("env init", "env update", "env sync", "env check")
        current_verify = command == "verify submit" and not any(
            arg in ("--job-id", "--job") or arg.startswith(("--job-id=", "--job=")) for arg in arguments)
        grouped = command in {"test", "test list", "test status", "test wait", "deploy", "deploy list", "deploy status", "deploy wait",
                              "replay", "replay list", "replay status",
                              "replay evidence list", "replay evidence fetch"}
        if not grouped and (workflow_id is not None or any(a.split("=", 1)[0] == "--workflow-id" for a in arguments)):
            return tool_result(envelope(command, "INVALID_ARGUMENT", "workflow_id only selects a repair workflow"))
        if operation_id is not None and (environment_command or command not in LONG_COMMANDS or command in ("deploy", "test") or current_verify):
            return tool_result(envelope(command, "INVALID_ARGUMENT", "operation_id is only supplied for client lifecycle, legacy verify submit and wait operations; other receipts are allocated automatically"))
        if any(a.split("=", 1)[0] in {"--request-id", "--operation-id"} for a in arguments):
            return tool_result(envelope(command, "INVALID_ARGUMENT", "use --workflow-id for workflows; operation_id is an MCP parameter"))
        if grouped:
            keys = [arguments[i+1] if i+1 < len(arguments) else "" for i,a in enumerate(arguments) if a == "--workflow-id"]
            keys += [a.split("=", 1)[1] for a in arguments if a.startswith("--workflow-id=")]
            if workflow_id is None and keys:
                workflow_id = keys[0]
            if any(key != workflow_id for key in keys):
                return tool_result(envelope(command, "REQUEST_CONFLICT", "tool and CLI workflow_id differ"))
            if workflow_id is not None and not keys:
                arguments += ["--workflow-id", workflow_id]
        if command in ("deploy", "test") and workflow_id is None:
            return tool_result(envelope(command, "INVALID_ARGUMENT", "submission requires workflow_id"))
        if command in LONG_COMMANDS and not environment_command and command not in ("deploy", "test") and not current_verify and operation_id is None:
            return tool_result(envelope(command, "INVALID_ARGUMENT", "long MCP commands require operation_id for recovery"))
        try:
            args, path = prepare(command, arguments, config, default_config)
        except ValueError as error:
            return tool_result(envelope(command, "CONFIG_CONFLICT", str(error)))
        if command in LONG_COMMANDS:
            try:
                receipt_id = uuid.uuid4().hex if command in ("deploy", "test") or current_verify else operation_id
                payload = mcp_operations.submit(command, [*argv, *args], path, receipt_id)
                if command in ("deploy", "test") and payload.get("ok"):
                    payload["data"]["workflow_id"] = workflow_id
            except (OSError, ValueError) as error:
                return tool_result(envelope(command,"OPERATION_STORAGE_ERROR",str(error)))
            return tool_result(payload)
        code, output = await invoke([*argv, *args])
        try:
            payload = json.loads(output)
            if not isinstance(payload, dict) or type(payload.get("ok")) is not bool:
                raise ValueError("invalid CLI envelope")
        except (ValueError, TypeError):
            payload = envelope(command,"CLI_PROTOCOL_ERROR", "CLI returned no valid workflow envelope")
        return tool_result(payload,code)

    @server.tool()
    async def afxx_help(command: Command | Literal["config init", "issue", "config", "replay evidence", "client", "case", "platform", "retest", "env"] | None = None) -> str:
        """Read CLI help without loading config or contacting the NPU."""
        _, output = await invoke((command.split() if command else []) + ["--help"])
        return output

    @server.tool()
    async def afxx_run(command: Command, arguments: list[str] | None = None,
                       config: str | None = None, env_name: str | None = None, workflow_id: WorkflowId | None = None,
                       operation_id: OperationId | None = None, request_key: WorkflowId | None = None) -> CallToolResult:
        """Fallback for commands without a dedicated typed tool; use afxx_help for arguments.
        config init is CLI-only; initialize configuration in a terminal before using MCP.
        release/submit-summary accept optional request_key, never workflow_id.
        Arguments are tokens, never shell code. Short commands return the CLI envelope directly.
        For env sync first use --dry-run; show versions and package time, then obtain user confirmation before --confirm-package. Never auto-confirm.
        Long commands: env init/update/sync, deploy, test, client start/stop/shutdown/restart, verify submit.
        Long commands return an invocation receipt; query afxx_operation_status.
        env init/update/sync allocate IDs automatically; env check returns the result directly. env commands reject workflow_id/operation_id; deploy/test require workflow_id; verify submit uses issue_id and the installed package; client lifecycle and wait commands require operation_id.
        Conflicting explicit config paths are rejected; server config is only a default.
        """
        return await dispatch(command, arguments, config, workflow_id, request_key, operation_id, env_name=env_name)

    @server.tool()
    async def afxx_operation_status(operation_id: OperationId, full: bool = False) -> CallToolResult:
        """Read durable local invocation state, with a compact result when completed; full=True is a troubleshooting fallback for the original CLI envelope, never needed for progress.
        No cancellation or resubmission. Works after MCP reconnect on this machine/account.
        data.state describes the local operation; data.result.data.state describes the remote/business result.
        Preserve result.ok/error checks; use result workflow_id/run or issue_id/round_no to track execution.
        """
        return tool_result(mcp_operations.status(operation_id, full=full))

    async def group_query(kind, action, workflow_id, run, full, config, *, env_name):
        if action == "list" and (run is not None or full):
            return tool_result(envelope(kind + " list", "INVALID_ARGUMENT", "run/full require status"))
        args = ["--workflow-id", workflow_id]
        if run is not None: args += ["--run", str(run)]
        if full: args += ["--full"]
        return await dispatch(kind + " " + action, args, config, env_name=env_name)

    @server.tool()
    async def afxx_test(workflow_id: WorkflowId, action: Literal["submit", "list", "status"] = "submit",
                        source: str | None = None, module: TestModule | None = None,
                        suite: Literal["all", "ut", "st"] | None = None, dry_run: bool = False,
                        run: int | None = None, full: bool = False, config: str | None = None, env_name: str | None = None) -> CallToolResult:
        """Run run_autofuse_test.sh in the configured NPU environment, without installation or result upload.
        submit snapshots source and returns an operation_id; query operation_status for workflow_id/run,
        then afxx_test_wait for the test outcome (blocking=True avoids repeated status polling). Configured toolchain and adaptive/configured jobs are reused.
        Submit requires module. all is the repository's non-MLIR aggregate.
        suite defaults to all suites supported by the selected module; explicit unsupported suites are rejected.
        source overrides local.source_dir only for this run. Each submission allocates a new test run.
        Script success is not an individual-test pass/skip count; inspect logs for detailed coverage.
        """
        if action != "submit":
            if source is not None or module is not None or suite is not None or dry_run:
                return tool_result(envelope("test", "INVALID_ARGUMENT", "source/module/suite/dry_run require submit"))
            return await group_query("test", action, workflow_id, run, full, config, env_name=env_name)
        if run is not None or full:
            return tool_result(envelope("test", "INVALID_ARGUMENT", "run/full require status"))
        if module is None:
            return tool_result(envelope("test", "INVALID_ARGUMENT", "submit requires module"))
        args = []
        if source is not None: args += ["--source", source]
        args += ["--module", module]
        if suite is not None: args += ["--suite", suite]
        if dry_run: args += ["--dry-run"]
        return await dispatch("test", args, config, workflow_id, env_name=env_name)

    @server.tool()
    async def afxx_deploy(workflow_id: WorkflowId, source: str | None = None,
                          config: str | None = None, env_name: str | None = None, dry_run: bool = False, ignore_client: bool = False,
                          force: bool = False, clean: bool = False,
                          ci_package: bool = False, confirm_package: str | None = None,
                          action: Literal["submit", "list", "status"] = "submit",
                          run: Annotated[int, Field(ge=1)] | None = None, full: bool = False) -> CallToolResult:
        """submit (default) creates a new deploy run; list/status read existing runs.
        status accepts run (omitted selects latest) and full; list accepts neither. Return a local invocation receipt.
        Query operation_status with its ID, then afxx_deploy(action="list|status") with the group workflow_id.
        source overrides local.source_dir for this deploy only (for example a worktree).
        Deployment records do not select the package used by replay or verify.
        By default stop and restore the unique compatible client around installation.
        force resyncs source and rebuilds; clean deletes remote source/build and rebuilds.
        ci_package selects the fixed PR 3175 package without building source. First use ci_package=True
        with dry_run=True to inspect
        ci_package (OBS update time, URL, ETag); obtain user confirmation before repeating with
        confirm_package=<returned ci_package.confirmation> and dry_run=False. Never auto-confirm a preview.
        ignore_client skips lifecycle coordination, but never bypasses library occupancy checks.
        """
        if action != "submit":
            if source is not None or dry_run or ignore_client or force or clean or ci_package or confirm_package is not None:
                return tool_result(envelope("deploy", "INVALID_ARGUMENT", "source/dry_run/ignore_client/force/clean require submit"))
            return await group_query("deploy", action, workflow_id, run, full, config, env_name=env_name)
        if run is not None or full:
            return tool_result(envelope("deploy", "INVALID_ARGUMENT", "run/full require status"))
        args = ["--dry-run"] if dry_run else []
        if ci_package:
            args += ["--ci-package"]
        if confirm_package is not None:
            args += ["--confirm-package", confirm_package]
        if source is not None:
            args += ["--source", source]
        if force:
            args += ["--force"]
        if clean:
            args += ["--clean"]
        if ignore_client:
            args += ["--ignore-client"]
        return await dispatch("deploy",args,config,workflow_id, env_name=env_name)

    async def wait_for_group(command, workflow_id, operation_id, run, timeout, config, blocking, wait_timeout, *, env_name):
        args = ["--workflow-id", workflow_id]
        if run is not None:
            args += ["--run", str(run)]
        if timeout is not None:
            args += ["--timeout", str(timeout)]
        receipt = await dispatch(command, args, config, operation_id=operation_id, env_name=env_name)
        if blocking and not receipt.isError:
            try:
                payload = await mcp_operations.wait(operation_id, wait_timeout, receipt.structuredContent)
            except (OSError, ValueError) as error:
                return tool_result(envelope(command, "OPERATION_STORAGE_ERROR", str(error)))
            return tool_result(payload)
        return receipt

    @server.tool()
    async def afxx_deploy_wait(workflow_id: WorkflowId, operation_id: OperationId,
                               run: Annotated[int, Field(ge=1)] | None = None,
                               timeout: Annotated[float, Field(gt=0)] | None = None,
                               config: str | None = None, env_name: str | None = None,
                               blocking: bool = False,
                               wait_timeout: Annotated[float, Field(gt=0, le=300, allow_inf_nan=False)] = 300) -> CallToolResult:
        """Wait for a fixed deploy run in a durable local worker (background by default).
        blocking=True waits for this receipt up to wait_timeout seconds (maximum 300).
        Completion returns the receipt with its result; call timeout returns the same operation_id.
        Resume with the same operation_id and identical workflow/run/config/timeout arguments;
        blocking and wait_timeout may change without creating another worker.
        timeout limits the CLI waiter lifetime, not this MCP call; omit it to keep the worker waiting.
        Unknown state returns immediately for recovery. Disconnect never cancels deployment or worker.
        Omitted run selects latest once when the worker starts. Check the business result, not only completed.
        """
        return await wait_for_group("deploy wait", workflow_id, operation_id, run, timeout, config, blocking, wait_timeout, env_name=env_name)

    @server.tool()
    async def afxx_test_wait(workflow_id: WorkflowId, operation_id: OperationId,
                               run: Annotated[int, Field(ge=1)] | None = None,
                               timeout: Annotated[float, Field(gt=0)] | None = None,
                               config: str | None = None, env_name: str | None = None,
                               blocking: bool = False,
                               wait_timeout: Annotated[float, Field(gt=0, le=300, allow_inf_nan=False)] = 300) -> CallToolResult:
        """Wait for a fixed test run in a durable local worker (background by default).
        blocking=True waits for this receipt up to wait_timeout seconds (maximum 300).
        Completion returns the receipt with its result; call timeout returns the same operation_id.
        Resume with the same operation_id and identical workflow/run/config/timeout arguments;
        blocking and wait_timeout may change without creating another worker.
        timeout limits the CLI waiter lifetime, not this MCP call; omit it to keep the worker waiting.
        Unknown state returns immediately for recovery. Disconnect never cancels test or worker.
        Omitted run selects latest once when the worker starts. Check the business result, not only completed.
        """
        return await wait_for_group("test wait", workflow_id, operation_id, run, timeout, config, blocking, wait_timeout, env_name=env_name)

    @server.tool()
    async def afxx_replay(workflow_id: WorkflowId, seed: str | None = None,
                         seeds_file: str | None = None, dump: bool = False, no_upload: bool = False,
                         backends: list[Literal["cpu", "cpu-compile", "eager-npu", "triton-npu", "af-legacy", "af-mlir"]] | None = None,
                         config: str | None = None, env_name: str | None = None, action: Literal["submit", "list", "status"] = "submit",
                         run: Annotated[int, Field(ge=1)] | None = None, full: bool = False,
                         attempt: str | None = None, fields: list[str] | None = None) -> CallToolResult:
        """submit (default) runs replay; list/status read existing runs without submitting.
        status accepts run (omitted selects latest), full or attempt with optional fields.
        attempt reads one saved AFX attempt without downloading evidence; full and attempt are exclusive.
        list/submit reject attempt/fields.
        Submit one afx replay batch to the client shared retest queue; specify exactly one of seed or local seeds_file.
        Every call starts a new AFXX run in workflow_id, without a deployment reference.
        For submit, specify one or more unique targets in backends.
        AFX executes using the client registered environment, devices and concurrency. dump=True enables task diagnostics for this run only (default False); upload follows client configuration. no_upload=True keeps a separate result database and disables upload without bypassing the client retest scheduler.
        Query with afxx_replay(action="list|status"), optionally run.
        Returns workflow_id, run and submission state; not an MCP operation receipt.
        """
        if (attempt is not None or fields is not None) and action != "status":
            return tool_result(envelope("replay", "INVALID_ARGUMENT", "attempt/fields require status"))
        if fields is not None and (attempt is None or not fields or not all(
                re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*", key) for key in fields)):
            return tool_result(envelope("replay status", "INVALID_ARGUMENT", "fields requires attempt and dotted field names"))
        if attempt is not None and (not attempt.strip() or full):
            return tool_result(envelope("replay status", "INVALID_ARGUMENT", "nonempty attempt and full are mutually exclusive"))
        if action != "submit":
            if seed is not None or seeds_file is not None or dump or no_upload or backends is not None:
                return tool_result(envelope("replay", "INVALID_ARGUMENT", "seed/seeds_file/dump/no_upload/backends require submit"))
            if attempt is not None:
                args = ["--workflow-id", workflow_id, "--attempt", attempt]
                if run is not None: args += ["--run", str(run)]
                if fields is not None: args += ["--fields", ",".join(fields)]
                return await dispatch("replay status", args, config, env_name=env_name)
            return await group_query("replay", action, workflow_id, run, full, config, env_name=env_name)
        if run is not None or full:
            return tool_result(envelope("replay", "INVALID_ARGUMENT", "run/full require status"))
        if (seed is None) == (seeds_file is None):
            return tool_result(envelope("replay","INVALID_ARGUMENT","provide exactly one of seed or seeds_file"))
        args = (["--seed",seed] if seed is not None else ["--seeds-file",str(Path(seeds_file).expanduser().resolve())])
        if not backends or len(set(backends)) != len(backends):
            return tool_result(envelope("replay", "INVALID_ARGUMENT", "submit requires a nonempty list of unique backends"))
        for backend in backends: args += ["--backend", backend]
        if dump: args += ["--dump"]
        if no_upload: args += ["--no-upload"]
        return await dispatch("replay",args,config,workflow_id, env_name=env_name)

    @server.tool()
    async def afxx_client(action: Literal["status", "start", "stop", "shutdown", "restart", "fuzz-start", "fuzz-stop", "fuzz-status", "retest-start", "retest-stop", "retest-status"],
                          operation_id: OperationId | None = None, config: str | None = None, env_name: str | None = None,
                          timeout: Timeout | None = None, full: bool = False) -> CallToolResult:
        """Manage the existing unique remote client.
        status returns directly (default timeout 30s), does not prove retest readiness,
        and rejects operation_id. start/stop/shutdown/restart require operation_id and return a durable
        invocation receipt; query afxx_operation_status (default timeout 300s).
        Start launches only the daemon. Stop delegates to afx stop and leaves the daemon online.
        Shutdown drains execution, stops daemon/supervisor and confirms exit; timeout never force-kills.
        Restart waits for shutdown, replaces local execution environment, then restores idle/running and verifies registration.
        Restart reuses the same client and does not submit verify.
        fuzz/retest-start/stop submit independent platform controls for the unique live client.
        They return acceptance, not execution completion; fuzz/retest-status reads platform observations.
        No run_id is required. Workload controls keep the daemon alive and leave the other workload unchanged.
        full includes historical runs; default contains only active runs.
        """
        command = "client " + action.replace("-", " ")
        if action.endswith("status") and operation_id is not None:
            return tool_result(envelope(command, "INVALID_ARGUMENT", "client status does not accept operation_id"))
        if timeout is None:
            timeout = 30 if action.endswith("status") else 300
        return await dispatch(command, ["--timeout", str(timeout)] + (["--full"] if full else []), config, operation_id=operation_id, env_name=env_name)

    @server.tool()
    async def afxx_issue(action: Literal["claim", "preview", "release"],
                         issue_id: Annotated[str, Field(pattern=ISSUE_ID_PATTERN)],
                         request_key: WorkflowId | None = None,
                         full: bool | None = None, config: str | None = None, env_name: str | None = None) -> CallToolResult:
        """Claim an issue, preview its seeds, or release its lease.
        claim requires request_key; release accepts optional request_key; preview accepts full.
        Use afxx_verify for submission, status and waiting. Irrelevant parameters are rejected.
        """
        command = "issue " + action
        supplied = {k for k, v in dict(request_key=request_key, full=full).items() if v is not None}
        allowed = {"claim": {"request_key"}, "preview": {"full"}, "release": {"request_key"}}[action]
        required = {"request_key"} if action == "claim" else set()
        if supplied - allowed or required - supplied:
            return tool_result(envelope(command, "INVALID_ARGUMENT",
                f"{action}: missing parameters {sorted(required - supplied)}; irrelevant parameters {sorted(supplied - allowed)}"))
        args = ["--issue-id", issue_id]
        if action == "release":
            return await dispatch(command, args, config, request_key=request_key, env_name=env_name)
        if action == "claim": args += ["--request-key", request_key]
        if full: args += ["--full"]
        return await dispatch(command, args, config, env_name=env_name)

    @server.tool()
    async def afxx_verify(action: Literal["submit", "status", "wait"],
                          issue_id: Annotated[str, Field(pattern=ISSUE_ID_PATTERN)],
                          round_no: Annotated[int, Field(ge=1, le=999999)] | None = None,
                          operation_id: OperationId | None = None,
                          timeout: Annotated[float, Field(gt=0)] | None = None,
                          full: bool | None = None,
                          non_pass: bool | None = None,
                          config: str | None = None, env_name: str | None = None) -> CallToolResult:
        """Submit, inspect or wait for platform verification and its associated regression.
        submit uses issue_id and the currently installed NPU package; receipts are reused by issue, lease and package identity. Returns an operation receipt.
        status requires round_no; returns platform states, task counts, non-pass seeds and compact tasks with exec_uuid; full expands task details.
        non_pass keeps nonempty result != pass (including skip/invalid), or result-less invalid/cancelled tasks.
        Pending/running tasks without results are excluded; whole-round states/counts are preserved; source and execution_missing mark provenance and missing UUIDs.
        wait requires round_no and operation_id (local operation key); polls every 120s without renewing leases.
        It returns on failure/invalid/cancelled, attention or completion; skip alone continues. Optional timeout.
        submit/wait receipts are queried with afxx_operation_status.
        Each task's exec_uuid identifies its latest linked target-backend execution; null means no linked execution.
        Use non-null UUIDs with afxx_case_execution (exec_uuids for batch). Never replace null with latest seed history.
        Parameters belonging to other actions are rejected.
        """
        command = "verify " + action
        values = dict(round_no=round_no, operation_id=operation_id, timeout=timeout, full=full, non_pass=non_pass)
        supplied = {k for k, v in values.items() if v is not None}
        allowed = {"submit": set(), "status": {"round_no", "full", "non_pass"},
                   "wait": {"round_no", "operation_id", "timeout"}}[action]
        required = set() if action == "submit" else {"round_no", "operation_id"} if action == "wait" else {"round_no"}
        if supplied - allowed or required - supplied:
            return tool_result(envelope(command, "INVALID_ARGUMENT",
                f"{action}: missing parameters {sorted(required - supplied)}; irrelevant parameters {sorted(supplied - allowed)}"))
        args = ["--issue-id", issue_id]
        for key, value in values.items():
            if value is None or key == "operation_id": continue
            if key in ("full", "non_pass"):
                if value: args += ["--" + key.replace("_", "-")]
            else: args += ["--" + key.replace("_", "-"), str(value)]
        return await dispatch(command, args, config, operation_id=operation_id, env_name=env_name)

    @server.tool()
    async def afxx_case_execution(exec_uuid: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")] | None = None,
                                   config: str | None = None, env_name: str | None = None, full: bool = False,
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
        return await dispatch("case execution", args, config, env_name=env_name)

    @server.tool()
    async def afxx_evidence_list(workflow_id: WorkflowId, offset: Annotated[int, Field(ge=0)] = 0,
                                 run: Annotated[int, Field(ge=1)] | None = None,
                                 config: str | None = None, env_name: str | None = None, full: bool = False, path: str | None = None) -> CallToolResult:
        """Browse one level of evidence directories; path selects a child directory.
        Directory nodes count supported files recursively; files show name and size.
        Join root path and entry name for fetch or further browsing. Full returns file details, exclusion reasons and deduplicated associations.
        Default returns all entries at the current level, with subdirectories collapsed.
        Nonzero offset requires full; continue full pages when next_offset is present.
        Pin workflow_id/run. Does not start replay or generate missing dumps.
        """
        args = ["--workflow-id", workflow_id, "--offset", str(offset)]
        if run is not None: args += ["--run", str(run)]
        if full: args += ["--full"]
        if path is not None: args += ["--path", path]
        return await dispatch("replay evidence list", args, config, env_name=env_name)

    @server.tool()
    async def afxx_evidence_fetch(workflow_id: WorkflowId, path: str,
                                  run: Annotated[int, Field(ge=1)] | None = None,
                                  max_bytes: Annotated[int, Field(ge=1)] = 536870912,
                                  max_files: Annotated[int, Field(ge=1)] = 10000,
                                  config: str | None = None, env_name: str | None = None) -> CallToolResult:
        """Fetch a diagnostic file or directory into /tmp/afxx-evidence.
        Includes text and tensor artifacts, preserving relative paths; excludes symlinks,
        credentials, locks and unsupported binary artifacts. Limits are checked before transfer.
        Returns local path, manifest path, counts and cache reuse; inspect files locally.
        The manifest records SHA256, provenance and skipped files. Pin the selected run.
        """
        if not path.startswith("/") or ".." in path.split("/"):
            return tool_result(envelope("replay evidence fetch", "INVALID_ARGUMENT", "path must be absolute without parent traversal"))
        args = ["--workflow-id", workflow_id, "--path", path,
                "--max-bytes", str(max_bytes), "--max-files", str(max_files)]
        if run is not None: args += ["--run", str(run)]
        return await dispatch("replay evidence fetch", args, config, env_name=env_name)

    @server.tool()
    async def afxx_case(action: Literal["spec", "history", "compare"], case_key: str | None = None,
                        after: Annotated[int, Field(ge=0)] | None = None,
                        limit: Annotated[int, Field(ge=1, le=200)] | None = None,
                        config: str | None = None, env_name: str | None = None,
                        exec_uuids: Annotated[list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")]], Field(min_length=2, max_length=2)] | None = None,
                        full: bool | None = None,
                        section: Literal["environment", "coverage", "fusion_graphs", "results"] | None = None) -> CallToolResult:
        """Read a case's saved graph spec or execution history. Read-only, no NPU required.
        spec/history require case_key. spec returns graph metadata and rejects pagination parameters.
        compare requires two distinct exec_uuids (left, right), rejects case_key/after/limit.
        Default compare returns section counts and key environment/coverage differences.
        section expands one category; mutually exclusive with full.
        Missing evidence is unknown, not zero coverage. full expands normalized snapshots, never raw logs/source.
        Graph summaries describe saved construction, not final fused kernels.
        history defaults to 10 compact executions; full=True returns the complete current page. Pass next_cursor as after.
        Each execution has its own env summary (torch_npu, afx, autofuse_binary, etc.); never share it across rows.
        Use these environments to select records for compare; missing fields remain unknown.
        """
        command = "case " + action
        if action == "compare":
            if exec_uuids is None or len(set(exec_uuids)) != 2 or case_key is not None or after is not None or limit is not None or (full and section):
                return tool_result(envelope(command, "INVALID_ARGUMENT", "compare requires two distinct exec_uuids; case_key/after/limit are not accepted; full and section are mutually exclusive"))
            args = ["--exec-uuids", *exec_uuids]
            if section: args += ["--section", section]
            if full: args += ["--full"]
            return await dispatch(command, args, config, env_name=env_name)
        if not case_key or exec_uuids is not None or section is not None or (action == "spec" and full is not None):
            return tool_result(envelope(command, "INVALID_ARGUMENT", "spec/history require case_key; exec_uuids/section are compare-only and full is not accepted by spec"))
        if action == "spec" and (after is not None or limit is not None):
            return tool_result(envelope(command, "INVALID_ARGUMENT", "spec does not accept after/limit"))
        args = ["--case-key", case_key]
        if action == "history":
            args += ["--limit", str(limit if limit is not None else 10)]
            if after is not None: args += ["--after", str(after)]
            if full: args += ["--full"]
        return await dispatch(command, args, config, env_name=env_name)

    # Reject removed/unknown parameters instead of silently ignoring them.
    for name in ("afxx_issue", "afxx_verify"):
        tool = server._tool_manager.get_tool(name)
        model = tool.fn_metadata.arg_model
        model.model_config["extra"] = "forbid"
        model.model_rebuild(force=True)
        tool.parameters = model.model_json_schema()
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(prog="afxx mcp", description=__doc__)
    parser.add_argument("--config", help="default workflow configuration path")
    args = parser.parse_args(argv)
    create_server(args.config).run(transport="stdio")


if __name__ == "__main__":
    main()
