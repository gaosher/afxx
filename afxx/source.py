#!/usr/bin/env python3
"""Source snapshots, integrity checks, synchronization and cleanup."""

import os
from pathlib import Path
import shutil
import stat
import sys
from afxx import common as workflow_common


def entry(path):
    mode = path.lstat().st_mode
    workflow_common.require(
        stat.S_ISREG(mode) or stat.S_ISLNK(mode), "not a file: " + str(path)
    )
    return (
        {"mode": stat.S_IMODE(mode), "link": os.readlink(path)}
        if path.is_symlink()
        else {"mode": stat.S_IMODE(mode), "sha256": workflow_common.sha(path)}
    )


def safe_path(root, name):
    p = root / workflow_common.relative(name)
    workflow_common.require(
        not workflow_common.protected(name), "protected file: " + name
    )
    workflow_common.require(
        workflow_common.inside(p.parent.resolve(), root.resolve()),
        "symlink parent escapes source: " + name,
    )
    parent = p.parent
    while parent != root:
        workflow_common.require(
            not parent.is_symlink(), "symlink parent in source: " + name
        )
        parent = parent.parent
    return p


def selected_names(c, source):
    names = set(
        workflow_common.capture(
            [
                "git",
                "-C",
                source,
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
            ]
        ).split("\0")
    ) - {""}
    for name in c["sync"]["include_ignored_paths"]:
        path = safe_path(source, name)
        workflow_common.require(
            path.exists() or path.is_symlink(), "missing included path: " + name
        )
        names.update(
            str(p.relative_to(source))
            for p in path.rglob("*")
            if p.is_file() or p.is_symlink()
        ) if path.is_dir() else names.add(name)
    names = {
        n
        for n in names
        if not workflow_common.protected(n)
        and not any(
            workflow_common.inside(Path(n), Path(e)) for e in c["sync"]["exclude_paths"]
        )
    }
    return {n for n in names if (source / n).exists() or (source / n).is_symlink()}


def snapshot(c, destination):
    source = Path(c["local"]["source_dir"]).resolve()
    names = selected_names(c, source)
    manifest = {}
    for name in sorted(names):
        path = safe_path(source, name)
        if not path.exists() and not path.is_symlink():
            continue  # A tracked deletion is deliberately absent from the snapshot.
        if path.is_symlink():
            workflow_common.require(
                not Path(os.readlink(path)).is_absolute()
                and workflow_common.inside(path.resolve(), source),
                "external source symlink: " + name,
            )
            workflow_common.require(
                not workflow_common.protected(str(path.resolve().relative_to(source))),
                "symlink targets protected file: " + name,
            )
        manifest[name] = entry(path)
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target, follow_symlinks=False)
        workflow_common.require(
            entry(target) == manifest[name], "source changed while copying: " + name
        )
    for name, expected in manifest.items():
        workflow_common.require(
            entry(safe_path(source, name)) == expected,
            "source changed during snapshot: " + name,
        )
    workflow_common.require(
        selected_names(c, source) == set(manifest),
        "source file set changed during snapshot",
    )
    workflow_common.require("build.sh" in manifest, "snapshot must contain build.sh")
    return {
        "files": manifest,
        "sha256": workflow_common.digest(manifest),
        "base_commit": workflow_common.capture(
            ["git", "-C", source, "rev-parse", "HEAD"]
        ).strip(),
    }


def inventory(root):
    names = set()
    for directory, directories, files in os.walk(root, followlinks=False):
        base = Path(directory)
        for name in list(directories):
            path = base / name
            relative_name = str(path.relative_to(root))
            if workflow_common.protected(relative_name):
                directories.remove(name)
            elif path.is_symlink():
                names.add(relative_name)
                directories.remove(name)
        for name in files:
            relative_name = str((base / name).relative_to(root))
            if not workflow_common.protected(relative_name):
                names.add(relative_name)
    return names


def verify(root, manifest):
    for name, expected in manifest["files"].items():
        workflow_common.require(
            entry(safe_path(root, name)) == expected,
            "source checksum mismatch: " + name,
        )
    workflow_common.require(
        workflow_common.digest(manifest["files"]) == manifest["sha256"],
        "manifest hash mismatch",
    )



def matches(root, manifest):
    """Compare actual source bytes, modes and links, excluding build artifacts."""
    try:
        return (root.is_dir() and not root.is_symlink()
                and inventory(root) == set(manifest['files'])
                and workflow_common.digest(manifest['files']) == manifest['sha256']
                and all(entry(safe_path(root, name)) == expected
                        for name, expected in manifest['files'].items()))
    except (OSError, ValueError):
        return False


def prepare_reuse(c, job, manifest, request):
    """Freeze matching remote bytes so later deploys cannot invalidate reuse."""
    from afxx.environment import runtime
    source = Path(c['remote']['source_dir'])
    source_lock = runtime.registry(c).parent / ('source-' + workflow_common.digest(str(source.resolve())) + '.lock')
    with workflow_common.lock(source_lock):
        if not (source / '.af-workflow').is_file() or not matches(source, manifest):
            return False
        workflow_common.require(not job.is_symlink(), 'unsafe job directory')
        job.mkdir(parents=True, exist_ok=True)
        receipt = job / 'request.json'
        workflow_common.require_code(not receipt.exists() or workflow_common.read(receipt) == request,
                                     'REMOTE_PATH_CONFLICT', 'remote run belongs to another request')
        workflow_common.write(receipt, request)
        target = job / 'snapshot'
        workflow_common.require(not target.is_symlink(), 'unsafe snapshot directory')
        if target.exists():
            shutil.rmtree(target)
        target.mkdir()
        for name in manifest['files']:
            destination = safe_path(target, name)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(safe_path(source, name), destination, follow_symlinks=False)
        if not matches(target, manifest):
            shutil.rmtree(target)
            return False
        return True


def cleanup_snapshot(job, reason):
    """Delete only the task-owned snapshot; record cleanup in its existing manifest."""
    path = job / "snapshot"
    report = {"reason": reason, "state": "complete"}
    try:
        workflow_common.require(
            not job.is_symlink() and not path.is_symlink(),
            "refusing symlink snapshot cleanup",
        )
        if path.exists():
            workflow_common.require(path.is_dir(), "snapshot is not a directory")
            shutil.rmtree(path)
    except (OSError, ValueError) as error:
        report.update(state="failed", error=str(error))
        print("Snapshot cleanup failed: " + str(error), file=sys.stderr)
    try:
        manifest = workflow_common.read(job / "source.json")
        manifest["snapshot_cleanup"] = report
        workflow_common.write(job / "source.json", manifest)
    except (OSError, ValueError) as error:
        report.update(state="failed", error=str(error))
        print("Cannot save snapshot cleanup report: " + str(error), file=sys.stderr)
    return report


def sync_source(c, job):
    source = Path(c["remote"]["source_dir"])
    workflow_common.require(
        not source.is_symlink(), "source directory may not be a symlink"
    )
    source.mkdir(parents=True, exist_ok=True)
    marker = source / ".af-workflow"
    workflow_common.require(
        marker.exists() or not any(source.iterdir()),
        "refusing unmanaged remote source directory",
    )
    new = workflow_common.read(job / "source.json")
    verify(job / "snapshot", new)
    request = workflow_common.read(job / "request.json") if (job / "request.json").is_file() else {}
    if not request.get("force") and marker.exists() and matches(source, new):
        workflow_common.update_record(job / 'result.json', source_sync={'state': 'reused', 'sha256': new['sha256']})
        print('[sync] remote source matches snapshot; reusing workspace', flush=True)
        cleanup_snapshot(job, 'source_reused')
        return source, new
    # Mark the dedicated directory before transfer so an interrupted sync can retry.
    # File ownership and previous checksums are not needed for mirror synchronization.
    workflow_common.write(marker, {"managed": True})
    workflow_common.run(
        ["rsync", "-a", "--checksum", "--delete", "--force"]
        + ["--exclude=" + pattern for pattern in workflow_common.SOURCE_EXCLUDES]
        + [str(job / "snapshot") + "/", str(source) + "/"]
    )
    workflow_common.require(
        inventory(source) == set(new["files"]), "source file set mismatch after sync"
    )
    verify(source, new)
    workflow_common.update_record(job / "result.json", source_sync={"state": "synced", "sha256": new["sha256"]})
    cleanup_snapshot(job, "source_sync_verified")
    return source, new
