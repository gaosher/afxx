#!/usr/bin/env python3
"""Files required to run a workflow independently of the local repository."""

from pathlib import Path
import tempfile
from afxx import common, runtime_store

FILES = (
    "afxx/worker.py",
    "afxx/runtime_store.py",
    "afxx/__init__.py",
    "afxx/environment/__init__.py",
    "afxx/afx/__init__.py",
    "afxx/environment/python.py",
    "afxx/environment/update_client.py",
    "afxx/environment/bootstrap.py",
    "afxx/environment/cann.py",
    "afxx/common.py",
    "afxx/config.py",
    "afxx/source.py",
    "afxx/environment/runtime.py",
    "afxx/environment/tf_env.py",
    "afxx/environment/agent_cli.py",
    "afxx/resources/install_tf115_env.sh",
    "afxx/execution.py",
    "afxx/evidence_files.py",
    "afxx/ci_package.py",
    "afxx/testing.py",
    "afxx/deploy_client.py",
    "afxx/build_resources.py",
    "afxx/environment/snapshot.py",
    "afxx/afx/replay.py",
    "afxx/afx/fuzz_replay.py",
    "afxx/afx/launcher.py",
    "afxx/afx/managed_client.py",
    "afxx/environment/package_sources.json",
)


def prepare(c):
    """Freeze exact runtime bytes once; editable changes receive a different identity."""
    root = Path(__file__).resolve().parent.parent
    contents = {name: (root / name).read_bytes() for name in FILES}
    files = {name: runtime_store.sha(data) for name, data in contents.items()}
    identity = runtime_store.identity(files)
    cache = Path(c["local"]["state_dir"]) / "runtimes"
    cache.mkdir(parents=True, exist_ok=True)
    with common.lock(cache / ".lock"):
        destination = cache / identity
        if destination.exists():
            runtime_store.verify(destination, identity)
        else:
            with tempfile.TemporaryDirectory(prefix=".prepare-", dir=cache) as temporary:
                staged = Path(temporary) / "runtime"
                for name, data in contents.items():
                    target = staged / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                common.write(staged / "runtime.json", {"sha256": identity, "files": files})
                runtime_store.publish(cache, identity, staged)
    return {"sha256": identity, "path": str(common.remote_workspace(c) / "runtimes" / identity)}
