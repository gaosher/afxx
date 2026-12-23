"""Bounded public query views; stored and internal results remain complete."""
from collections import Counter
import json
import re
from afxx.evidence_files import evidence_type


def bounded(value, depth=0):
    if isinstance(value, str):
        return value[:1500]
    if depth >= 5 and isinstance(value, (dict, list)):
        return {"detail_omitted": True}
    if isinstance(value, list):
        return [bounded(v, depth + 1) for v in value[:20]]
    if isinstance(value, dict):
        return {k: bounded(v, depth + 1) for k, v in list(value.items())[:40]}
    return value


def execution_sections(value):
    ascir = {}

    def split(node, path="detail"):
        if isinstance(node, dict):
            result = {}
            for key, item in node.items():
                if key == "ascir_sources":
                    if item:
                        ascir[path + "." + key] = item
                else:
                    result[key] = split(item, path + "." + key)
            return result
        if isinstance(node, list):
            return [split(item, f"{path}[{i}]") for i, item in enumerate(node)]
        return node

    diagnostics = split(value.get("detail") or {})
    if value.get("shapes"):
        diagnostics = {"detail": diagnostics, "shapes": value["shapes"]}
    return {"logs": value.get("log") or "", "ascir": ascir, "diagnostics": diagnostics}


def validate_execution_query(full=False, section=None, offset=None, limit=None):
    if section not in (None, "logs", "ascir", "diagnostics"):
        raise ValueError("unknown execution section")
    if full and section:
        raise ValueError("--full and --section are mutually exclusive")
    if section is None and (offset is not None or limit is not None):
        raise ValueError("--offset/--limit require --section")
    if offset is not None and offset < 0:
        raise ValueError("--offset must be nonnegative")
    if limit is not None and not 1 <= limit <= 65536:
        raise ValueError("--limit must be between 1 and 65536 characters")


def execution(value, full=False, section=None, offset=None, limit=None):
    validate_execution_query(full, section, offset, limit)
    if full:
        return value
    sections = execution_sections(value)
    available = [name for name, content in sections.items() if content]
    if section:
        content = sections[section]
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, sort_keys=True)
        start, size = offset or 0, limit or 8192
        chunk = text[start:start + size]
        end = start + len(chunk)
        return {"exec_uuid": value.get("exec_uuid"), "section": section,
                "available_sections": available, "available": section in available,
                "content": chunk, "format": "text" if isinstance(content, str) else "json",
                "offset": start, "limit": size, "unit": "characters", "total_chars": len(text),
                "returned_chars": len(chunk), "next_offset": end if end < len(text) else None,
                "truncated": start > 0 or end < len(text),
                "log_missing": value.get("log_missing"), "log_truncated": value.get("log_truncated")}
    keys = ("exec_uuid", "exec_id", "case_key", "case_id", "created_at", "backend", "run_kind",
            "status", "function_status", "accuracy_status", "fail_stage", "category", "log_summary",
            "log_missing", "log_truncated")
    out = {k: bounded(value[k]) for k in keys if k in value}
    env = value.get("env") or {}
    out["available_sections"] = available
    out["env"] = {k: bounded(v) for k, v in env.items() if isinstance(v, (str, int, float, bool)) or v is None}
    out["env"] = dict(list(out["env"].items())[:40])
    shapes = value.get("shapes") or []
    fields = ("shape_index", "function_status", "accuracy_status", "fail_stage", "error_stage",
              "error_summary", "max_abs_err", "max_rel_err", "kernel_ns", "e2e_ns")
    out["shapes"] = [{k: bounded(s[k]) for k in fields if k in s} for s in shapes[:50]]
    out.update(shape_count=len(shapes), returned_shape_count=len(out["shapes"]), shapes_truncated=len(shapes) > 50,
               summary_truncated=isinstance(value.get("log_summary"), str) and len(value["log_summary"]) > 1500,
               log_available=bool(value.get("log")), full_available=True)
    detail = value.get("detail") or {}
    shape_details = detail.get("shape_results", []) if isinstance(detail, dict) else []
    by_index = {s.get("shape_index"): s for s in shape_details if isinstance(s, dict)}
    for row, original in zip(out["shapes"], shapes):
        source = dict(original)
        source.update(by_index.get(row.get("shape_index"), {}))
        for field in ("error_stage", "error_summary"):
            if field in source:
                row[field] = bounded(source[field])
        row["error_truncated"] = any(isinstance(source.get(k), str) and len(source[k]) > 1500
                                     for k in ("error_stage", "error_summary"))
    return out


def evidence_list(value, *, full=False):
    """Compact one raw inventory page without changing its pagination cursor."""
    if "files" not in value:
        return value
    value = {**value, "files": [{**row, **evidence_type(row.get("path", ""), row.get("size_bytes"))}
                               for row in value.get("files", [])]}
    fields = ("workflow_id", "run", "dump_enabled") if full else (
        "workflow_id", "run", "dump_enabled", "truncated", "next_offset")
    out = {key: value[key] for key in fields if key in value}
    if full and value.get("next_offset") is not None:
        out["next_offset"] = value["next_offset"]
    for key in (("errors", "failures", "manifests") if full else ("errors", "failures")):
        if value.get(key):
            out[key] = value[key]
    files, associations, identities = [], {}, {}
    hidden = {"lock_files": 0, "empty_logs": 0, "unsupported_files": 0}
    for source in value.get("files", []):
        if not full and not source["fetchable"]:
            count = {"lock_file": "lock_files", "empty_log": "empty_logs"}.get(source["reason"], "unsupported_files")
            hidden[count] += 1
            continue
        fields = ("path", "size_bytes", "kind", "reason") if full else (
            "path", "category", "size_bytes", "association_state", "kind", "reader", "fetchable")
        row = {key: source[key] for key in fields if key in source}
        references = []
        for association in source.get("associations", []):
            item = {key: val for key, val in association.items() if key != "shape_indices" or val}
            identity = json.dumps(item, sort_keys=True, ensure_ascii=False)
            if identity not in identities:
                reference = "association_" + str(len(identities) + 1)
                identities[identity] = reference
                associations[reference] = item
            reference = identities[identity]
            if reference not in references:
                references.append(reference)
        if references:
            row["association_refs"] = references
        files.append(row)
    out["files"] = files
    if associations or not full:
        out["associations"] = associations
    if not full:
        out.update(returned_file_count=len(files), hidden_file_counts=hidden, full_available=True)
    return out


def platform_summary(value, *, full=False):
    """Keep current client health and counts; leave historical snapshots opt-in."""
    if full:
        return value
    fields = ("online_clients", "executions_24h", "pending_uploads", "retest_queue",
              "latest_afx_version", "users")
    out = {key: value[key] for key in fields if key in value}
    client_fields = ("client_id", "display_name", "user_id", "online", "last_heartbeat_at",
                     "daemon_state", "afx_version", "backend_versions", "npu_arch",
                     "npu_used", "npu_total", "busy", "pending_uploads", "blocked_tasks", "last_24h")
    out["clients"] = []
    for source in value.get("clients", []):
        row = {key: source[key] for key in client_fields if key in source}
        if isinstance(source.get("workload_states"), dict):
            workloads = {}
            for name, state in source["workload_states"].items():
                if not isinstance(state, dict):
                    workloads[name] = state
                    continue
                workload = {key: state[key] for key in ("state", "error", "error_code") if key in state}
                activity = state.get("activity")
                if isinstance(activity, dict):
                    workload["activity"] = {key: activity[key] for key in
                                            ("phase", "unavailable", "error", "error_code") if key in activity}
                workloads[name] = workload
            row["workload_states"] = workloads
        # Pending controls and unsuccessful updates must remain visible.
        if source.get("workload_controls"):
            row["workload_controls"] = source["workload_controls"]
        update = source.get("update_status")
        if update and (not isinstance(update, dict) or update.get("state") != "succeeded"):
            row["update_status"] = update
        for key in ("target_afx_version", "target_daemon_state", "retest_activity"):
            if source.get(key) is not None:
                row[key] = source[key]
        out["clients"].append(row)
    out["full_available"] = True
    return out


def retest_list(value, *, full=False):
    """Keep batch identity and platform result counters; full preserves all fields."""
    if full:
        return value
    fields = ("kind", "batch", "requested_by", "created_at", "issue_id", "round_no", "round_kind",
              "tasks", "running", "passed", "failed", "skipped", "invalid", "unknown", "cancelled")
    return [{key: row[key] for key in fields if key in row} for row in value]


def issue_detail(value, *, full=False):
    """Summarize issue metadata without changing internal platform responses."""
    if full:
        return value
    fields = ("issue_id", "status", "dimension", "backend", "category", "title",
              "case_count", "arches", "owner_user", "agent_id", "lease_expires_at", "round_no")
    out = {key: value[key] for key in fields if key in value}
    for key in ("fix_ref", "knowledge_id", "close_reason", "duplicate_of", "caused_by"):
        if value.get(key) is not None and value[key] != "":
            out[key] = value[key]
    summary = value.get("log_summary")
    if isinstance(summary, str):
        out["log_summary"] = summary[:240]
        if len(summary) > 240:
            out["summary_truncated"] = True
    return out


def case_history(value, *, full=False):
    """Compact one history page; keep each execution's environment independent."""
    if full:
        return value
    case = value["case"]
    rows = []
    fields = ("exec_uuid", "created_at", "backend", "function_status", "accuracy_status",
              "accuracy_ref", "user_name", "npu_arch")
    env_fields = ("torch_npu",)
    for execution in value["executions"]:
        row = {key: execution[key] for key in fields if key in execution}
        for key in ("fail_stage", "invalid_reason"):
            if execution.get(key) is not None:
                row[key] = execution[key]
        summary = execution.get("log_summary")
        if isinstance(summary, str) and summary:
            row["log_summary"] = summary[:240]
            if len(summary) > 240:
                row["summary_truncated"] = True
        env = execution.get("env")
        row["env"] = {key: env[key] for key in env_fields if key in env} if isinstance(env, dict) else None
        rows.append(row)
    return {"case": {key: case[key] for key in ("case_key", "case_source") if key in case},
            "executions": rows, "total": value["total"], "returned_count": len(rows),
            "next_cursor": value["next_cursor"],
            "coverage_exclusion_count": len(case.get("coverage_exclusions") or []), "full_available": True}


def task_summary(tasks):
    fields = ("status", "result", "function_status", "fail_stage")
    combinations = Counter(tuple(str(t.get(field) or "unknown") for field in fields) for t in tasks)
    return {
        "task_count": len(tasks),
        "task_counts": {field: dict(Counter(str(t.get(field) or "unknown") for t in tasks)) for field in fields},
        "task_joint_counts": [dict(zip(fields, values), count=count) for values, count in sorted(combinations.items())],
    }


def is_non_pass(task):
    result = task.get("result")
    return bool(result and result != "pass") or (not result and task.get("status") in ("invalid", "cancelled"))


def non_pass_tasks(value):
    """Filter only task rows; preserve round states, counts and source grouping."""
    out = dict(value)
    for source in ("verification", "regression"):
        rnd = value.get(source)
        if rnd is None or "tasks" not in rnd:
            continue
        out[source] = dict(rnd, tasks=[
            dict(task, source=source, exec_uuid=task.get("exec_uuid"),
                 execution_missing=not bool(task.get("exec_uuid")))
            for task in rnd["tasks"] if is_non_pass(task)
        ])
    return out


def issue_status(value, full=False, *, non_pass=False):
    if full:
        return non_pass_tasks(value) if non_pass else value
    out = dict(value)
    for name in ("verification", "regression"):
        rnd = value.get(name)
        if rnd is None or "tasks" not in rnd:
            continue
        tasks = rnd["tasks"]
        out[name] = {k: v for k, v in rnd.items() if k != "tasks"}
        out[name].update(task_summary(tasks))
        out[name]["non_pass_seeds"] = sorted({
            task["case_key"] for task in tasks if task.get("case_key")
            and is_non_pass(task)
        })
        fields = ("task_id", "case_key", "npu_arch", "backend", "status", "result", "function_status", "fail_stage")
        out[name]["tasks"] = [
            {**{key: task[key] for key in fields if key in task}, "exec_uuid": task.get("exec_uuid")}
            for task in tasks
        ]
        out[name]["tasks_compacted"] = True
    return non_pass_tasks(out) if non_pass else out


def operation_result(value):
    data = value.get("data")
    keys = ("workflow_id", "operation_id", "job_id", "request_key", "run", "task_type", "state", "phase", "passed", "event", "terminal",
            "issue_id", "round_no", "status", "outcome", "reason", "next_action", "error_code", "error",
            "log", "config", "artifact", "installation_state", "client_coordination", "daemon_running",
            "target", "update_job_id", "update_state",
            "home", "pid", "reused", "ci_package", "dry_run", "failure_count", "failures", "failures_truncated", "timed_out", "verification", "regression")
    if isinstance(data, dict):
        summary = {k: bounded(data[k]) for k in keys if k in data}
        for name in ("verification", "regression"):
            if isinstance(data.get(name), dict):
                summary[name] = {k: bounded(data[name][k]) for k in
                    ("round_no", "kind", "outcome", "finished_at", "task_count", "counts") if k in data[name]}
        if isinstance(data.get("status"), dict):
            summary["status"] = {k: bounded(data["status"][k]) for k in
                                 ("state", "phase", "error_code", "error", "log") if k in data["status"]}
    else:
        summary = None
    error = value.get("error")
    if isinstance(error, dict):
        # Keep the machine-readable code exact; bound only human diagnostics.
        compact_error = {k: bounded(v) for k, v in error.items() if k != "code"}
        if "code" in error:
            compact_error["code"] = error["code"]
        compact_error["diagnostics_truncated"] = any(compact_error.get(k) != v for k, v in error.items())
    else:
        compact_error = bounded(error)
    return {"ok": value.get("ok"), "data": summary, "error": compact_error,
            "full_available": True}


def python_environment(value, *, package=None):
    """Compact package inventory; explicit package lookup preserves provenance."""
    out = {key: value[key] for key in ("version", "executable", "prefix") if key in value}
    packages = value.get("packages", {})
    out["package_count"] = len(packages)
    if package is not None:
        normalize = lambda name: re.sub(r"[-_.]+", "-", name).lower()
        selected = {name: record for name, record in packages.items() if normalize(name) == normalize(package)}
        out.update(packages=selected, package_query=package, package_found=bool(selected))
        return out
    paths = sorted({record["location"] for record in packages.values() if record.get("location") is not None})
    locations = {path: f"location_{index}" for index, path in enumerate(paths, 1)}
    out["locations"] = {identity: path for path, identity in locations.items()}
    out["packages"] = {
        name: {"version": record.get("version"), "location": locations.get(record.get("location"))}
        for name, record in packages.items()
    }
    return out


def environment_check(report, *, full=False, package=None):
    """Keep failures and collection errors visible without listing every installed package."""
    if not isinstance(report, dict):
        return report
    if full:
        out = dict(report)
        if isinstance(report.get("python"), dict):
            out["python"] = python_environment(report["python"], package=package)
        return out
    out = {key: report[key] for key in ("state", "captured_at", "connection", "backend_versions") if key in report}
    out["full_available"] = True
    dependencies = report.get("dependencies")
    if dependencies is not None:
        checks = dependencies.get("checks", [])
        failed = [item for item in checks if item.get("passed") is False]
        out["dependencies"] = {
            "passed": dependencies.get("passed"),
            "check_count": len(checks),
            "failed_count": len(failed),
        }
        if failed:
            out["dependencies"]["failed_checks"] = failed
    errors = report.get("errors", [])
    out["collection_error_count"] = len(errors)
    if errors:
        out["errors"] = errors
    if package is not None and isinstance(report.get("python"), dict):
        out["python"] = python_environment(report["python"], package=package)
    return out


def client(value, *, full=False):
    """Hide completed run history at the public boundary only."""
    if full:
        return value
    result = dict(value)
    if "runs" not in value:
        return result
    result["runs"] = [{k: run[k] for k in ("id", "state") if k in run}
                      for run in value.get("runs", [])
                      if run.get("state") not in ("stopped", "interrupted", "failed", "completed", "succeeded", "cancelled")]
    result.pop("status", None)
    return result


def evidence_tree(value):
    """Render the directory view for an interactive terminal."""
    lines = [f"workflow: {value.get('workflow_id')}  run: {value.get('run')}"]
    for directory in value.get('directories', []):
        lines.extend(['', directory['path'].rstrip('/') + '/'])
        for index, node in enumerate(directory['entries']):
            branch = '└── ' if index == len(directory['entries']) - 1 else '├── '
            label = (node['name'] + '/  ' + str(node['file_count']) + ' files'
                     if node['type'] == 'directory' else node['name'] + '  ' + str(node['size_bytes']) + ' B')
            lines.append(branch + label)
    if 'next_offset' in value:
        lines.append('next: --offset ' + str(value['next_offset']))
    for error in value.get('errors', []):
        lines.append('error: ' + str(error))
    return '\n'.join(lines)
