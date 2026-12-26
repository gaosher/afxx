#!/usr/bin/env python3
"""Install the isolated TensorFlow 1.15 profile during env init.

TF is a separate venv because its Python 3.7 + npu_bridge requirements conflict
with the managed Inductor/PyTorch environment. The packaged installer is shipped
in the immutable runtime bundle, so it also works for pip-installed afxx.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from afxx import common as workflow_common


def install(c, job, *, upgrade=False):
    settings = c.get("tf_env")
    if not settings or not settings["enabled"]:
        return {"state": "skipped"}
    script = Path(__file__).resolve().parents[1] / "resources" / "install_tf115_env.sh"
    workflow_common.require(script.is_file(), "TF installer is missing from afxx runtime")
    root = Path(settings["root"])
    argv = ["bash", str(script), "--root", str(root)]
    for key, flag in (
        ("python", "--python"),
        ("tensorflow_whl", "--tensorflow-whl"),
        ("plugin_whl", "--plugin-whl"),
        ("plugin_dir", "--tfplugin-install-path"),
        ("index_url", "--index-url"),
    ):
        value = settings.get(key)
        if value:
            argv.extend([flag, value])
    argv.extend(["--cann-root", str(Path(c["runtime"]["install_root"]).resolve())])
    if upgrade:
        argv.append("--upgrade")
    env = dict(os.environ)
    for key in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "PIP_TARGET", "PIP_PREFIX", "PIP_USER"):
        env.pop(key, None)
    conda_bin = Path("/opt/conda/bin")
    if not shutil.which("conda") and (conda_bin / "conda").is_file():
        env["PATH"] = str(conda_bin) + os.pathsep + env.get("PATH", "")
    workflow_common.phase(job, "tf_environment")
    workflow_common.run(argv, env=env)
    manifest = root / "env.json"
    workflow_common.require(manifest.is_file(), "TF 环境清单缺失：" + str(manifest))
    report = json.loads(manifest.read_text())
    workflow_common.require(
        report.get("profile") == "tf"
        and report.get("framework") == "TF"
        and report.get("python") == str(root / "venv" / "bin" / "python"),
        "TF 环境清单不完整或路径不匹配",
    )
    workflow_common.update_record(job / "result.json", tf_environment=dict(report, state="ready"))
    return dict(report, state="ready")
