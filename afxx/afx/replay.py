"""Current AFX seed and result-query boundary."""

import json
import os
from pathlib import Path
import re
from afxx.evidence_files import evidence_type, file_digest


BACKENDS = ("cpu", "cpu-compile", "eager-npu", "triton-npu", "af-legacy", "af-mlir")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def requested_seeds(seed, seeds_file):
    require(seed or seeds_file, "replay requires --seed or --seeds-file")
    values = (
        [seed]
        if seed
        else [s.strip() for s in Path(seeds_file).read_text().splitlines() if s.strip()]
    )
    require(
        values and all(re.fullmatch(r"[A-Za-z0-9]{1,128}", s) for s in values),
        "invalid seed strings",
    )
    return values


def seed_command(interpreter, seeds):
    code = """import json,sys
from autofusex.workloads.fuzz.contracts import Seed
from autofusex.workloads.fuzz.generation.sampling import decode
out=[]
for value in json.loads(sys.argv[1]):
 s=Seed.parse(value)
 out.append([str(s),decode(s)[0].dynamic_variants if s.dynamic else 1])
print(json.dumps(out))
"""
    return [interpreter, "-c", code, json.dumps(seeds)]


def normalized_seeds(output):
    lines = output.splitlines()
    require(lines, "empty debugger seed response")
    values = json.loads(lines[-1])
    require(
        isinstance(values, list)
        and values
        and all(
            isinstance(row, list)
            and len(row) == 2
            and isinstance(row[0], str)
            and re.fullmatch(r"[A-Za-z0-9]{1,128}", row[0])
            and type(row[1]) is int
            and 1 <= row[1] <= 8
            for row in values
        ),
        "invalid debugger seed response",
    )
    require(len({seed for seed, _ in values}) == len(values), "duplicate seeds")
    return values


def summarize(attempts, normalized, *, expected=None):
    if expected is None:
        expected = {
            (seed, backend): count
            for seed, count in normalized
            for backend in ("cpu", "af-mlir")
        }
    actual = {}
    for attempt in attempts:
        key = (attempt["seed"], attempt["backend"])
        require(key not in actual, "duplicate result: " + str(key))
        actual[key] = attempt
    errors = []
    if {seed for seed, _ in expected} != {seed for seed, _ in normalized}:
        errors.append("requested seed coverage mismatch")
    if set(actual) != set(expected):
        errors.append("seed/backend coverage mismatch")
    for key, count in expected.items():
        result = actual.get(key)
        # CPU supplies the reference; AFX does not compare it against itself.
        allowed_correctness = {"pass", "not_checked"} if key[1] == "cpu" else {"pass"}
        if (
            not result
            or result["status"] != "ok"
            or sorted(s["shape_index"] for s in result["shape_results"])
            != list(range(count))
            or any(
                s["correctness"] not in allowed_correctness
                for s in result["shape_results"]
            )
        ):
            errors.append("failed or incomplete: " + str(key))
    return {"passed": not errors, "errors": errors, "attempts": attempts}


def diagnostic_manifests(job):
    """Read only batch directories explicitly returned by AFX for this run."""
    report_path = job / 'result.json'
    if not report_path.is_file():
        return []
    report = json.loads(report_path.read_text())
    home = Path(report.get('client_home', '/nonexistent')).resolve()
    found = []
    for value in report.get('debug_directories', []):
        root = Path(value)
        if (not root.is_absolute() or root.parent != home / 'debug' or
                any(p.is_symlink() for p in (root, *root.parents))):
            continue
        path = root / 'manifest.json'
        if path.is_symlink() or not path.is_file():
            continue
        try:
            manifest = json.loads(path.read_text())
            tasks = []
            for case_id, case in manifest.get('cases', {}).items():
                for task in case.get('tasks', []):
                    directory = Path(task['directory'])
                    if (root in directory.parents and not any(p.is_symlink() for p in (directory, *directory.parents))
                            and '..' not in directory.parts):
                        if all(isinstance(task.get(key), str) and task[key] for key in ('task_id', 'attempt_id', 'backend')):
                            tasks.append(dict(task, seed=case['seed'],
                                inputs=str(root / case.get('seed_short', case['seed']) / 'inputs' / case_id)))
            found.append({'root': root, 'manifest': str(path), 'tasks': tasks})
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


def shared_dump_roots(job):
    """Only recorded worker diagnostic directories inside the resolved client home."""
    record = job / "result.json"
    if not record.is_file():
        return []
    report = json.loads(record.read_text())
    home = Path(report.get("client_home", "/nonexistent"))
    roots = [item["root"] for item in diagnostic_manifests(job)]
    for value in ([] if report.get("debug_directories") else report.get("dump_roots", [])):
        path = Path(value)
        if (path.is_absolute() and home in path.parents and "debug" in path.parts
                and path.name.startswith("worker-")
                and not any(p.is_symlink() for p in (path, *path.parents))):
            roots.append(path)
    return roots


def collect_evidence(job, results, dump, offset=0, *, excerpts=True, page_size=128, selected_path=None):
    """Return bounded, local diagnostic evidence without following symlinks."""
    roots = {
        "af_dump": results / "dump",
        "torch_debug": job / "torch_compile_debug",
        "inductor_cache": results / "cache",
    }
    evidence = {"dump_enabled": dump, "files": [], "directories": {},
                "errors": [], "truncated": False}
    remaining = 65536
    seen = 0
    text_suffixes = {".log", ".txt", ".mlir", ".py", ".cpp", ".cc", ".h", ".json"}

    def add(path, category):
        nonlocal remaining, seen
        if evidence["truncated"] or path.is_symlink() or not path.is_file():
            return
        if selected_path and Path(selected_path) not in path.parents:
            return
        seen += 1
        if seen <= offset:
            return
        if page_size is not None and len(evidence["files"]) >= page_size:
            evidence["truncated"] = True
            return
        try:
            size = path.stat().st_size
            row = {"path": str(path.absolute()), "category": category, "size_bytes": size}
            if excerpts and path.suffix in text_suffixes:
                limit = min(2048, remaining)
                with path.open("rb") as stream:
                    excerpt_offset = max(0, size - limit) if path.suffix == ".log" else 0
                    stream.seek(excerpt_offset)
                    content = stream.read(limit)
                row.update(excerpt=content.decode("utf-8", errors="replace"),
                           excerpt_offset=excerpt_offset, excerpt_truncated=size > len(content))
                remaining -= len(content)
            evidence["files"].append(row)
        except OSError as error:
            evidence["errors"].append({"path": str(path), "error": str(error)})

    batches = diagnostic_manifests(job)
    recorded = json.loads((job / 'result.json').read_text()) if (job / 'result.json').is_file() else {}
    known = {str(item['root']) for item in batches}
    for directory in recorded.get('debug_directories', []):
        if directory not in known:
            evidence['errors'].append({'path': directory, 'error': 'AFX dump manifest missing, invalid or unsafe'})
    # Logs first so a large compiler dump cannot crowd out the failure message.
    add(job / "job.log", "job_log")
    for log in sorted(job.glob("replay-*.log")):
        add(log, "replay_log")
    add(results / "results.sqlite", "results_database")
    for category, root in {"af_dump": roots["af_dump"], "torch_debug": roots["torch_debug"],
                           "results": results,
                           **{f"afx_dump_{'batch' if str(root) in known else 'candidate'}_{i}": root for i, root in enumerate(shared_dump_roots(job))}}.items():
        info = {"path": str(root.absolute()), "exists": root.is_dir(), "files_returned": 0}
        evidence["directories"][category] = info
        if (evidence["truncated"] or root.is_symlink() or not root.is_dir()
                or (category == "results" and root == job)):
            # A batch database lives in the job; bundled source/config are not evidence.
            continue
        before = len(evidence["files"])
        def onerror(error):
            evidence["errors"].append({"path": error.filename, "error": str(error)})
        for directory, dirs, files in os.walk(root, followlinks=False, onerror=onerror):
            dirs[:] = sorted(d for d in dirs if not (Path(directory) / d).is_symlink()
                             and not (category == "results" and Path(directory) == results and d == "dump"))
            for name in sorted(files):
                path = Path(directory) / name
                if category == "results":
                    # Only diagnostic files: never sync.json (may contain credentials).
                    if path.suffix not in text_suffixes or path.name == "sync.json":
                        continue
                    kind = "inductor_cache" if roots["inductor_cache"] in path.parents else "worker_log"
                else:
                    kind = category
                add(path, kind)
                if evidence["truncated"]:
                    break
            if evidence["truncated"]:
                break
        info["files_returned"] = len(evidence["files"]) - before
    evidence["manifests"] = [item["manifest"] for item in batches]
    for row in evidence["files"]:
        path = Path(row["path"])
        row["manifest_associations"] = [dict(attempt_id=t["attempt_id"], task_id=t["task_id"],
            seed=t["seed"], backend=t["backend"], basis="afx_manifest", reference_path=t["directory"], shape_indices=[])
            for batch in batches for t in batch["tasks"] if Path(t["directory"]) in path.parents or Path(t['inputs']) in path.parents]
    evidence["next_offset"] = seen - 1 if evidence["truncated"] else None
    return evidence


def directory_evidence(job, results, dump, path=None):
    """Browse one directory level; count supported descendants without reading contents."""
    if path is not None:
        selected = Path(path)
        if (not selected.is_absolute() or '..' in selected.parts or
                any(p.is_symlink() for p in (selected, *selected.parents))):
            raise ValueError('path must be an absolute directory without traversal or symlinks')
    raw = collect_evidence(job, results, dump, excerpts=False, page_size=None)
    roots = {Path(item['path']) for item in raw['directories'].values() if item['exists']}
    roots.add(job.absolute())
    if path is not None:
        if not any(selected == root or root in selected.parents for root in roots) or not selected.is_dir():
            raise ValueError('path is not an evidence directory')
        roots = {selected}
    groups = {}
    seen = set()
    for row in raw['files']:
        file = Path(row['path'])
        if file in seen or not evidence_type(str(file), row['size_bytes'])['fetchable']:
            continue
        seen.add(file)
        candidates = [root for root in roots if root in file.parents]
        if not candidates:
            continue
        root = max(candidates, key=lambda p: len(p.parts))
        relative = file.relative_to(root)
        name = relative.parts[0]
        entries = groups.setdefault(str(root), {})
        if len(relative.parts) == 1:
            entries[name] = dict(name=name, type='file', size_bytes=row['size_bytes'])
        else:
            node = entries.setdefault(name, dict(name=name, type='directory', file_count=0))
            node['file_count'] += 1
    flattened = [(root, node) for root, nodes in sorted(groups.items())
                 for _, node in sorted(nodes.items(), key=lambda item: (item[1]['type'] != 'directory', item[0]))]
    directories = []
    for root, node in flattened:
        if not directories or directories[-1]['path'] != root:
            directories.append(dict(path=root, entries=[]))
        directories[-1]['entries'].append(node)
    out = dict(directories=directories)
    if raw['errors']:
        out['errors'] = raw['errors']
    return out


def failure_index(attempts):
    """Compact failure references using AFX reference-backend semantics."""
    failed = []
    for attempt in attempts:
        allowed = {"pass", "not_checked"} if attempt.get("backend") == "cpu" else {"pass"}
        shapes = [shape.get("shape_index") for shape in attempt.get("shape_results", [])
                  if shape.get("correctness") not in allowed]
        if attempt.get("status") != "ok" or shapes:
            failed.append({"attempt_id": attempt.get("id"), "shape_indices": shapes})
    return failed


def associate_evidence(evidence, attempts):
    """AFX manifests and exact diagnostic references establish attempt ownership."""
    def references(value, path):
        if isinstance(value, dict):
            return any(references(item, path) for item in value.values())
        if isinstance(value, list):
            return any(references(item, path) for item in value)
        if isinstance(value, str):
            return re.search(r"(?<![\w/.-])" + re.escape(path) + r"(?![\w/.-])", value) is not None
        return False

    evidence["failures"] = failure_index(attempts)
    for row in evidence["files"]:
        row["associations"] = row.pop("manifest_associations", [])
        row["association_state"] = "referenced" if row["associations"] else "unassociated"
    for attempt in attempts:
        diagnostics = attempt.get("contexts", {}).get("execution", {}).get("diagnostics", {})
        if isinstance(diagnostics, str):
            try:
                diagnostics = json.loads(diagnostics)
            except ValueError:
                diagnostics = {"error": diagnostics}
        for row in evidence["files"]:
            path = Path(row["path"])
            roots = [Path(info["path"]) for info in evidence.get("directories", {}).values()]
            candidates = [path, *(parent for parent in path.parents
                                  if any(root in parent.parents for root in roots))]
            reference = next((str(candidate) for candidate in candidates
                              if references(diagnostics, str(candidate))), None)
            if reference:
                shapes = diagnostics.get("shapes", {}) if isinstance(diagnostics, dict) else {}
                indices = [key for key, value in shapes.items() if references(value, reference)] if isinstance(shapes, dict) else []
                row["associations"].append(dict(attempt_id=attempt.get("id"), shape_indices=indices,
                    reference_path=reference, basis="exact_path_in_afx_diagnostics" if reference == str(path)
                    else "explicit_directory_in_afx_diagnostics"))
                row["association_state"] = "referenced"
    return evidence


def fetch_manifest(job, path, max_bytes=536870912, max_files=10000):
    import stat
    job, path = Path(job), Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('path must be absolute without parent traversal')
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError('symlink artifacts are not fetchable')
    report = json.loads((job / 'result.json').read_text())
    results = Path(report['results_dir'])
    roots = [job / 'torch_compile_debug', results / 'dump', results / 'cache', *shared_dump_roots(job)]
    allowed = any(root == path or root in path.parents for root in roots)
    allowed = allowed or path == job / 'job.log' or (path.parent == job and path.name.startswith('replay-') and path.suffix == '.log')
    allowed = allowed or (results in path.parents and path.suffix == '.log' and path.is_file())
    if not allowed:
        raise ValueError('not a diagnostic artifact of this replay run')
    if not path.exists() or not (path.is_file() or path.is_dir()):
        raise ValueError('artifact is not a regular file or directory')
    root = path if path.is_dir() else path.parent
    rows, skipped = [], []
    batches = diagnostic_manifests(job)

    def add(item):
        mode = item.lstat().st_mode
        if not stat.S_ISREG(mode):
            skipped.append({'path': str(item), 'reason': 'symlink_or_special_file'})
            return
        size = item.stat().st_size
        info = evidence_type(item, size)
        if not info['fetchable']:
            skipped.append({'path': str(item), 'reason': info['reason']})
            return
        associations = [dict(attempt_id=t['attempt_id'], task_id=t['task_id'], seed=t['seed'],
                             backend=t['backend'], basis='afx_manifest', reference_path=t['directory'], shape_indices=[])
                        for batch in batches for t in batch['tasks']
                        if Path(t['directory']) in item.parents or Path(t['inputs']) in item.parents]
        rows.append(dict(path=str(item), remote_path=str(item), relative_path=str(item.relative_to(root)),
                         group='files', size_bytes=size, manifest_associations=associations, **info))

    if path.is_dir():
        def failed(error):
            raise error
        for directory, dirs, names in os.walk(path, followlinks=False, onerror=failed):
            for name in list(dirs):
                child = Path(directory) / name
                if child.is_symlink():
                    skipped.append({'path': str(child), 'reason': 'symlink'})
                    dirs.remove(name)
            dirs.sort()
            for name in sorted(names):
                add(Path(directory) / name)
    else:
        add(path)
    total = sum(row['size_bytes'] for row in rows)
    value = {'remote_path': str(path), 'remote_root': str(root), 'is_directory': path.is_dir(),
             'file_count': len(rows), 'total_bytes': total, 'files': rows, 'skipped': skipped}
    if len(rows) > max_files or total > max_bytes:
        return dict(value, state='limit_exceeded', max_bytes=max_bytes, max_files=max_files, files=[], skipped=[])
    for row in rows:
        item = Path(row['path'])
        if any(p.is_symlink() for p in (item, *item.parents)):
            raise ValueError('artifact changed to symlink')
        row['sha256'] = file_digest(item, row['kind'])
    associated = associate_evidence({'files': rows}, report.get('attempts', []))
    value['files'] = associated['files']
    return dict(value, state='complete')
