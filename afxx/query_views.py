"""Bounded public query views; stored and internal results remain complete."""
from collections import Counter
import json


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


def validate_tasks_query(offset, limit, task_id=None):
    from afxx.common import require
    require(type(offset) is int and offset >= 0, "offset must be nonnegative")
    require(type(limit) is int and 1 <= limit <= 100, "limit must be 1..100")
    require(task_id is None or (type(task_id) is int and task_id > 0), "task-id must be positive")


def issue_tasks(value, *, offset=0, limit=20, full=False, task_id=None, **filters):
    validate_tasks_query(offset, limit, task_id)
    tasks = value["tasks"]
    selected = [t for t in tasks if (task_id is None or t.get("task_id") == task_id)
                and all(expected is None or t.get(field) == expected for field, expected in filters.items())]
    page = selected[offset:offset + limit]
    fields = ("task_id", "case_key", "npu_arch", "backend", "status", "result", "function_status",
              "fail_stage", "accuracy_status", "accuracy_ref", "attempts", "finished_at", "exec_uuid")
    if not full:
        rows = []
        for task in page:
            row = {key: bounded(task[key]) for key in fields if key in task}
            for key in ("detail", "invalid_reason"):
                if key in task:
                    text = task[key]
                    if isinstance(text, str):
                        row[key] = text[:400]
                        row[key + "_truncated"] = len(text) > 400
                    elif text is None:
                        row[key] = None
                    else:
                        row[key] = bounded(text)
                        row[key + "_truncated"] = row[key] != text
            rows.append(row)
        page = rows
    next_offset = offset + len(page) if offset + len(page) < len(selected) else None
    return {"issue_id": value["issue_id"], "round_no": value["round_no"], **task_summary(tasks),
            "matched_count": len(selected), "returned_count": len(page), "offset": offset,
            "next_offset": next_offset, "has_more": next_offset is not None,
            "tasks": page, "full_available": True}


def issue_status(value, full=False):
    if full:
        return value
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
            and ((task.get("result") and task["result"] != "pass")
                 or (not task.get("result") and task.get("status") in ("invalid", "cancelled")))
        })
        out[name]["tasks_omitted"] = True
    return out


def operation_result(value):
    data = value.get("data")
    keys = ("request_id", "job_id", "run", "task_type", "state", "phase", "passed", "event", "terminal",
            "issue_id", "round_no", "status", "outcome", "reason", "next_action", "error_code", "error",
            "log", "config", "artifact", "installation_state", "client_coordination", "daemon_running",
            "home", "pid", "reused", "dry_run", "failure_count", "timed_out", "verification", "regression")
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


def environment_check(report, *, full=False):
    """Keep failures and collection errors visible without listing every installed package."""
    if full or not isinstance(report, dict):
        return report
    out = {key: report[key] for key in ("state", "captured_at", "connection") if key in report}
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
