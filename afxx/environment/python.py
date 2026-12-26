#!/usr/bin/env python3
"""Create an isolated AF venv or update one managed torch_npu/AFX wheel on the NPU host."""

from afxx import common as workflow_common
from afxx import config as workflow_config
from afxx import execution as workflow_execution
from afxx.environment import runtime as workflow_runtime

import argparse
import copy
import datetime
import email
import json
import os
from pathlib import Path
import re
import signal
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request
import urllib.error

try:
    import tomllib
except ImportError:  # Host-side tests on Python <3.11. NPU runner uses Python 3.11.
    import tomli as tomllib
import uuid
import zipfile

from afxx.environment import cann as af_cann_env
from afxx.environment import bootstrap

FIELDS = {
    "uv_bin",
    "base_python",
    "python_dir",
    "state_dir",
    "index_url",
    "torch_index_url",
    "stable_requirements",
    "torch_npu",
    "afx",
}


DISTRIBUTIONS = {"torch_npu": "torch-npu", "afx": "autofusex", "triton_ascend": "triton-ascend"}


MANAGED_UV = "uv==" + bootstrap.UV_VERSION


def require(condition, message):
    workflow_common.require(condition, message)


def url(value):
    p = urllib.parse.urlsplit(value)
    require(
        p.scheme == "https"
        and p.hostname
        and not p.username
        and not p.password
        and not p.query
        and not p.fragment,
        "artifact/index URL must be HTTPS without embedded credentials/query",
    )
    return value


def validate(c, mode, target):
    p = c.get("python_env")
    require(
        isinstance(p, dict) and set(p) - {"triton_ascend", "uv_download_mirror", "python_install_mirror"} == FIELDS,
        "fill the python_env configuration section",
    )
    # Resolve tools on the NPU host, after the configuration has been transferred.
    if p["base_python"] is None:
        p["base_python"] = sys.executable
    p.update(workflow_runtime.resolve_env_tools(p))
    if p["uv_bin"] is None:
        managed = Path(c["runtime"]["venv_dir"]) / "bin/uv"
        if mode == "update" and not managed.exists():
            # Environments initialized by older workflows used an external uv.
            p["uv_bin"] = shutil.which("uv")
            require(p["uv_bin"], "旧环境缺少 uv，请填写 python_env.uv_bin")
        else:
            p["uv_bin"] = str(managed)
    for key in ("uv_bin", "base_python", "state_dir"):
        require(
            isinstance(p[key], str)
            and Path(p[key]).is_absolute()
            and ".." not in Path(p[key]).parts,
            "invalid python_env." + key,
        )
    venv = Path(c["runtime"]["venv_dir"]).resolve()
    require(
        not workflow_common.inside(Path(p["state_dir"]).resolve(), venv),
        "environment state must be outside venv",
    )
    require(
        not workflow_common.inside(Path(p["base_python"]).resolve(), venv),
        "base Python must be outside target venv",
    )
    for key in ("index_url", "torch_index_url"):
        if p[key] is not None:
            url(p[key])
    requirements = p["stable_requirements"]
    require(
        isinstance(requirements, list) and requirements,
        "stable_requirements must be nonempty",
    )
    for value in requirements:
        require(
            isinstance(value, str)
            and re.fullmatch(r"[A-Za-z0-9_.+<>=!,\[\] -]+", value)
            and not value.startswith("-"),
            "stable requirements must be package specifiers, not paths/URLs/options",
        )
        require(
            re.split(r"[<>=!\[ ]", value)[0].lower().replace("_", "-")
            not in {"torch-npu", "autofusex", "autofusedebugger", "triton-ascend"},
            "frequently updated components cannot be stable requirements",
        )
    require(
        any(re.fullmatch(r"torch==[A-Za-z0-9_.+]+", value) for value in requirements),
        "pin torch with torch==VERSION",
    )
    require(
        isinstance(p["torch_npu"], dict)
        and set(p["torch_npu"]) == {"version", "date", "url_template", "sha256"},
        "invalid torch_npu configuration",
    )
    require(
        isinstance(p["afx"], dict)
        and set(p["afx"]) == {"version"},
        "invalid AFX configuration",
    )
    for name in ("torch_npu",):
        checksum = p[name]["sha256"]
        require(
            checksum is None
            or isinstance(checksum, str)
            and re.fullmatch("[0-9a-f]{64}", checksum),
            "invalid artifact sha256",
        )
    if target in (None, "torch_npu"):
        daily = p["torch_npu"]
        require(
            isinstance(daily["version"], str)
            and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", daily["version"]),
            "invalid torch_npu version",
        )
        require(
            isinstance(daily["date"], str)
            and (daily["date"] == "latest" or re.fullmatch("[0-9]{8}", daily["date"])),
            "torch_npu.date must be YYYYMMDD or latest",
        )
        if daily["date"] != "latest":
            datetime.datetime.strptime(daily["date"], "%Y%m%d")
        require(
            daily["date"] != "latest" or daily["sha256"] is None,
            "latest cannot reuse a checksum from an older Daily",
        )
        require(isinstance(daily["url_template"], str), "fill torch_npu.url_template")
        url(
            daily["url_template"].format(
                version=daily["version"], date=daily["date"], python_tag="py311"
            )
        )
    if target in (None, "afx"):
        version = p["afx"]["version"]
        require(
            isinstance(version, str) and (version == "latest" or re.fullmatch(
                r"[0-9]+(?:[.][0-9a-zA-Z]+)*(?:[a-zA-Z]+[0-9]+)?", version)),
            "afx.version must be latest or an exact release version",
        )
    triton = p.get("triton_ascend")
    if triton is not None:
        require(isinstance(triton, dict) and set(triton) == {"version"}, "invalid triton_ascend configuration")
        version = triton["version"]
        require(isinstance(version, str) and re.fullmatch(r"latest|[0-9][A-Za-z0-9.+_-]*", version),
                "triton_ascend.version must be latest or an exact version")
    return p


def clean_env():
    env = dict(os.environ)
    for key in (
        "PYTHONPATH",
        "PYTHONHOME",
        "VIRTUAL_ENV",
        "PIP_TARGET",
        "PIP_PREFIX",
        "PIP_USER",
    ):
        env.pop(key, None)
    for key in list(env):
        if key.startswith(("UV_", "PIP_")):
            env.pop(key)
    env.update(
        PYTHONNOUSERSITE="1", PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_NO_INPUT="1"
    )
    return env


def ordinary_indexes(c, *, fallback=False):
    primary = c['python_env'].get('index_url') or workflow_config.package_source('python_index')
    official = workflow_config.package_source('python_fallback_index')
    if primary.rstrip('/') == official.rstrip('/'):
        return [{'name': 'pypi', 'url': official, 'default': True}]
    if fallback:
        return [{'name': 'primary', 'url': primary},
                {'name': 'pypi', 'url': official, 'default': True}]
    return [{'name': 'primary', 'url': primary, 'default': True}]


def uv_env(c, *, fallback=False):
    env = clean_env()
    env["UV_CACHE_DIR"] = str(Path(c["python_env"]["state_dir"]) / "uv-cache")
    env["UV_PYTHON_DOWNLOADS"] = "never"
    indexes = ordinary_indexes(c, fallback=fallback)
    env['UV_DEFAULT_INDEX'] = indexes[-1]['url']
    if len(indexes) > 1:
        env['UV_INDEX'] = indexes[0]['url']
    env['UV_INDEX_STRATEGY'] = 'unsafe-first-match'
    return env


def uv(c, args, job):
    print(
        "uv " + " ".join(args[:2]) + " (log: " + str(job / "uv.log") + ")", flush=True
    )
    configured = args[:2] == ['pip', 'compile'] and (job / 'uv.toml').is_file()
    env = uv_env(c)
    if configured:
        # Named project indexes must remain authoritative for dedicated packages.
        env.pop('UV_INDEX', None)
        env.pop('UV_DEFAULT_INDEX', None)
    config_path = job / "uv.toml"
    log_path = job / "uv.log"

    def run():
        with log_path.open("a") as log:
            return workflow_common.run(
                [c["python_env"]["uv_bin"],
                 *(["--config-file", str(config_path)] if configured else ["--no-config"]), *args],
                env=env, stdout=log, stderr=subprocess.STDOUT,
            )

    offset = log_path.stat().st_size if log_path.exists() else 0
    try:
        return run()
    except subprocess.CalledProcessError:
        with log_path.open("rb") as log:
            log.seek(offset)
            diagnostic = log.read().decode(errors="replace")
        missing = re.search(
            r"there (?:is|are) no (?:version|versions)|was not found in the package registry",
            diagnostic, re.IGNORECASE,
        )
        if (args[:2] != ["pip", "compile"] or "No solution found" not in diagnostic
                or not missing or len(ordinary_indexes(c, fallback=True)) == 1):
            raise
    print("[python] 主源缺少所需包或版本，启用 PyPI 备用源重试依赖解析；详情见 "
          + str(log_path), flush=True)
    if configured:
        indexes = tomllib.loads(config_path.read_text())["index"]
        indexes = ordinary_indexes(c, fallback=True) + [i for i in indexes if i.get("explicit")]
        config_path = job / "uv-fallback.toml"
        config_path.write_text('index-strategy = "unsafe-first-match"\n' + ''.join(
            '\n[[index]]\n' + ''.join(k + ' = ' + json.dumps(v) + '\n' for k, v in i.items())
            for i in indexes))
    else:
        env = uv_env(c, fallback=True)
    return run()


def packages(c):
    text = workflow_common.capture(
        [
            c["python_env"]["uv_bin"],
            "--no-config",
            "pip",
            "list",
            "--python",
            workflow_runtime.python(c),
            "--format=json",
        ],
        env=uv_env(c),
    )
    return {
        re.sub("[-_.]+", "-", item["name"]).lower(): item["version"]
        for item in json.loads(text)
    }


def read_lock(path):
    path = Path(path)
    data = tomllib.loads(path.read_text())

    def normalize(value):
        if isinstance(value, list):
            return [normalize(v) for v in value]
        if isinstance(value, dict):
            return {
                k: str((path.parent / v).resolve()) if k == "path" else normalize(v)
                for k, v in value.items()
            }
        return value

    return {p["name"]: normalize(p) for p in data["packages"]}


def resolve(c, artifacts, job, previous=None, changed=(), triton_version=None):
    p = c["python_env"]
    roots = list(
        dict.fromkeys(
            [
                "pip",
                "packaging",
                "nnsmith-autofusex==0.1.2.post2",
                *p["stable_requirements"],
            ]
        )
    )
    if Path(p["uv_bin"]) == Path(c["runtime"]["venv_dir"]) / "bin/uv":
        roots.append(MANAGED_UV)
    if previous:
        # Keep installed packages as roots, while constraints below protect only
        # packages outside the selected components' dependency closure.
        roots = [name for name in read_lock(previous) if name not in ("torch", "torch-npu", "autofusex", "triton-ascend")]
        roots += [value for value in p["stable_requirements"] if value.startswith("torch==")]
    roots += [
        "torch-npu @ " + Path(artifacts["torch_npu"]["path"]).as_uri(),
        ("autofusex[execution]" if previous is None or "autofusex" in changed else "autofusex")
        + " @ " + Path(artifacts["afx"]["path"]).as_uri(),
    ]
    if triton_version:
        roots.append("triton==" + triton_version)
    if "triton_ascend" in artifacts:
        roots.append("triton-ascend @ " + Path(artifacts["triton_ascend"]["path"]).as_uri())
        # uv source bindings apply to project dependencies; retain the wheel's
        # specifiers and markers when promoting its direct requirements.
        roots.extend(value for value in artifacts["triton_ascend"].get("metadata", {}).get("requires", [])
                     if re.split(r"[ <>=!;\[(@]", value.strip())[0].lower().replace("_", "-")
                     not in {"torch", *DISTRIBUTIONS.values()})
    text = '[project]\nname = "afxx-environment"\nversion = "0.0.0"\nrequires-python = ">=3.11,<3.12"\n'
    text += "dependencies = " + json.dumps(roots) + "\n"
    for index in ordinary_indexes(c):
        text += '\n[[tool.uv.index]]\n' + ''.join(
            key + ' = ' + json.dumps(value) + '\n' for key, value in index.items())
    sources = {}
    triton = artifacts.get("triton_ascend")
    if triton:
        # Bind only this wheel's declared dependencies, not the global package index.
        dependencies = {
            re.split(r"[ <>=!;\[(@]", value.strip())[0].lower().replace("_", "-")
            for value in triton.get("metadata", {}).get("requires", [])
        } - {"torch", *DISTRIBUTIONS.values()}
        if dependencies:
            text += ('\n[[tool.uv.index]]\nname = "triton-ascend-dependencies"\nexplicit = true\nurl = '
                     + json.dumps(workflow_config.package_source("triton_ascend_dependency_index")) + "\n")
            sources.update({name: "triton-ascend-dependencies" for name in dependencies})
    if p["torch_index_url"]:
        text += (
            '\n[[tool.uv.index]]\nname = "torch-cpu"\nexplicit = true\nurl = '
            + json.dumps(p["torch_index_url"])
            + "\n"
        )
        if p["torch_index_url"].rstrip("/") == workflow_config.package_source("torch_cpu_index").rstrip("/"):
            text += 'format = "flat"\n'
        sources["torch"] = "torch-cpu"
    # Explicit configuration keeps named indexes active despite disabling ambient config.
    indexes = text[text.find("\n[[tool.uv.index]]"):] if "[[tool.uv.index]]" in text else ""
    (job / "uv.toml").write_text('index-strategy = "unsafe-first-match"\n'
                                  + indexes.replace("tool.uv.index", "index"))
    if sources:
        text += "\n[tool.uv.sources]\n"
        text += "".join(json.dumps(name) + " = { index = " + json.dumps(index) + " }\n"
                        for name, index in sorted(sources.items()))
    project = job / "pyproject.toml"
    project.write_text(text)
    locks = Path(p["state_dir"]) / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=locks) as staging:
        locked = Path(staging) / "pylock.toml"
        command = [
            "pip",
            "compile",
            str(project),
            "--python",
            workflow_runtime.python(c),
            "--no-header",
            "--format",
            "pylock.toml",
            "--output-file",
            str(locked),
        ]
        if previous:
            # Seed uv's output preferences so compatible installed dependencies
            # stay at their current versions rather than drifting to latest.
            old_records = read_lock(previous)
            if all(any(key in row for key in ("wheels", "sdist", "archive", "directory", "vcs"))
                   for row in old_records.values()):
                content = Path(previous).read_text()
                content = re.sub(r'(?m)^(\s*path\s*=\s*)("[^"\n]*")',
                                 lambda match: match[1] + json.dumps(str((Path(previous).parent / json.loads(match[2])).resolve())), content)
                locked.write_text(content)
            constraints = job / "stable-constraints.txt"
            constraints.write_text(
                "".join(
                    name + "==" + record["version"] + "\n"
                    for name, record in read_lock(previous).items()
                    if name not in changed and "version" in record
                )
            )
            command.extend(["--constraints", str(constraints)])
        uv(c, command, job)
        # uv writes absolute archive paths for direct wheel references. Keep the
        # lock portable across workflow roots without changing remote registry URLs.
        content = locked.read_text()
        for item in artifacts.values():
            wheel = Path(item["path"])
            relative = os.path.relpath(wheel, locked.parent)
            content = content.replace(
                "path = " + json.dumps(str(wheel)), "path = " + json.dumps(relative)
            )
        locked.write_text(content)
        if previous:
            old = {k: v for k, v in read_lock(previous).items() if k not in changed}
            new = {k: v for k, v in read_lock(locked).items() if k not in changed}
            require(
                all(name in new and new[name].get("version") == record.get("version") for name, record in old.items()),
                "update would change unselected packages",
            )
        # Both locations have the same depth so uv's relative wheel paths remain valid.
        destination = locks / workflow_common.sha(locked) / locked.name
        destination.parent.mkdir(exist_ok=True)
        locked.replace(destination)
    project.unlink()
    if previous:
        constraints.unlink()
    return destination


def sync(c, locked, job, component=None):
    args = ["pip", "sync", str(locked), "--python", workflow_runtime.python(c)]
    for name in component or ():
        args += ["--reinstall-package", name]
    uv(c, args, job)


def selected_daily(daily, tag, today=None):
    if daily["date"] != "latest":
        return daily["date"]
    today = today or datetime.datetime.now(datetime.timezone.utc).date()
    for offset in range(31):
        date = (today - datetime.timedelta(days=offset)).strftime("%Y%m%d")
        address = daily["url_template"].format(
            version=daily["version"], date=date, python_tag=tag
        )
        try:
            with urllib.request.urlopen(
                urllib.request.Request(address, method="HEAD"), timeout=30
            ) as response:
                require(response.status == 200, "unexpected Daily response")
                return date
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise RuntimeError(
                    "Daily discovery failed with HTTP " + str(error.code)
                ) from None
    raise ValueError("no published Daily in the last 31 UTC dates")


def fetch(source, destination, checksum=None):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.startswith("https:"):
        url(source)
        try:
            with (
                urllib.request.urlopen(source, timeout=60) as response,
                destination.open("xb") as output,
            ):
                require(
                    urllib.parse.urlsplit(response.url).scheme == "https",
                    "insecure artifact redirect",
                )
                shutil.copyfileobj(response, output)
        except urllib.error.HTTPError as exc:
            reason = {404: "下载地址不存在，请核对指定日期/版本及 url_template；也可选择其他已发布日期或 latest",
                      401: "下载源要求身份认证", 403: "下载源拒绝访问",
                      429: "下载源限流，请稍后重试"}.get(exc.code, "下载源返回 HTTP 错误")
            if 500 <= exc.code < 600:
                reason = "下载源服务异常，请稍后重试"
            raise workflow_common.WorkflowError(
                "ARTIFACT_DOWNLOAD_FAILED", f"包下载失败：HTTP {exc.code}；{reason}；URL: {source}",
                {"url": source, "http_status": exc.code, "reason": reason}) from None
        except urllib.error.URLError as exc:
            reason = "连接失败或超时，请检查网络及下载源"
            raise workflow_common.WorkflowError(
                "ARTIFACT_DOWNLOAD_FAILED", f"包下载失败：{reason}；URL: {source}",
                {"url": source, "error_type": type(exc.reason).__name__, "reason": reason}) from None
        except Exception as exc:
            raise workflow_common.WorkflowError(
                "ARTIFACT_DOWNLOAD_FAILED", f"包下载或写入失败：{type(exc).__name__}；URL: {source}",
                {"url": source, "error_type": type(exc).__name__}) from None
    else:
        shutil.copyfile(source, destination)
    actual = workflow_common.sha(destination)
    require(checksum is None or checksum == actual, "artifact checksum mismatch")
    return actual


def wheel_info(path, expected):
    with zipfile.ZipFile(path) as archive:
        names = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
        require(len(names) == 1, "wheel must contain exactly one METADATA file")
        info = email.message_from_bytes(archive.read(names[0]))
    require(
        bool(info["Name"]) and bool(info["Version"]),
        "wheel metadata lacks name/version",
    )
    name = re.sub("[-_.]+", "-", info["Name"]).lower()
    require(name == expected, "unexpected wheel distribution: " + name)
    return {
        "name": name,
        "version": info["Version"],
        "requires": info.get_all("Requires-Dist", []),
        "extras": info.get_all("Provides-Extra", []),
        "requires_python": info.get("Requires-Python"),
    }


def compatible_wheels(c, names):
    script = """import json,sys
from packaging.tags import sys_tags
from packaging.utils import parse_wheel_filename
tags=set(sys_tags()); result=[]
for name in json.loads(sys.argv[1]):
 try:
  _,_,_,wheel_tags=parse_wheel_filename(name)
  if tags.intersection(wheel_tags): result.append(name)
 except ValueError: pass
print(json.dumps(result))
"""
    return json.loads(
        workflow_common.capture(
            [workflow_runtime.python(c), "-I", "-c", script, json.dumps(names)],
            env=clean_env(),
        )
    )


def artifact(c, target, job):
    cache = Path(c["python_env"]["state_dir"]) / "wheels"
    cache.mkdir(parents=True, exist_ok=True)
    pins = c.get("environment_lock")
    if pins:
        digest = pins["wheels"][target]
        require(
            isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest),
            "invalid frozen wheel hash",
        )
        for path in sorted((cache / digest).glob("*.whl")):
            require(
                workflow_common.sha(path) == digest,
                "cached wheel checksum mismatch: " + path.name,
            )
            if compatible_wheels(c, [path.name]):
                dist = DISTRIBUTIONS[target]
                metadata = wheel_info(path, dist)
                if target in ("afx", "triton_ascend") and c["python_env"][target].get("version") not in (
                    None,
                    "latest",
                ):
                    require(
                        metadata["version"] == c["python_env"][target]["version"],
                        "cached wheel version mismatch",
                    )
                return {
                    "path": str(path),
                    "sha256": digest,
                    "metadata": metadata,
                    "source": dict(c["python_env"][target]),
                }
    with tempfile.TemporaryDirectory(dir=cache) as staging:
        return cache_wheel(c, target, job, Path(staging), cache)


def cache_wheel(c, target, job, staging, cache):
    p = c["python_env"]
    if target in ("afx", "triton_ascend"):
        version = p[target]["version"]
        distribution = DISTRIBUTIONS[target]
        # Ignore host pip configuration so the default official PyPI index is used.
        env = dict(clean_env(), PIP_CONFIG_FILE=os.devnull)
        workflow_common.run(
            [
                workflow_runtime.python(c),
                "-I",
                "-m",
                "pip",
                "download",
                "--no-deps",
                "--only-binary=:all:",
                "--dest",
                staging,
                distribution if version == "latest" else distribution + "==" + version,
                *(["--index-url", workflow_config.package_source("triton_ascend_dependency_index"),
                   "--extra-index-url", workflow_config.package_source("triton_ascend_nightly_index")]
                  if target == "triton_ascend" else []),
            ],
            env=env,
            stdout=sys.stderr,
        )
        candidates = list(staging.glob("*.whl"))
        require(len(candidates) == 1, "expected one " + distribution + " wheel")
        path = candidates[0]
        name = path.name
        require(
            compatible_wheels(c, [name]) == [name],
            distribution + " wheel incompatible with this interpreter/platform",
        )
        info = wheel_info(path, distribution)
        if version != "latest":
            require(
                info["version"] == version,
                distribution + " wheel version differs from configured version",
            )
        require(
            target != "afx" or "execution" in info["extras"],
            "AFX wheel must provide execution dependencies",
        )
    else:
        tag = workflow_common.capture(
            [
                workflow_runtime.python(c),
                "-I",
                "-c",
                'import sys; print(f"py{sys.version_info.major}{sys.version_info.minor}")',
            ],
            env=clean_env(),
        ).strip()
        daily = p["torch_npu"]
        date = selected_daily(daily, tag)
        source = daily["url_template"].format(
            version=daily["version"], date=date, python_tag=tag
        )
        workflow_common.update_record(
            job / "result.json",
            daily_selection={"date": date, "url": source, "python_tag": tag},
        )
        archive_path = staging / "torch_npu_daily.tar.gz"
        archive_sha = fetch(source, archive_path, daily["sha256"])
        with tarfile.open(archive_path, "r:gz") as archive:
            members = [
                m
                for m in archive.getmembers()
                if m.isfile()
                and Path(m.name).name.startswith("torch_npu-")
                and m.name.endswith(".whl")
            ]
            matches = compatible_wheels(c, [Path(m.name).name for m in members])
            candidates = [m for m in members if Path(m.name).name in matches]
            require(
                len(candidates) == 1,
                "Daily archive must have exactly one compatible torch_npu wheel",
            )
            member = candidates[0]
            path = staging / Path(member.name).name
            # Copy only a regular wheel to a controlled basename; never extract archive paths.
            with archive.extractfile(member) as incoming, path.open("xb") as output:
                shutil.copyfileobj(incoming, output)
        info = wheel_info(path, "torch-npu")
        require(
            info["version"].split(".post")[0].split(".dev")[0] == daily["version"],
            "Daily wheel version differs from configured series",
        )
    digest = workflow_common.sha(path)
    dest = cache / digest / path.name
    dest.parent.mkdir(exist_ok=True)
    if not dest.exists() or workflow_common.sha(dest) != digest:
        path.replace(dest)
    source_config = dict(p[target])
    if target == "torch_npu":
        source_config.update(date=date, sha256=archive_sha)
    elif source_config.get("version") == "latest":
        source_config["version"] = info["version"]
    return {
        "path": str(dest),
        "sha256": digest,
        "metadata": info,
        "source": source_config,
    }


def verify(c, job, rollback=False, *, initial=False):
    env = workflow_runtime.environment(c)
    workflow_runtime.venv_preflight(c, env, job, "full")
    if initial or not workflow_runtime.registry(c).with_suffix(".json").exists():
        # deploy verifies AF libraries after installing its freshly built package.
        return
    evidence = workflow_runtime.probe(c, env, job)
    if rollback:
        previous = workflow_common.read(job / "result.json").get("rollback", {})
        workflow_common.update_record(
            job / "result.json", rollback=dict(previous, runtime=evidence)
        )
    else:
        workflow_common.update_record(job / "result.json", runtime=evidence)


def state_path(c):
    return workflow_runtime.env_manifest_path(c)


def ready(c, artifacts, locked, cann, cann_config):
    return {
        "state": "ready",
        "manager": "uv",
        "packages": packages(c),
        "runtime": c["runtime"],
        "connection": c["connection"],
        "stable_requirements": c["python_env"]["stable_requirements"],
        "cann": cann,
        "cann_config": cann_config,
        "artifacts": artifacts,
        "lock": {"path": str(locked), "sha256": workflow_common.sha(locked)},
        "python": workflow_common.capture(
            [workflow_runtime.python(c), "--version"], env=clean_env()
        ).strip(),
        "uv_version": workflow_common.capture(
            [c["python_env"]["uv_bin"], "--version"], env=uv_env(c)
        ).strip(),
    }


def restore_lock(c, pins):
    import hashlib

    content = pins["pylock"].encode()
    digest = hashlib.sha256(content).hexdigest()
    require(digest == pins["pylock_sha256"], "frozen Python lock hash mismatch")
    path = Path(c["python_env"]["state_dir"]) / "locks" / digest / "pylock.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(content)
    Path(out.name).replace(path)
    return path


def installed_cann(c, job):
    report = workflow_common.read(job / "result.json")["cann"]
    receipt = Path(c["runtime"]["install_root"]) / ".af-cann-bootstrap.json"
    source = workflow_common.read(receipt) if receipt.is_file() else report
    release = report.get("installed_release") or source.get("release")
    require(
        isinstance(release, str) and re.fullmatch(r"\d{8,}", release),
        "missing CANN release timestamp",
    )
    components = source.get("components", [])
    return {
        "version": report.get("installed_version") or source["version"].split("~")[0],
        "release": release,
        "date": release[:8],
        "packages": [[item["component"], item["name"]] for item in components] if components else source.get("packages", []),
        "artifacts": [{"name": item["name"], "sha256": item["sha256"]} for item in components] if components else [
            {"name": Path(item["path"]).name, "sha256": item["sha256"]}
            for item in source.get("artifacts", [])
        ],
        "hardware": source.get("hardware", []),
        "components": source.get("components", []),
    }


def install(c, job):
    p = c["python_env"]
    target = Path(c["runtime"]["venv_dir"])
    if target.exists() or target.is_symlink():
        raise workflow_common.WorkflowError(
            "VENV_EXISTS",
            "目标 venv 已存在：" + str(target) + "；env init 仅用于创建新环境，请改用 afxx env update 更新已有环境，或更换 afxx_root 后重新 init。",
        )
    if state_path(c).is_file():
        previous = workflow_common.read(state_path(c))
        require(
            c.get("environment_lock") and previous.get("runtime") == c["runtime"],
            "environment state directory already contains a manifest; use a fresh afxx_root",
        )
    workflow_common.phase(job, "python_check")
    bootstrap.check_python(p["base_python"], job)
    af_cann_env.ensure(c, job)
    workflow_common.phase(job, "venv_create")
    managed_uv = Path(p["uv_bin"]) == target / "bin/uv"
    if managed_uv:
        workflow_common.run(
            [p["base_python"], "-I", "-m", "venv", str(target)], env=clean_env()
        )
    else:
        uv(c, ["venv", "--python", p["base_python"], "--seed", str(target)], job)
    workflow_common.write(state_path(c), {"state": "installing", "manager": "uv"})
    try:
        workflow_common.phase(job, "python_tools")
        if managed_uv:
            index = ["--index-url", p["index_url"]] if p["index_url"] else []
            workflow_common.run(
                [
                    workflow_runtime.python(c),
                    "-I",
                    "-m",
                    "pip",
                    "install",
                    *index,
                    MANAGED_UV,
                ],
                env=clean_env(),
            )
        # Bootstrap only the wheel-tag reader; the final complete lock includes it too.
        uv(
            c,
            ["pip", "install", "--python", workflow_runtime.python(c), "packaging"],
            job,
        )
        workflow_common.phase(job, "package_download")
        artifacts = {name: artifact(c, name, job) for name in DISTRIBUTIONS
                     if name != "triton_ascend" or c["python_env"].get(name) is not None}
        workflow_common.phase(job, "dependency_resolve")
        pins = c.get("environment_lock")
        if pins:
            require(
                workflow_common.capture(
                    [workflow_runtime.python(c), "--version"], env=clean_env()
                ).strip()
                == pins["python"],
                "frozen Python interpreter version mismatch",
            )
            require(
                {k: v["sha256"] for k, v in artifacts.items()} == pins["wheels"],
                "frozen wheel hash mismatch",
            )
            locked = restore_lock(c, pins)
        else:
            locked = resolve(c, artifacts, job)
        workflow_common.phase(job, "package_install")
        sync(c, locked, job)
        workflow_common.phase(job, "environment_verify")
        verify(c, job, initial=True)
        workflow_common.phase(job, "environment_record")
        cann = installed_cann(c, job)
        manifest = ready(
            c, artifacts, locked, cann, dict(c.get("cann", {}), date=cann["date"])
        )
        if pins:
            require(
                manifest["packages"] == pins["packages"],
                "frozen Python package inventory mismatch",
            )
            require(
                cann == pins["cann"], "frozen CANN release or package hashes differ"
            )
        workflow_common.write(state_path(c), manifest)
    except BaseException:
        workflow_common.write(state_path(c), {"state": "invalid", "manager": "uv"})
        raise
    if c.get("tf_env") and c["tf_env"]["enabled"]:
        # TF is an independent profile, installed after the managed Inductor venv.
        from afxx.environment import tf_env
        tf_env.install(c, job)


def validate_selection(selection):
    selection = {k: v for k, v in selection.items() if v is not None and v is not False}
    workflow_common.require_code(bool(selection), "INVALID_ARGUMENT",
                                 "请指定具体组件：--agent-cli、--afx、--torch-npu、--torch、--triton-ascend、--cann 或 --tf；例如 afxx env update --afx")
    workflow_common.require_code(not set(selection) - {"agent_cli", "torch", "torch_npu", "afx", "triton_ascend", "cann", "ops", "tf", "triton"},
                                 "INVALID_ARGUMENT", "unknown update component")
    if "tf" in selection:
        selection["tf"] = True
    if "triton" in selection:
        workflow_common.require_code("triton_ascend" in selection and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", selection["triton"]),
                                     "INVALID_ARGUMENT", "triton requires an exact version and triton_ascend")
    workflow_common.require_code(not selection.get("ops") or "cann" in selection,
                                 "INVALID_ARGUMENT", "--ops requires --cann")
    for name in ("torch_npu", "cann"):
        value = selection.get(name)
        if value is not None:
            valid = isinstance(value, str) and (value == "latest" or bool(re.fullmatch(r"[0-9]{8}", value)))
            if valid and value != "latest":
                try:
                    datetime.datetime.strptime(value, "%Y%m%d")
                except ValueError:
                    valid = False
            workflow_common.require_code(valid, "INVALID_ARGUMENT", name + " must be YYYYMMDD or latest")
    if "torch" in selection:
        workflow_common.require_code(bool(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:\+[A-Za-z0-9.]+)?", selection["torch"])),
                                     "INVALID_ARGUMENT", "--torch requires an exact version")
    for name in ("afx", "triton_ascend"):
        if name in selection:
            workflow_common.require_code(bool(re.fullmatch(r"latest|[0-9][A-Za-z0-9.+_-]*", selection[name])),
                                         "INVALID_ARGUMENT", "--" + name.replace("_", "-") + " requires a version or latest")
    return selection


def update_config(c, before, selection):
    """Use the recorded installed environment, never init's desired package versions."""
    result = copy.deepcopy(c)
    result.pop("environment_lock", None)
    p = result["python_env"]
    p["stable_requirements"] = list(before["stable_requirements"])
    for name in ("torch_npu", "afx"):
        p[name] = dict(before["artifacts"][name]["source"])
    p["triton_ascend"] = (dict(before["artifacts"]["triton_ascend"]["source"])
                          if "triton_ascend" in before["artifacts"] else None)
    actual_torch = before["packages"]["torch"]
    target_torch = selection.get("torch", actual_torch)
    workflow_common.require_code(target_torch == actual_torch or "torch_npu" in selection,
                                 "INVALID_ARGUMENT", "changing torch requires --torch-npu DATE|latest")
    p["stable_requirements"] = ["torch==" + target_torch if v.startswith("torch==") else v
                                for v in p["stable_requirements"]]
    # Keep explicit source overrides when updating an installed environment.
    configured_index = p["torch_index_url"]
    default_index = workflow_config.package_source("torch_cpu_index")
    if configured_index is None or configured_index == default_index:
        p["torch_index_url"] = default_index if target_torch.endswith("+cpu") else None
    if "torch_npu" in selection:
        p["torch_npu"].update(version=target_torch.split("+")[0], date=selection["torch_npu"], sha256=None)
    if "afx" in selection:
        p["afx"] = {"version": selection["afx"]}
    if "triton_ascend" in selection:
        p["triton_ascend"] = {"version": selection["triton_ascend"]}
    return result


def planned_components(c, before, job, selection):
    plan = []
    for name in DISTRIBUTIONS:
        if name not in selection:
            continue
        candidate = artifact(c, name, job)
        if candidate["sha256"] != before["artifacts"].get(name, {}).get("sha256"):
            plan.append((name, candidate))
    return plan


def config_updates(selection, inventory, artifacts, cann):
    """Resolved scalar pins only; never return an init-time latest selector."""
    values = {}
    if "torch" in selection or "torch_npu" in selection:
        values["torch_version"] = inventory["torch"]
    if "torch_npu" in selection:
        source = artifacts["torch_npu"]["source"]
        values["torch_npu"] = {k: source[k] for k in ("date", "version", "sha256")}
    if "afx" in selection:
        values["afx"] = {"version": inventory["autofusex"]}
    if "triton_ascend" in selection:
        values["triton_ascend"] = {"version": inventory["triton-ascend"]}
    return {**({"python_env": values} if values else {}),
            **({"cann": {"date": cann["date"]}} if "cann" in selection else {})}


def valid_artifact(item):
    path = Path(item.get("path", ""))
    return path.is_file() and workflow_common.sha(path) == item.get("sha256")


def update_baseline(c, before, actual, job):
    """Reconcile provenance and an exact rollback lock before mutating the venv."""
    baseline = copy.deepcopy(before)
    baseline.update(packages=actual, runtime=c["runtime"], connection=c["connection"])
    baseline["stable_requirements"] = [name + "==" + version for name, version in actual.items()
                                       if name not in ("autofusex", "torch-npu", "triton-ascend")]
    baseline_config = update_config(c, baseline, {})
    drift = {name: {"recorded": before["packages"].get(name), "actual": actual.get(name)}
             for name in before["packages"].keys() | actual.keys()
             if before["packages"].get(name) != actual.get(name)}
    workflow_common.update_record(job / "result.json", environment_drift=drift)
    rebuilt = bool(drift)
    for name, distribution in DISTRIBUTIONS.items():
        if name == "triton_ascend" and distribution not in actual:
            baseline["artifacts"].pop(name, None)
            continue
        item = baseline["artifacts"].get(name, {})
        if actual.get(distribution) == before["packages"].get(distribution) and valid_artifact(item):
            continue
        if name in ("afx", "triton_ascend"):
            baseline_config["python_env"][name] = {"version": actual[distribution]}
        elif actual.get(distribution) != before["packages"].get(distribution):
            match = re.fullmatch(r"(\d+\.\d+\.\d+).*\.dev(\d{8})", actual[distribution])
            workflow_common.require_code(match is not None, "UPDATE_BASELINE_UNAVAILABLE",
                                         "cannot recover installed torch-npu Daily: " + actual[distribution])
            baseline_config["python_env"][name].update(version=match[1], date=match[2], sha256=None)
        candidate = artifact(baseline_config, name, job)
        workflow_common.require_code(candidate["metadata"]["version"] == actual[distribution],
                                     "UPDATE_BASELINE_UNAVAILABLE", "recovered wheel differs from installed " + distribution)
        baseline["artifacts"][name] = candidate
        rebuilt = True
    locked = Path(before["lock"]["path"])
    if rebuilt or not locked.is_file() or workflow_common.sha(locked) != before["lock"]["sha256"]:
        # A synthetic constraint input describes reality, not the stale init lock.
        inventory = job / "baseline-inventory.toml"
        inventory.write_text("".join("[[packages]]\nname = " + json.dumps(name)
                                     + "\nversion = " + json.dumps(version) + "\n"
                                     for name, version in sorted(actual.items())))
        locked = resolve(baseline_config, baseline["artifacts"], job, previous=inventory)
        require({name: row["version"] for name, row in read_lock(locked).items()} == actual,
                "resolved rollback baseline differs from installed packages")
        baseline["lock"] = {"path": str(locked), "sha256": workflow_common.sha(locked)}
    return baseline


def dependency_changes(c, changed, artifacts):
    """Permit dependency changes, but never implicitly update another key component."""
    code = """
import importlib.metadata as md,json,re
from packaging.requirements import Requirement
out={}
for dist in md.distributions():
 name=re.sub('[-_.]+','-',dist.metadata['Name']).lower()
 out[name]=[re.sub('[-_.]+','-',Requirement(v).name).lower() for v in dist.requires or []]
print(json.dumps(out))
"""
    graph = json.loads(workflow_common.capture([workflow_runtime.python(c), "-I", "-c", code], env=clean_env()))
    for item in artifacts.values():
        info = item.get("metadata", {})
        name = info.get("name", "").lower().replace("_", "-")
        if name:
            graph.setdefault(name, []).extend(re.split(r"[ <>=!;\[(@]", value)[0].lower().replace("_", "-")
                                             for value in info.get("requires", []))
    allowed = set(changed)
    pending = list(changed)
    protected = {"torch", "torch-npu", "autofusex", "triton-ascend"} - allowed
    while pending:
        for name in graph.get(pending.pop(), []):
            if name not in allowed and name not in protected:
                allowed.add(name)
                pending.append(name)
    return sorted(allowed)


def update(c, job, selection):
    selection = validate_selection(selection)
    if set(selection) == {"agent_cli"}:
        return
    marker = state_path(c)
    require(marker.is_file(), "update only accepts environments created by this installer")
    before = workflow_common.read(marker)
    require(before["state"] == "ready" and before.get("manager") == "uv", "requires a ready uv-managed environment")
    targets = ("venv_dir", "install_root") if "cann" in selection else ("venv_dir",)
    require(all(Path(c["runtime"][key]).resolve() == Path(before["runtime"][key]).resolve()
                for key in targets), "environment paths differ from manifest")
    actual = packages(c)
    workflow_common.update_record(job / "result.json", installed={
        "packages": {k: actual.get(k) for k in ("torch", "torch-npu", "autofusex", "triton-ascend")}, "cann": before["cann"]})
    tf_update = bool(selection.get("tf"))
    if tf_update:
        tf_settings = c.get("tf_env")
        if not (tf_settings and tf_settings.get("enabled")):
            raise workflow_common.WorkflowError(
                "TF_ENV_DISABLED",
                "tf_env 未启用：请在配置中添加 tf_env（enabled: true；plugin_whl 指向匹配 CANN 的 npu_bridge wheel，"
                "aarch64 还需 tensorflow_whl）后重试 afxx env update --tf。",
            )
    python_update = bool(set(selection) & {"torch", "torch_npu", "afx", "triton_ascend"})
    if python_update:
        require(all(name in actual for name in ("torch", "torch-npu", "autofusex")),
                "managed Python environment is missing a key component")
        try:
            before = update_baseline(c, before, actual, job)
        except workflow_common.WorkflowError:
            raise
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            raise workflow_common.WorkflowError("UPDATE_BASELINE_UNAVAILABLE",
                                                "cannot prepare current environment for rollback: " + str(error)) from error
        c.update(update_config(c, before, selection))
        validate(c, "update", None)
    previous_lock = Path(before["lock"]["path"])
    plan = planned_components(c, before, job, selection)
    changed = [DISTRIBUTIONS[name] for name, _ in plan]
    torch_changed = selection.get("torch", actual["torch"]) != actual["torch"]
    if torch_changed:
        changed.append("torch")
    if "triton" in selection and selection["triton"] != actual.get("triton"):
        changed.append("triton")
    artifacts = dict(before["artifacts"])
    artifacts.update(plan)
    allowed = dependency_changes(c, changed, artifacts) if changed else []
    pins = {"triton_version": selection["triton"]} if "triton" in selection else {}
    locked = (resolve(c, artifacts, job, previous=previous_lock, changed=allowed, **pins)
              if changed else previous_lock)
    if changed:
        workflow_common.update_record(job / "result.json", package_plan={
            name: {"before": actual.get(name), "after": row.get("version")}
            for name, row in read_lock(locked).items() if row.get("version") != actual.get(name)})
    # Download/check every CANN component before changing Python or CANN.
    cann_plan = af_cann_env.prepare_update(c, job, selection["cann"], bool(selection.get("ops")), before["cann"]) if "cann" in selection else None
    save_requested = (job / "request.json").is_file() and bool(workflow_common.read(job / "request.json").get("save_config"))
    if save_requested and "cann" in selection:
        components = cann_plan.get("retained_components", []) if cann_plan else before["cann"].get("components", [])
        release = cann_plan["release"] if cann_plan else before["cann"]["release"]
        require(all(item["release"] == release for item in components),
                "--save-config cannot represent mixed CANN component releases; include --ops or omit --save-config")
    workflow_common.update_record(job / "result.json", components=[*changed, *(["cann", "ops"] if selection.get("ops") else ["cann"] if cann_plan else []), *(["tf"] if tf_update else [])])
    if not changed and not cann_plan and not tf_update:
        if python_update:
            workflow_common.write(marker, before)
        if save_requested:
            workflow_common.update_record(job / "result.json", config_updates=config_updates(selection, actual, artifacts, before["cann"]))
        print("Selected components already match the installed environment", flush=True)
        return
    workflow_common.write(marker, dict(before, state="updating"))
    cann_started = False
    try:
        if changed:
            sync(c, locked, job, changed)
        if cann_plan:
            cann_started = True
            af_cann_env.install_release(c, job, cann_plan, upgrade=True)
        if python_update:
            verify(c, job)
        after = packages(c)
        if changed:
            require(after == {name: row["version"] for name, row in read_lock(locked).items()},
                    "installed packages differ from resolved update plan")
        workflow_common.update_record(job / "result.json", installed={
            "packages": {k: after.get(k) for k in ("torch", "torch-npu", "autofusex", "triton-ascend")},
            "cann": installed_cann(c, job) if cann_plan else before["cann"]})
        cann = installed_cann(c, job) if cann_plan else before["cann"]
        if save_requested:
            workflow_common.update_record(job / "result.json", config_updates=config_updates(selection, after, artifacts, cann))
        if python_update:
            c["python_env"]["stable_requirements"] = [name + "==" + version for name, version in after.items()
                                                    if name not in ("autofusex", "torch-npu", "triton-ascend")]
            manifest = ready(c, artifacts, locked, cann,
                             dict(c["cann"], date=cann["date"]) if cann_plan else before["cann_config"])
        else:
            manifest = dict(before, state="ready", cann=cann,
                            cann_config=dict(c["cann"], date=cann["date"]) if cann_plan else before["cann_config"])
        workflow_common.write(marker, manifest)
        if tf_update:
            from afxx.environment import tf_env
            tf_env.install(c, job, upgrade=True)
    except BaseException as failure:
        workflow_common.write(marker, dict(before, state="invalid"))
        workflow_common.update_record(job / "result.json", state="failed", error=str(failure), rollback={"state": "running"})
        if cann_started:
            workflow_common.update_record(job / "result.json", rollback={"state": "unavailable", "reason": "CANN upgrade started; inspect installation before recovery"})
        else:
            try:
                sync(c, previous_lock, job, changed)
                verify(c, job, True)
                require(packages(c) == before["packages"], "rollback package inventory differs")
                workflow_common.write(marker, before)
                workflow_common.update_record(job / "result.json", rollback=dict(workflow_common.read(job / "result.json").get("rollback", {}), state="restored"))
            except BaseException as error:
                workflow_common.update_record(job / "result.json", rollback={"state": "failed", "error": str(error)})
        raise


def main():
    if len(sys.argv) == 3 and sys.argv[1] in ("_init_job", "_update_job"):
        job = Path(sys.argv[2]).resolve()
        c = workflow_config.validate_config(workflow_common.read(job / "config.yaml"))
        mode = {"_init_job": "init", "_update_job": "update"}[sys.argv[1]]
        if mode == "init":
            validate(c, mode, None)
        return execute(c, job, mode, workflow_common.read(job / "request.json").get("updates", {}) if mode == "update" else None)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["init", "update"])
    parser.add_argument("--config", required=True)
    for name in ("torch", "torch-npu", "afx", "triton-ascend", "cann"):
        parser.add_argument("--" + name)
    parser.add_argument("--tf", action="store_true")
    parser.add_argument("--agent-cli", action="store_true")
    parser.add_argument("--ops", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    require(
        args.mode == "update" or not any(getattr(args, k) for k in ("torch", "torch_npu", "afx", "triton_ascend", "cann", "ops", "tf", "agent_cli")), "init does not accept update options"
    )
    c = workflow_config.config(args.config)
    selection = (validate_selection({k: getattr(args, k) for k in ("torch", "torch_npu", "afx", "triton_ascend", "cann", "ops", "tf", "agent_cli")})
                 if args.mode == "update" else {})
    if args.mode == "init":
        validate(c, args.mode, None)
    if args.dry_run:
        print(
            json.dumps(
                {
                    "mode": args.mode,
                    "updates": selection,
                    "venv": c["runtime"]["venv_dir"],
                    "dry_run": True,
                }
            )
        )
        return 0
    require(sys.platform == "linux", "run this installer on the Linux NPU host")
    os.umask(0o077)

    def interrupted(signum, frame):
        raise RuntimeError("interrupted by signal " + str(signum))

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    job = Path(c["remote"]["state_dir"]) / uuid.uuid4().hex
    job.mkdir(parents=True, mode=0o700)
    workflow_common.write(job / "config.yaml", c)
    return execute(c, job, args.mode, selection)


def execute(c, job, mode, component):
    try:
        if mode == "update":
            component = validate_selection(component or {})
            from afxx.environment.update_client import coordinate
            # Stop before waiting for locks held by execution workers; restore after release.
            with coordinate(c, job, component):
                p = c["python_env"]
                if p.get("uv_bin") is None:
                    managed = Path(c["runtime"]["venv_dir"]) / "bin/uv"
                    p["uv_bin"] = str(managed) if managed.is_file() else shutil.which("uv")
                workflow_common.require_code(bool(p["uv_bin"]), "DEPENDENCY_MISSING", "uv not found; set python_env.uv_bin")
                return execute_environment(c, job, mode, component)
        return execute_environment(c, job, mode, component)
    except workflow_common.WorkflowError as error:
        workflow_common.update_record(job / "result.json", state="failed", error=str(error),
                                      error_code=error.code, error_details=error.data)
        raise


def execute_environment(c, job, mode, component):
    workflow_common.update_record(
        job / "result.json", state="running", mode=mode, component=component
    )
    print("Environment task: " + str(job), flush=True)
    # Same CANN lock as deployment/replay, plus a canonical venv lock independent of config.
    env_lock = workflow_runtime.venv_lock(c)
    if mode == "init":
        workflow_common.phase(job, "environment_lock_wait")
    with (
        workflow_common.lock(state_path(c).with_suffix(".lock")),
        workflow_common.lock(env_lock),
        workflow_common.lock(workflow_runtime.registry(c).with_suffix(".lock")),
    ):
        try:
            if (mode != "update" or component) and Path(c["runtime"]["venv_dir"]).exists():
                workflow_runtime.check_idle(c["runtime"]["venv_dir"])
            if mode == "init":
                install(c, job)
            else:
                if component and component.get("cann"):
                    workflow_runtime.check_idle(c["runtime"]["install_root"])
                update(c, job, component or {})
            # Agent CLIs are independent of the selected framework/component.
            # Existing configs without agent_cli deliberately remain unchanged.
            from afxx.environment import agent_cli
            agent_cli.install(c, job)
            if mode == "update" and set(component or {}) == {"agent_cli"}:
                pass  # CLI-only installation does not read or freeze framework manifests.
            elif mode == "update" and not (set(component or {}) & {"torch", "torch_npu", "afx", "triton_ascend"}):
                # A CANN-only update must not require or claim a refreshed Python lock.
                frozen = copy.deepcopy(c)
                frozen.pop("environment_lock", None)
                frozen["cann"] = workflow_common.read(state_path(c))["cann_config"]
                workflow_common.write(job / "config.yaml", frozen)
            else:
                workflow_execution.save_frozen_config(
                    c, job, workflow_common.read(state_path(c))
                )
            workflow_common.update_record(job / "result.json", state="success")
        except BaseException as error:
            failure = {"state": "failed", "error": str(error)}
            if isinstance(error, workflow_common.WorkflowError):
                failure.update(error_code=error.code, error_details=error.data)
            workflow_common.update_record(job / "result.json", **failure)
            raise
    print("Environment ready: " + c["runtime"]["venv_dir"])
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError, RuntimeError) as error:
        print("ERROR: " + str(error), file=sys.stderr)
        sys.exit(2)
