"""Compare saved execution evidence without executing captured graph source."""
import ast
import json
import re

from afxx import common
from afxx.afx import platform

UUID = re.compile(r"[A-Za-z0-9_-]{8,64}")
COVERAGE_FIELDS = ("candidates", "scheduler_codegen_entered", "scheduler_codegen_succeeded",
                   "codegen_succeeded", "installed", "no_coverage")
RESULT_FIELDS = ("status", "function_status", "accuracy_status", "accuracy_ref", "fail_stage",
                 "invalid_reason", "category", "log_summary", "max_abs_err", "max_rel_err")
MISSING = object()


def decoded(value):
    # These specific AFX evidence fields can themselves contain serialized JSON.
    for _ in range(3):
        if not isinstance(value, str):
            break
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return None
    return value


def obj(value):
    value = decoded(value)
    return value if isinstance(value, dict) else {}


def attribute(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = attribute(node.value)
        return parent + "." + node.attr if parent else ""
    return ""


def graph_summary(row):
    summary = {key: row[key] for key in ("shape_index", "graph") if key in row}
    source = row.get("source")
    if not isinstance(source, str) or len(source) > 512 * 1024:
        return dict(summary, parse_state="unavailable", reason="source_missing_or_too_large")
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return dict(summary, parse_state="unavailable", reason="source_not_parseable")
    ops, dtypes, graph_names = {}, {}, []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        call = node.value
        if isinstance(call, ast.Call):
            name = attribute(call.func)
            if name in ("ascir.HintGraph", "ascir.FusedGraph"):
                if call.args and isinstance(call.args[0], ast.Constant):
                    graph_names.append(str(call.args[0].value))
            if name.startswith("ascir.ops."):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        literal_name = call.args[0].value if call.args and isinstance(call.args[0], ast.Constant) else None
                        ops[target.id] = {"op": name.removeprefix("ascir.ops."), "name": literal_name}
        for target in node.targets:
            path = attribute(target)
            if path.endswith(".dtype"):
                # Keep explicit dtype syntax; never evaluate expressions or imports.
                dtypes[path] = ast.unparse(node.value)
    if not graph_names and not ops:
        return dict(summary, parse_state="unavailable", reason="ascir_construction_not_recognized")
    rows = []
    for variable, op in ops.items():
        rows.append(dict(op, dtypes={path[len(variable)+1:-6]: value for path, value in dtypes.items()
                                     if path.startswith(variable + ".")}))
    return dict(summary, parse_state="available", declared_graphs=graph_names, ops=rows)


def snapshot(raw):
    detail = obj(raw.get("detail"))
    execution = obj(obj(detail.get("contexts")).get("execution"))
    diagnostics = obj(execution.get("diagnostics"))
    if not diagnostics:
        diagnostics = obj(detail.get("diagnostics"))
    coverage = diagnostics.get("autofuse_coverage", detail.get("autofuse_coverage"))
    coverage = obj(coverage)
    coverage = {key: coverage[key] for key in COVERAGE_FIELDS if key in coverage}
    sources = decoded(execution.get("ascir_sources", detail.get("ascir_sources")))
    if not isinstance(sources, list) or not sources:
        sources = obj(raw.get("diagnostics")).get("ascir_graphs")
    graphs = [graph_summary(row) for row in sources if isinstance(row, dict)] if isinstance(sources, list) else []
    graphs.sort(key=lambda row: (str(row.get("shape_index", "")), str(row.get("graph", "")),
                                 json.dumps(row, sort_keys=True)))
    results = {key: raw[key] for key in RESULT_FIELDS if key in raw}
    shapes = raw.get("shapes")
    if isinstance(shapes, list):
        results["shapes"] = {str(row["shape_index"]): {key: row[key] for key in RESULT_FIELDS if key in row}
                             for row in shapes if isinstance(row, dict) and "shape_index" in row}
    return {"environment": obj(raw.get("env")), "coverage": coverage,
            "fusion_graphs": graphs, "results": results}


def differences(left, right, path=""):
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(left.keys() | right.keys()):
            yield from differences(left.get(key, MISSING), right.get(key, MISSING),
                                   path + "/" + str(key).replace("~", "~0").replace("/", "~1"))
    elif isinstance(left, list) and isinstance(right, list):
        for index in range(max(len(left), len(right))):
            yield from differences(left[index] if index < len(left) else MISSING,
                                   right[index] if index < len(right) else MISSING, path + "/" + str(index))
    elif left is MISSING or right is MISSING or type(left) is not type(right) or left != right:
        yield path or "/", left, right


def display(value, limit=1000):
    if value is MISSING:
        return {"present": False}
    # Added/removed compound values remain structured; their complete form is in --full.
    text = json.dumps(value, ensure_ascii=False)
    if len(text) > limit:
        return {"present": True, "value_omitted": True, "json_chars": len(text)}
    return {"present": True, "value": value}


SECTIONS = ("environment", "coverage", "fusion_graphs", "results")
ENVIRONMENT_FIELDS = ("torch_npu", "torch", "afx", "autofusex", "cann", "autofuse_binary", "codegen_binary")


def validate_view(full, section):
    common.require(section is None or section in SECTIONS, "unknown compare section")
    common.require(not (full and section), "--full and --section are mutually exclusive")


def compare(left, right, *, full=False, section=None):
    validate_view(full, section)
    snapshots = {"left": snapshot(left), "right": snapshot(right)}
    sections = {}
    for name in SECTIONS:
        if section and name != section:
            continue
        a, b = snapshots["left"][name], snapshots["right"][name]
        availability = {"left": bool(a), "right": bool(b)}
        complete = all(availability.values())
        if name == "coverage":
            complete = complete and all(key in value and value[key] is not None for value in (a, b) for key in COVERAGE_FIELDS)
            complete = complete and a.get("installed") is True and b.get("installed") is True
        if name == "fusion_graphs":
            complete = complete and all(row["parse_state"] == "available" for row in a + b)
        changes = list(differences(a, b))
        # Missing entire sections are evidence gaps, not proof of no coverage/no graph.
        state = "unavailable" if not all(availability.values()) else "incomplete" if not complete else "different" if changes else "equal"
        expanded = full or section is not None
        if expanded:
            shown = changes
        elif name == "environment":
            shown = [change for change in changes if change[0] in
                     {"/" + key for key in ENVIRONMENT_FIELDS}]
        elif name == "coverage":
            shown = changes[:len(COVERAGE_FIELDS)]
        else:
            shown = []
        sections[name] = dict(state=state, available=availability, difference_count=len(changes),
                              changes=[{"path": path, "left": display(av, 1000 if expanded else 160), "right": display(bv, 1000 if expanded else 160)} for path, av, bv in shown],
                              truncated=len(shown) < len(changes), returned_difference_count=len(shown))
        if name == "coverage":
            sections[name]["missing_fields"] = {side: [key for key in COVERAGE_FIELDS if key not in value or value[key] is None]
                                                for side, value in (("left", a), ("right", b))}
            sections[name]["probe_installed"] = {"left": a.get("installed"), "right": b.get("installed")}
        if name == "fusion_graphs":
            sections[name]["parse_error_count"] = {side: sum(row["parse_state"] != "available" for row in value)
                                                       for side, value in (("left", a), ("right", b))}
            if expanded:
                sections[name]["parse_errors"] = {side: [{key: row[key] for key in ("shape_index", "graph", "reason") if key in row}
                                                    for row in value if row["parse_state"] != "available"]
                                               for side, value in (("left", a), ("right", b))}
            sections[name]["graph_count"] = {"left": len(a), "right": len(b)}
            sections[name]["changed_graph_count"] = sum(
                av != bv for av, bv in zip(a, b)) + abs(len(a) - len(b))
        if name == "results":
            shapes_a, shapes_b = a.get("shapes", {}), b.get("shapes", {})
            sections[name]["shape_count"] = {"left": len(shapes_a), "right": len(shapes_b)}
            sections[name]["changed_shape_count"] = sum(
                shapes_a.get(key, MISSING) != shapes_b.get(key, MISSING)
                for key in shapes_a.keys() | shapes_b.keys())
    keys = ("exec_uuid", "case_key", "case_revision", "backend", "run_kind", "created_at", "user_name", "client_name", "status", "function_status", "accuracy_status", "fail_stage")
    out = {"executions": {"left": {k: left[k] for k in keys if k in left},
                           "right": {k: right[k] for k in keys if k in right}},
           "same_case": left["case_key"] == right["case_key"] if left.get("case_key") and right.get("case_key") else None,
           "sections": sections, "full_available": True, "available_sections": list(SECTIONS),
           "fusion_basis": "saved_ascir_construction_not_final_kernels"}
    if full:
        out["snapshots"] = snapshots
    return out


def query(c, exec_uuids, *, full=False, section=None):
    validate_view(full, section)
    common.require(isinstance(exec_uuids, (list, tuple)) and len(exec_uuids) == 2
                   and all(isinstance(value, str) and UUID.fullmatch(value) for value in exec_uuids),
                   "--exec-uuids requires exactly two valid execution UUIDs")
    common.require(exec_uuids[0] != exec_uuids[1], "choose two different execution UUIDs")
    left = platform.execution_detail(c, exec_uuids[0])
    right = platform.execution_detail(c, exec_uuids[1])
    return compare(left, right, full=full, section=section)
