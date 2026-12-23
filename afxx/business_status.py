"""Pure business-state summaries shared by CLI, MCP and waiters.

Transport success and local invocation completion are never business verdicts.
"""


TARGET_COMMANDS = {"env", "deploy", "test", "replay", "client", "doctor", "issue", "verify", "case", "platform", "retest"}
RESERVED_NAMES = TARGET_COMMANDS | {"config", "skills", "mcp", "help", "_python_check"}


def split_target(arguments):
    if (len(arguments) >= 2 and arguments[0] not in RESERVED_NAMES
            and not arguments[0].startswith("-") and arguments[1] in TARGET_COMMANDS):
        return arguments[0], arguments[1:]
    return None, arguments


def context_from_arguments(arguments):
    fields = {"--workflow-id": "workflow_id", "--job-id": "job_id", "--job": "job_id",
              "--issue-id": "issue_id", "--round-no": "round_no", "--run": "run", "--config": "config"}
    env_name, arguments = split_target(arguments)
    out = {"env_name": env_name} if env_name else {}
    for index, item in enumerate(arguments):
        option, separator, value = item.partition("=")
        if item in ("--full", "--non-pass"):
            out[item[2:].replace("-", "_")] = True
            continue
        if option not in fields:
            continue
        if not separator:
            value = arguments[index + 1] if index + 1 < len(arguments) else ""
        if not value or value.startswith("--"):
            continue
        key = fields[option]
        if key in ("run", "round_no"):
            if not value.isdigit():
                continue
            value = int(value)
        out[key] = value
    return out


def summarize(kind, data, error=None):
    """Interpret task facts, without modifying or replacing their original values."""
    report = (data.get("details") or {}).get("result.json") or data.get("result.json") or {}
    data = dict(data)
    for key in ("client_coordination", "installation_state"):
        if key not in data and key in report:
            data[key] = report[key]
    state = data.get("state")
    phase = data.get("phase") or ("submission" if state == "submitted" else kind)
    terminal = data.get("terminal", state in ("success", "failed", "passed", "invalid", "cancelled")) is True
    outcome, reason = "unknown", data.get("reason")
    if data.get("dry_run"):
        return dict(phase="dry_run", outcome="unknown", terminal=True, reason="not_executed")
    # A failed read cannot establish the task's current state from a stale snapshot.
    if error and error.get("code") in ("REMOTE_UNAVAILABLE", "PLATFORM_UNAVAILABLE", "WAIT_INTERRUPTED", "FOLLOW_INTERRUPTED"):
        return dict(phase=phase, outcome="unknown", terminal=False, reason=error["code"])
    if kind == "verify" and data.get("awaiting_regression"):
        return dict(phase="regression", outcome="running", terminal=False, reason="awaiting_regression")
    if state in ("queued", "pending", "submitted"):
        outcome = "pending"
    elif state == "running":
        outcome = "running"
    elif state == "failed":
        outcome = "failed"
    elif state in ("invalid", "cancelled", "attention", "blocked"):
        outcome = "blocked"
    elif kind == "verify" and state == "passed" and terminal:
        outcome = "passed"
    elif kind != "replay" and state == "success" and terminal:
        outcome = "passed"
    if kind == "deploy":
        coordination = data.get("client_coordination") or {}
        client = coordination.get("state")
        error_code = data.get("error_code") or (error or {}).get("code")
        if client == "restore_failed" or error_code == "DEPLOY_CLIENT_RESTORE_FAILED":
            phase, outcome, reason = "restore_client", "blocked", "client_restore_failed"
        elif state == "success" and client not in (None, "restored", "unchanged"):
            outcome, reason = "blocked", "client_not_restored"
    if kind == "verify":
        # Early failures may coexist with unfinished tasks. Preserve terminal=False.
        invalid = failed = 0
        for name in ("verification", "regression"):
            rnd = data.get(name) or {}
            counts = rnd.get("counts") or rnd.get("task_counts", {}).get("result") or {}
            if counts:
                failed += counts.get("fail", 0)
                invalid += sum(counts.get(k, 0) for k in ("invalid", "cancelled"))
                statuses = rnd.get("task_counts", {}).get("status", {})
                invalid += sum(statuses.get(k, 0) for k in ("invalid", "cancelled"))
            else:
                tasks = rnd.get("tasks", [])
                failed += sum(t.get("result") == "fail" for t in tasks)
                invalid += sum(t.get("result") in ("invalid", "cancelled") or t.get("status") in ("invalid", "cancelled") for t in tasks)
        if failed:
            outcome, reason = "failed", "failed_tasks"
        elif invalid:
            outcome, reason = "blocked", "invalid_tasks"
        elif data.get("failure_count", 0) and outcome in ("running", "pending", "unknown"):
            outcome, reason = "blocked", "tasks_require_attention"
    if kind == "replay":
        counts = data.get("counts") or {}
        failed = data.get("failed_seeds") or any(
            counts.get(group, {}).get(value, 0)
            for group, values in (("task_state", ("failed",)), ("execution_status", ("fail", "error", "unsupported")),
                                  ("correctness", ("fail", "error"))) for value in values)
        if failed:
            outcome, reason = "failed", "failed_cases"
        elif state == "success":
            # Collection success is not a proof of backend/shape correctness.
            outcome, reason = "unknown", "results_collected_without_pass_verdict"
    if error and outcome == "passed":
        outcome = "blocked"
    if reason is None and error:
        reason = error.get("code")
    if outcome == "unknown" and reason is None:
        reason = "business_result_unavailable"
    return dict(phase=phase, outcome=outcome, terminal=terminal, reason=reason)


def next_query(kind, data, summary, context=None):
    identity = dict(context or {})
    identity.update({k: v for k, v in data.items() if v is not None})
    config = {key: identity[key] for key in ("config", "env_name") if identity.get(key)}
    if summary["terminal"] and (summary["outcome"] == "passed" or summary["reason"] in
                                 ("not_executed", "results_collected_without_pass_verdict")):
        return None
    if kind == "client":
        return dict(command="client status", arguments=config)
    if summary["reason"] == "client_restore_failed":
        return dict(command="client status", arguments=config)
    if kind in ("deploy", "replay", "test") and identity.get("workflow_id"):
        args = dict(config, workflow_id=identity["workflow_id"])
        if identity.get("run") is not None:
            args["run"] = identity["run"]
            if summary["terminal"] and summary["outcome"] in ("failed", "blocked"):
                if identity.get("full"):
                    return None
                args["full"] = True
            return dict(command=kind + " status", arguments=args)
        return dict(command=kind + " list", arguments=args)
    if kind == "verify" and identity.get("issue_id"):
        args = dict(config, issue_id=identity["issue_id"])
        if identity.get("round_no") is not None:
            args["round_no"] = identity["round_no"]
            if summary["outcome"] in ("failed", "blocked"):
                if identity.get("non_pass") and summary["terminal"]:
                    return None
                args["non_pass"] = True
            return dict(command="verify status", arguments=args)
        return dict(command="issue detail", arguments=args)
    job = identity.get("job_id") or identity.get("job")
    if job and kind in ("init", "update", "environment", "env"):
        return dict(command="env status",
                    arguments=dict(config, job_id=job))
    return None


def enrich(payload, context=None):
    """Add public summary/query fields; leave raw data and transport ok intact."""
    if "summary" in payload and "next_query" in payload:
        return payload
    command = (payload.get("command") or "").replace("-", " ", 1)
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    if command == "mcp operation":
        state = data.get("state")
        if state == "completed" and isinstance(data.get("result"), dict):
            result = dict(data["result"])
            result.setdefault("command", data.get("command"))
            business = enrich(result, context)
            summary = business.get("summary", dict(phase="operation", outcome="unknown", terminal=False,
                                                   reason="business_result_unavailable"))
            query = business.get("next_query")
        else:
            summary = dict(phase="operation", outcome="pending" if state == "pending" else "unknown",
                           terminal=False, reason="business_result_unavailable")
            query = None
        if state == "pending" and data.get("operation_id"):
            query = dict(tool="afxx_operation_status", arguments={"operation_id": data["operation_id"]})
        elif state != "completed" or (query is None and summary["outcome"] == "unknown" and not summary["terminal"]):
            kind = (data.get("command") or "").split(" ")[0]
            query = next_query(kind, data, summary, context)
        return dict(payload, summary=summary, next_query=query)
    supported = {"test", "test status", "test wait", "deploy", "deploy status", "deploy wait", "replay", "replay status",
                 "verify submit", "verify status", "verify wait", "env status", "env", "init", "update", "env init", "env update"}
    if command.startswith("client "):
        # Client lifecycle is distinct from task execution: idle can be a completed start.
        action = command.removeprefix("client ")
        state = data.get("state")
        confirmed = (action in ("start", "restart") and data.get("daemon_running") is True
                     and state in ("idle", "running")) or (action == "shutdown" and data.get("daemon_running") is False)
        confirmed = confirmed or (action == "stop" and state in ("idle", "stopped"))
        error = payload.get("error")
        confirmed = confirmed and payload.get("ok") is True
        if action == "status":
            # Observed process state is diagnostic information, not a task verdict.
            summary = dict(phase="client", outcome="unknown", terminal=not bool(error),
                           reason=error.get("code") if error else "client_state_observed")
            return dict(payload, summary=summary, next_query=None)
        summary = dict(phase="client", outcome="failed" if error else "passed" if confirmed else "unknown",
                       terminal=bool(error or confirmed), reason=error.get("code") if error else None)
        return dict(payload, summary=summary, next_query=next_query("client", data, summary, context))
    if command not in supported:
        return payload
    kind = command.split()[0]
    if kind in ("env", "init", "update"):
        kind = data.get("task_type", "environment")
    summary = summarize(kind, data, payload.get("error"))
    return dict(payload, summary=summary, next_query=next_query(kind, data, summary, context))


def mcp_next_query(payload):
    """Translate the top-level read-only handoff into callable MCP arguments."""
    query = payload.get("next_query")
    if not query or "command" not in query:
        return payload
    command = query["command"]
    args = dict(query.get("arguments") or {})
    group, _, action = command.partition(" ")
    if group in ("deploy", "replay") and action in ("list", "status"):
        target = dict(tool="afxx_" + group, arguments=dict(args, action=action))
    elif command == "verify status":
        target = dict(tool="afxx_verify", arguments=dict(args, action="status"))
    elif command == "client status":
        target = dict(tool="afxx_client", arguments=dict(args, action="status"))
    else:
        config = args.pop("config", None)
        env_name = args.pop("env_name", None)
        tokens = []
        for key, value in args.items():
            if value is None or value is False:
                continue
            tokens.append("--" + key.replace("_", "-"))
            if value is not True:
                tokens.append(str(value))
        arguments = dict(command=command, arguments=tokens)
        if env_name:
            arguments["env_name"] = env_name
        if config:
            arguments["config"] = config
        target = dict(tool="afxx_run", arguments=arguments)
    return dict(payload, next_query=target)
