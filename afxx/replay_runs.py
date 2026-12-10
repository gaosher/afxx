"""Local replay groups; execution records remain isolated and immutable per run."""

from collections import Counter
import re

from afxx import common, jobs, run_groups


def _load(c, workflow_id):
    return run_groups.load(c, workflow_id, "replay")


def _select(c, workflow_id, run):
    return run_groups.select(c, workflow_id, run, "replay")


def submit(c, request, workflow_id, dry_run=False):
    from afxx.afx.fuzz_replay import validate_options
    validate_options(c, request)
    data = run_groups.submit(c, request, workflow_id, dry_run, kind="replay")
    return {key: data.get(key) for key in ("workflow_id", "run", "state", "dry_run", "local", "remote")}


def _view(c, entry, full=False, *, overview=False):
    out = {key: entry[key] for key in ("run", "created_at", "dry_run", "state", "submission_error") if key in entry}
    if entry["dry_run"]:
        if overview:
            return {**{key: out[key] for key in ("run", "created_at", "state") if key in out},
                    "total": None, "collected": 0}
        return out
    raw = jobs.query_job(c, entry["execution"])
    out["state"] = raw["state"]
    for key in ("phase", "error", "error_code"):
        if key in raw:
            out[key] = raw[key]
    report = dict(raw.get("result.json", {}))
    for key in ("job", "deployment", "passed"):
        report.pop(key, None)
    references = report.get("references", [])
    if overview:
        return {**{key: out[key] for key in ("run", "created_at", "state") if key in out},
                "total": report.get("batch", {}).get("total"),
                "collected": sum(row.get("state") == "collected" for row in references)}
    tasks = {(row.get("receipt", {}).get("queue"), task["id"]): task
             for row in references for task in row.get("tasks", [])}
    attempts = {attempt["id"]: attempt for attempt in report.get("attempts", [])}
    if report.get("afx_request_id"):
        out["afx_request_id"] = report["afx_request_id"]
    out["counts"] = {
        "task_state": dict(Counter(task.get("state", "unknown") for task in tasks.values())),
        "execution_status": dict(Counter(attempt.get("status", "unknown") for attempt in attempts.values())),
        "correctness": dict(Counter(shape.get("correctness", "unknown")
                                   for attempt in attempts.values() for shape in attempt.get("shape_results", []))),
    }
    failed_seeds, skipped_seeds = set(), set()
    for row in references:
        for task in row.get("tasks", []):
            seed = task.get("seed") or row.get("seed")
            if seed and task.get("state") == "failed":
                failed_seeds.add(seed)
            if (seed and task.get("state") == "cancelled"
                    and task.get("reason") == "no_autofuse_coverage"):
                skipped_seeds.add(seed)
    for attempt in attempts.values():
        if (attempt.get("status") in ("fail", "error", "unsupported")
                or any(shape.get("correctness") in ("fail", "error")
                       for shape in attempt.get("shape_results", []))):
            if attempt.get("seed"):
                failed_seeds.add(attempt["seed"])
    out["failed_seeds"] = sorted(failed_seeds)
    out["skipped_seeds"] = sorted(skipped_seeds)
    batch = report.get("batch", {})
    out["batch"] = {
        "complete": batch.get("complete", False),
        "total": batch.get("total"),
        "submitted": batch.get("submitted", len(references)),
        "collected": sum(row.get("state") == "collected" for row in references),
        "unresolved_count": len(batch.get("unresolved", [])),
        "unsubmitted_count": len(batch.get("unsubmitted", [])),
    }
    evidence = report.get("evidence", {})
    files = [row for row in evidence.get("files", [])
             if row.get("category") in ("af_dump", "torch_debug")
             or row.get("category", "").startswith(("afx_dump_candidate_", "afx_dump_batch_"))]
    referenced = sum(bool(row.get("associations")) for row in files)
    out["dump"] = {
        "state": "available" if referenced else "candidates" if files else "not_collected",
        "requested": evidence.get("dump_enabled", report.get("dump_enabled")),
        "file_count": len(files), "referenced_file_count": referenced,
        "truncated": evidence.get("truncated", False),
        "error_count": len(evidence.get("errors", [])),
        "query": "evidence list/fetch",
    }
    out["full_available"] = True
    if full:
        out["result"] = report
        out["environment"] = report.get("execution_environments", raw.get("environment.json", {}))
        out["submission_environment"] = raw.get("environment.json", {})
    return out


def list_runs(c, workflow_id):
    c = run_groups.history_config(c, workflow_id, "replay")
    return {"workflow_id": workflow_id, "runs": [_view(c, entry, overview=True) for entry in _load(c, workflow_id)["runs"]]}


def status(c, workflow_id, run=None, *, full=False, attempt_id=None, fields=None):
    common.require_code(attempt_id is None or bool(attempt_id.strip()), "INVALID_ARGUMENT", "attempt must not be empty")
    common.require_code(fields is None or (attempt_id is not None and bool(fields) and all(
        re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*", key) for key in fields)),
        "INVALID_ARGUMENT", "fields requires attempt and nonempty dotted field names")
    common.require_code(not (full and attempt_id is not None), "INVALID_ARGUMENT", "full and attempt are mutually exclusive")
    if attempt_id is not None:
        return run_groups.status(c, workflow_id, "replay", run, attempt_id=attempt_id, fields=fields)
    c = run_groups.history_config(c, workflow_id, "replay")
    return {"workflow_id": workflow_id, **_view(c, _select(c, workflow_id, run), full=full)}


def evidence(c, workflow_id, run, action, **options):
    c = run_groups.history_config(c, workflow_id, "replay")
    """Resolve once so pagination can remain pinned to the returned run."""
    entry = _select(c, workflow_id, run)
    common.require_code(not entry["dry_run"], "EVIDENCE_UNAVAILABLE",
                        "dry-run replay has no remote evidence")
    if action == "fetch":
        from afxx.evidence_fetch import fetch
        value = fetch(c, entry["execution"], workflow_id, entry["run"], **options)
    else:
        value = jobs.query_evidence(c, entry["execution"], action, **options)
    return {**value, "workflow_id": workflow_id, "run": entry["run"]}
