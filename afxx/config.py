#!/usr/bin/env python3
"""Workflow configuration loading, defaults and validation."""

import datetime
import json
import math
from pathlib import Path
import re
import shlex
import sys
import urllib.parse
from afxx import common as workflow_common


def package_source(name):
    """Shared package sources for configuration and environment updates."""
    return workflow_common.read(
        Path(__file__).with_name("environment") / "package_sources.json"
    )[name]


FIELDS = {
    "connection": {"environment"},
    "local": {"source_dir", "state_dir"},
    "remote": {"source_dir", "state_dir"},
    "runtime": {"install_root", "venv_dir"},
    "build": {"enable_mlir", "llvm_build_dir", "lld_bin", "jobs", "gcc_bin_dir"},
    "sync": {"include_ignored_paths", "exclude_paths"},
    "replay": {
        "results_dir",
        "batch_timeout_seconds",
    },
}


def read_config(path):
    path = Path(path)
    workflow_common.require(
        path.suffix.lower() in {".yaml", ".yml"},
        "用户配置仅支持 .yaml / .yml；请将配置转换为 YAML。",
    )
    try:
        import yaml
    except ImportError as error:
        raise workflow_common.WorkflowError(
            "DEPENDENCY_MISSING",
            "读取 YAML 配置需要 PyYAML；请为当前解释器安装依赖："
            + shlex.quote(sys.executable)
            + ' -m pip install "PyYAML>=6.0,<7"',
        ) from error

    class ConfigLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            result = {}
            for key_node, value_node in node.value:
                key = self.construct_object(key_node, deep=deep)
                workflow_common.require(
                    isinstance(key, str), "YAML configuration keys must be strings"
                )
                workflow_common.require(key not in result, "duplicate YAML key: " + key)
                result[key] = self.construct_object(value_node, deep=deep)
            return result

    try:
        value = yaml.load(path.read_text(), Loader=ConfigLoader)
        # Reject timestamps, sets, binary values, recursive aliases and non-finite numbers:
        # user configs must freeze losslessly into JSON tasks.
        json.dumps(value, allow_nan=False)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        location = " at line " + str(mark.line + 1) if mark else ""
        raise ValueError(
            "invalid YAML configuration"
            + location
            + "; use plain mappings/lists/scalars, without custom tags or merge keys"
        ) from error
    except (TypeError, ValueError, RecursionError) as error:
        if isinstance(error, ValueError) and str(error).startswith(
            ("duplicate YAML key:", "YAML configuration keys")
        ):
            raise
        raise ValueError(
            "YAML configuration must contain JSON-compatible values; quote dates and versions"
        ) from error
    return value


STABLE_REQUIREMENTS = [
    "setuptools>=68,<81",
    "build>=1",
    "wheel",
    "packaging",
    "numpy",
    "openpyxl",
    "pandas",
    "sympy",
    "attrs>=23",
    "decorator>=5.1",
    "psutil>=5.9",
    "scipy>=1.7.3",
    "PyYAML",
    "jinja2",
    "ninja",
    "protobuf",
    "absl-py",
    "cloudpickle",
    "six",
    "ml-dtypes",
    "z3-solver==4.12.2",
]


def merge_config(defaults, supplied, path=""):
    workflow_common.require(
        isinstance(supplied, dict), "configuration section must be a mapping: " + path
    )
    workflow_common.require(
        not set(supplied) - set(defaults),
        "unknown configuration fields: "
        + path
        + str(sorted(set(supplied) - set(defaults))),
    )
    result = dict(defaults)
    for key, value in supplied.items():
        result[key] = (
            merge_config(defaults[key], value, path + key + ".")
            if isinstance(defaults[key], dict) and defaults[key]
            else value
        )
    return result


def normalize_config(raw):
    workflow_common.require(isinstance(raw, dict), "configuration must be a mapping")
    if "default_environment" in raw or "environments" in raw:
        raw = select_environment(raw)
    if "workflow_root" in raw:
        workflow_common.require("afxx_root" not in raw, "use afxx_root or legacy workflow_root, not both")
        raw = dict(raw)
        raw["afxx_root"] = raw.pop("workflow_root")
    remote = raw.get("remote", {})
    local = raw.get("local", {})
    workflow_common.require(
        isinstance(remote, dict) and isinstance(local, dict),
        "local/remote must be mappings",
    )
    root = raw.get("afxx_root")
    workflow_common.require(
        "afxx_root" not in raw or "workspace" not in remote,
        "use afxx_root or remote.workspace, not both",
    )
    if "afxx_root" in raw:
        workflow_common.require(
            isinstance(root, str)
            and re.fullmatch(r"/[A-Za-z0-9_./+\-]+", root)
            and ".." not in Path(root).parts
            and len(Path(root).parts) > 2,
            "invalid afxx_root",
        )
    workspace = root if root is not None else remote.get("workspace")
    if workspace is not None:
        workflow_common.require(
            isinstance(workspace, str)
            and re.fullmatch(r"/[A-Za-z0-9_./+\-]+", workspace)
            and ".." not in Path(workspace).parts
            and len(Path(workspace).parts) > 2,
            "invalid remote.workspace",
        )

    def under(name):
        return str(Path(workspace) / name) if workspace else None

    defaults = {
        "afxx_root": root,
        "schema_version": 1,
        "connection": {"environment": None, "account": None},
        "local": {
            "source_dir": None,
            "state_dir": str(
                Path.home() / ".local/state/afxx"
            ),
        },
        "remote": {
            "workspace": workspace,
            "source_dir": under(
                "graph-autofusion" if root else "graph-autofusion-workflow"
            ),
            "state_dir": under("workflow-state"),
        },
        "runtime": {
            "install_root": under("Ascend") if root else None,
            "venv_dir": under("venv") if root else None,
        },
        "build": {"enable_mlir": True, "llvm_build_dir": None, "lld_bin": None, "jobs": None, "gcc_bin_dir": None},
        "sync": {"include_ignored_paths": [], "exclude_paths": []},
        "replay": {
            "results_dir": under("workflow-results"),
            "batch_timeout_seconds": 300,
        },
    }
    if "platform" in raw:
        defaults["platform"] = {
            "url": None,
            "agent_id": None,
            "token_file": None,
            "remote_token_file": None,
            "client_token_file": None,
        }
    if "python_env" in raw:
        workflow_common.require(
            isinstance(raw["python_env"], dict), "python_env must be a mapping"
        )
        workflow_common.require(
            not {"torch_version", "stable_requirements"} <= set(raw["python_env"]),
            "use torch_version or explicit stable_requirements, not both",
        )
        defaults["python_env"] = {
            "base_python": None,
            "python_dir": under("python"),
            "uv_bin": None,
            "uv_download_mirror": package_source("uv_download_mirror"),
            "python_install_mirror": None,
            "state_dir": under("workflow-env-state"),
            "index_url": package_source("python_index"),
            "torch_index_url": None,
            "torch_version": "2.10.0+cpu",
            "stable_requirements": None,
            "torch_npu": {
                "version": None,
                "date": "latest",
                "url_template": None,
                "sha256": None,
            },
            "afx": {"version": "latest"},
            "triton_ascend": None if raw["python_env"].get("triton_ascend", {}) is None else {"version": "latest"},
        }
    if "cann" in raw:
        defaults["cann"] = {
            "install_root": None,
            "date": "latest",
            "auto_install": True,
            "repository_url": None,
            "ops": "auto",
            "nnal": False,
            "ops_compatibility": {},
            "driver_library_dirs": [],
        }
    if "environment_lock" in raw:
        defaults["environment_lock"] = {}
    if "tf_env" in raw:
        defaults["tf_env"] = {
            "enabled": True,
            "root": under("envs/tf"),
            "python": None,
            "tensorflow_whl": None,
            "plugin_whl": None,
            "plugin_dir": None,
            "index_url": package_source("python_index"),
        }
    if "agent_cli" in raw:
        defaults["agent_cli"] = {
            "enabled": True,
            "root": under("agent-cli"),
            "provider": "cannbot",
            "model": None,
            "timeout_seconds": 300,
            "cannbot_version": "1.2.3",
            "codex_version": "0.167.2",
            "npm_registry": None,
        }
    c = merge_config(defaults, raw)
    if "tf_env" in c:
        if c["tf_env"]["root"] is None:
            c["tf_env"]["root"] = under("envs/tf")
        if c["tf_env"]["plugin_dir"] is None and c["tf_env"]["root"]:
            c["tf_env"]["plugin_dir"] = str(Path(c["tf_env"]["root"]) / "tfplugin")
        if c["tf_env"]["index_url"] is None:
            c["tf_env"]["index_url"] = package_source("python_index")
    if "agent_cli" in c and c["agent_cli"]["root"] is None:
        c["agent_cli"]["root"] = under("agent-cli")
    if c["connection"]["account"] is None:
        c["connection"].pop("account")
    if "python_env" in c:
        if c["python_env"]["python_dir"] is None:
            c["python_env"]["python_dir"] = str(Path(c["runtime"]["venv_dir"]).parent / "python")
    c.pop("afxx_root")
    if c["remote"]["workspace"] is None:
        c["remote"].pop("workspace")

    if "platform" in c:
        p = c["platform"]
        if p["token_file"] in (None, ""):
            p["token_file"] = str(Path.home() / ".config/afxx/auth/afx.token")
        if p["remote_token_file"] in (None, ""):
            p["remote_token_file"] = under("auth/afx.token")
        if p["client_token_file"] in (None, ""):
            p["client_token_file"] = p["remote_token_file"]

    if "cann" in c:
        cann = c["cann"]
        install_root = cann.pop("install_root")
        if install_root is not None:
            legacy_root = raw.get("runtime", {}).get("install_root")
            workflow_common.require(
                legacy_root is None or legacy_root == install_root,
                "cann.install_root conflicts with runtime.install_root",
            )
            c["runtime"]["install_root"] = install_root
        date = cann["date"]
        if date != "latest":
            workflow_common.require(
                isinstance(date, str) and re.fullmatch(r"[0-9]{8}", date),
                "cann.date must be latest or YYYYMMDD",
            )
            try:
                datetime.datetime.strptime(date, "%Y%m%d")
            except ValueError as error:
                raise ValueError(
                    "invalid calendar date for cann.date: " + date
                ) from error
        mappings = cann["ops_compatibility"]
        workflow_common.require(
            isinstance(mappings, dict), "cann.ops_compatibility must be a mapping"
        )
        cann["ops_compatibility"] = {**package_source("ops_compatibility"), **mappings}
        if cann["repository_url"] is None:
            cann["repository_url"] = package_source("cann_repository")
    if "python_env" in c:
        from afxx.environment.bootstrap import validate_mirrors
        for key, source in (("index_url", "python_index"), ("uv_download_mirror", "uv_download_mirror")):
            if c["python_env"].get(key) is None:
                c["python_env"][key] = package_source(source)
        validate_mirrors(c["python_env"])
        version = c["python_env"].pop("torch_version")
        workflow_common.require(
            isinstance(version, str)
            and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:\+[A-Za-z0-9.]+)?", version),
            "invalid python_env.torch_version",
        )
        if c["python_env"]["stable_requirements"] is None:
            c["python_env"]["stable_requirements"] = [
                "torch==" + version,
                *STABLE_REQUIREMENTS,
            ]
        requirements = c["python_env"]["stable_requirements"]
        workflow_common.require(
            isinstance(requirements, list), "stable_requirements must be a list"
        )
        pins = [
            re.fullmatch(r"torch==([0-9]+\.[0-9]+\.[0-9]+)(?:\+[A-Za-z0-9.]+)?", item)
            for item in requirements
            if isinstance(item, str) and item.startswith("torch==")
        ]
        workflow_common.require(
            len(pins) == 1 and pins[0], "pin exactly one torch==VERSION"
        )
        series = pins[0].group(1)
        daily = c["python_env"]["torch_npu"]
        workflow_common.require(
            isinstance(daily, dict) and daily.get("version") in (None, series),
            "torch_npu.version must match the pinned torch version " + series,
        )
        daily["version"] = series
        if daily["url_template"] is None:
            daily["url_template"] = package_source("torch_npu_daily")
        if c["python_env"]["torch_index_url"] is None and pins[0].string.endswith(
            "+cpu"
        ):
            c["python_env"]["torch_index_url"] = package_source("torch_cpu_index")
    return c


def valid_env_name(name):
    from afxx.business_status import RESERVED_NAMES
    return (isinstance(name, str) and name not in RESERVED_NAMES
            and bool(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", name)))


def select_environment(raw, env_name=None, *, history=False):
    workflow_common.require(isinstance(raw, dict), "configuration must be a mapping")
    raw = dict(raw)
    if "default_environment" in raw:
        default = raw.pop("default_environment")
        if env_name is None:
            workflow_common.require(valid_env_name(default), "invalid default_environment")
            env_name = default
    targets = raw.pop("environments", {})
    if env_name is None:
        return raw
    workflow_common.require(valid_env_name(env_name), "invalid environment alias")
    if not history:
        workflow_common.require(isinstance(targets, dict) and env_name in targets,
                                f"未配置环境 environments.{env_name}")
        target = targets[env_name]
        workflow_common.require(isinstance(target, dict) and "environment" in target
                                and not set(target) - {"account", "environment", "afxx_root"},
                                f"invalid environments.{env_name}")
        raw["connection"] = {k: v for k, v in target.items() if k != "afxx_root"}
        if "afxx_root" in target:
            raw["afxx_root"] = target["afxx_root"]
    local = raw.get("local", {})
    workflow_common.require(isinstance(local, dict), "local must be a mapping")
    state = local.get("state_dir", str(Path.home() / ".local/state/afxx"))
    workflow_common.require(isinstance(state, str) and Path(state).is_absolute(), "invalid local.state_dir")
    raw["local"] = dict(local, state_dir=str(Path(state) / "environments" / env_name))
    return raw


def config(path, scope="full", source=None, *, env_name=None):
    # History resolves the frozen target even if the alias has since been removed.
    raw = read_config(path) if Path(path).exists() or scope != "history" else {}
    raw = select_environment(raw, env_name, history=scope == "history")
    if scope == "full":
        if source is not None:
            raw.setdefault("local", {})["source_dir"] = _source(source)
        return validate_config(normalize_config(raw))
    local = raw.get("local", {})
    workflow_common.require(isinstance(local, dict), "local must be a mapping")
    state = local.get("state_dir") or str(Path.home() / ".local/state/afxx")
    workflow_common.require(isinstance(state, str) and Path(state).is_absolute()
                            and ".." not in Path(state).parts, "invalid local.state_dir")
    c = {"local": {"state_dir": state}}
    if scope == "history":
        return c
    workflow_common.require(scope == "platform", "invalid configuration scope")
    p = raw.get("platform", {})
    workflow_common.require(isinstance(p, dict), "platform must be a mapping")
    c["platform"] = dict(p)
    c["platform"]["token_file"] = p.get("token_file") or str(Path.home() / ".config/afxx/auth/afx.token")
    platform_settings(c, remote=False)
    return c


def frozen_config(c, execution):
    """Read submitted values without applying today's full configuration schema."""
    path = workflow_common.local_job(c, execution) / "config.yaml"
    workflow_common.require_code(path.exists(), "JOB_NOT_FOUND", "未找到任务配置：" + str(path))
    saved = workflow_common.read(path)
    validate_history_destination(saved)
    # Keep the index location used to find this record, not an obsolete local path.
    saved["local"]["state_dir"] = c["local"]["state_dir"]
    return saved


def validate_history_destination(c):
    environment = c.get("connection", {}).get("environment")
    directory = c.get("remote", {}).get("state_dir")
    workflow_common.require(isinstance(environment, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", environment),
                            "invalid recorded environment")
    workflow_common.require(isinstance(directory, str) and re.fullmatch(r"/[A-Za-z0-9_./+\-]+", directory)
                            and ".." not in Path(directory).parts, "invalid recorded remote state_dir")


def validate_config(c):
    workflow_common.require(isinstance(c, dict), "configuration must be a mapping")
    workflow_common.require(
        set(FIELDS) | {"schema_version"} <= set(c)
        and set(c)
        <= set(FIELDS)
        | {"schema_version", "python_env", "cann", "environment_lock", "platform", "tf_env", "agent_cli"}
        and type(c["schema_version"]) is int
        and c["schema_version"] == 1,
        "invalid configuration schema",
    )
    if "platform" in c:
        platform_settings(c)
    optional = {"remote": {"workspace"}, "connection": {"account"}}
    for section, keys in FIELDS.items():
        workflow_common.require(
            isinstance(c[section], dict)
            and set(c[section]) - optional.get(section, set()) == keys,
            "invalid fields: " + section,
        )
    workflow_common.remote_workspace(c)
    workflow_common.require(type(c["build"]["enable_mlir"]) is bool, "build.enable_mlir must be boolean")
    jobs = c["build"]["jobs"]
    workflow_common.require(jobs is None or (type(jobs) is int and jobs > 0),
                            "build.jobs must be a positive integer or null")
    for section, keys in FIELDS.items():
        for key in keys:
            if key.endswith(("_dir", "_root", "_bin", "_path")):
                value = c[section][key]
                if section == "build" and value is None:
                    continue
                workflow_common.require(
                    isinstance(value, str)
                    and value.startswith("/")
                    and "\x00" not in value
                    and ".." not in Path(value).parts
                    and len(Path(value).parts) > 2,
                    "fill an absolute path: " + section + "." + key,
                )
                if section != "local":
                    workflow_common.require(
                        re.fullmatch(r"/[A-Za-z0-9_./+\-]+", value),
                        "remote paths must use portable characters without spaces: "
                        + section
                        + "."
                        + key,
                    )
    workflow_common.require(
        isinstance(c["connection"]["environment"], str)
        and re.fullmatch(r"[A-Za-z0-9_.-]+", c["connection"]["environment"]),
        "invalid environment",
    )
    if "account" in c["connection"]:
        account = c["connection"]["account"]
        workflow_common.require(isinstance(account, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", account)
                                and account != "-", "invalid connection.account")
    t = c["replay"]["batch_timeout_seconds"]
    workflow_common.require(
        type(t) in (int, float) and math.isfinite(t) and t > 0, "invalid timeout"
    )
    for key in FIELDS["sync"]:
        workflow_common.require(isinstance(c["sync"][key], list), "invalid sync paths")
        for value in c["sync"][key]:
            workflow_common.relative(value)
            workflow_common.require(
                not workflow_common.protected(value), "protected sync path: " + value
            )
    if "tf_env" in c:
        tf = c["tf_env"]
        workflow_common.require(
            isinstance(tf, dict)
            and set(tf) == {"enabled", "root", "python", "tensorflow_whl", "plugin_whl", "plugin_dir", "index_url"},
            "invalid tf_env configuration",
        )
        workflow_common.require(type(tf["enabled"]) is bool, "tf_env.enabled must be boolean")
        workflow_common.require(
            isinstance(tf["root"], str)
            and re.fullmatch(r"/[A-Za-z0-9_./+\-]+", tf["root"])
            and ".." not in Path(tf["root"]).parts
            and len(Path(tf["root"]).parts) > 2,
            "invalid tf_env.root",
        )
        for key in ("python", "tensorflow_whl", "plugin_whl", "plugin_dir"):
            value = tf[key]
            if value is None:
                continue
            workflow_common.require(
                isinstance(value, str)
                and re.fullmatch(r"/[A-Za-z0-9_./+\-]+", value)
                and ".." not in Path(value).parts
                and len(Path(value).parts) > 2,
                "invalid tf_env." + key,
            )
        if tf["index_url"] is not None:
            parsed = urllib.parse.urlsplit(tf["index_url"])
            workflow_common.require(
                parsed.scheme == "https"
                and parsed.hostname
                and not parsed.username
                and not parsed.password
                and not parsed.query
                and not parsed.fragment,
                "tf_env.index_url must be HTTPS without credentials/query/fragment",
            )
    if "agent_cli" in c:
        agent = c["agent_cli"]
        workflow_common.require(
            isinstance(agent, dict)
            and set(agent) == {"enabled", "root", "provider", "model", "timeout_seconds",
                               "cannbot_version", "codex_version", "npm_registry"},
            "invalid agent_cli configuration",
        )
        workflow_common.require(type(agent["enabled"]) is bool, "agent_cli.enabled must be boolean")
        workflow_common.require(
            isinstance(agent["root"], str)
            and re.fullmatch(r"/[A-Za-z0-9_./+\-]+", agent["root"])
            and ".." not in Path(agent["root"]).parts
            and len(Path(agent["root"]).parts) > 2,
            "invalid agent_cli.root",
        )
        workflow_common.require(agent["provider"] in {"cannbot", "codex"},
                                "agent_cli.provider must be cannbot or codex")
        workflow_common.require(
            agent["model"] is None
            or isinstance(agent["model"], str) and 1 <= len(agent["model"].strip()) <= 256,
            "agent_cli.model must be null or a nonempty model name",
        )
        workflow_common.require(
            type(agent["timeout_seconds"]) in (int, float)
            and math.isfinite(agent["timeout_seconds"])
            and 1 <= agent["timeout_seconds"] <= 3600,
            "agent_cli.timeout_seconds must be in 1..3600",
        )
        for key in ("cannbot_version", "codex_version"):
            workflow_common.require(
                isinstance(agent[key], str) and re.fullmatch(r"[0-9A-Za-z_.+\-]+", agent[key]),
                "invalid " + key,
            )
        if agent["npm_registry"] is not None:
            parsed = urllib.parse.urlsplit(agent["npm_registry"])
            workflow_common.require(
                parsed.scheme == "https" and parsed.hostname
                and not parsed.username and not parsed.password
                and not parsed.query and not parsed.fragment,
                "agent_cli.npm_registry must be HTTPS without credentials/query/fragment",
            )
    local = Path(c["local"]["source_dir"]).resolve()
    workflow_common.require(
        not workflow_common.inside(Path(c["local"]["state_dir"]).resolve(), local),
        "local state overlaps source",
    )
    source = Path(c["remote"]["source_dir"])
    for value in [
        str(workflow_common.remote_workspace(c) / "runtimes"),
        c["remote"]["state_dir"],
        *[c["runtime"][k] for k in ("install_root", "venv_dir")],
        c["replay"]["results_dir"],
    ]:
        p = Path(value)
        workflow_common.require(
            not workflow_common.inside(p, source)
            and not workflow_common.inside(source, p),
            "remote paths overlap source: " + value,
        )
    if c["build"]["gcc_bin_dir"] is not None:
        workflow_common.require(
            not workflow_common.inside(Path(c["build"]["gcc_bin_dir"]), source),
            "toolchain lies within synchronized source",
        )
    return c


def require_mlir_toolchain(c):
    paths = [c["build"][key] for key in ("llvm_build_dir", "lld_bin")]
    workflow_common.require_code(all(paths), "INVALID_ARGUMENT",
                                 "MLIR requires build.llvm_build_dir and build.lld_bin")
    source = Path(c["remote"]["source_dir"])
    workflow_common.require_code(not any(workflow_common.inside(Path(path), source) for path in paths),
                                 "INVALID_ARGUMENT", "toolchain lies within synchronized source")


def platform_settings(c, *, remote=True):
    p = c.get("platform", {})
    workflow_common.require(
        ({"url", "agent_id", "token_file", "remote_token_file"} if remote else {"url", "agent_id", "token_file"}) <= set(p)
        and not set(p) - {"url", "agent_id", "token_file", "remote_token_file", "client_token_file"},
        "fill platform configuration",
    )
    workflow_common.require(isinstance(p["url"], str), "fill platform.url")
    url = urllib.parse.urlsplit(p["url"])
    workflow_common.require(
        url.scheme == "https"
        and url.netloc
        and not url.username
        and not url.password
        and not url.query
        and not url.fragment,
        "platform.url must be an HTTPS URL without credentials",
    )
    workflow_common.require(
        isinstance(p["agent_id"], str)
        and re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", p["agent_id"]),
        "invalid platform.agent_id",
    )
    for key in (("token_file", "remote_token_file") if remote else ("token_file",)):
        workflow_common.require(
            isinstance(p[key], str) and Path(p[key]).is_absolute(),
            "fill platform." + key,
        )
    if remote and p.get("client_token_file") is not None:
        workflow_common.require(isinstance(p["client_token_file"], str) and Path(p["client_token_file"]).is_absolute(),
                                "platform.client_token_file must be an absolute remote path")
    return p


def default_config_path():
    """Return the fixed per-user configuration path."""
    return Path.home() / ".config" / "afxx" / "config.yaml"



def _prompt(label, default=None, validate=None):
    while True:
        suffix = f" [{default}]" if default is not None else ""
        print(label + suffix + ": ", end="", file=sys.stderr, flush=True)
        line = sys.stdin.readline()
        if not line:
            raise ValueError("配置输入已结束，未写入文件")
        value = line.strip() or default
        try:
            if value is None:
                raise ValueError("此项必填")
            return validate(value) if validate else value
        except ValueError as error:
            print(str(error), file=sys.stderr)


def _source(value):
    source = Path(value).expanduser().resolve()
    if not source.is_dir():
        raise ValueError(f"source directory does not exist: {source}")
    return str(source)


def _remote_path(value):
    if not re.fullmatch(r"/[A-Za-z0-9_./+\-]+", value) or ".." in Path(value).parts or len(Path(value).parts) <= 2:
        raise ValueError("请填写远端绝对路径，不含空格或 ..")
    return value


def _environment(value):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", value):
        raise ValueError("环境名仅支持字母、数字、下划线、点和连字符")
    return value


def _yes_no(value):
    if value.lower() in ("y", "yes"):
        return True
    if value.lower() in ("n", "no"):
        return False
    raise ValueError("请输入 y 或 n")


def _choose_environments(account):
    from afxx.jobs import list_environments

    rows = list_environments()
    choices = [row for row in rows if account is None or row[0] == account]
    workflow_common.require(choices, "没有可选的 NPU 环境，请检查 npussh list 和 --account")
    print("可选 NPU 环境（账号 / 环境名称 / 状态 / 环境 ID）：", file=sys.stderr)
    for i, (owner, name, status, identity, _) in enumerate(choices, 1):
        print(f"  [{i}] {owner} / {name} / {status} / {identity}", file=sys.stderr)

    def selection(value):
        if value == "全部":
            return choices
        parts = [item.strip() for item in value.split(",")]
        if not all(item.isdecimal() and 1 <= int(item) <= len(choices) for item in parts):
            raise ValueError("请填写列表中的序号，用逗号分隔")
        indices = list(map(int, parts))
        if len(set(indices)) != len(indices):
            raise ValueError("环境序号不能重复")
        return [choices[i - 1] for i in indices]

    targets = {}
    def alias(value):
        if not valid_env_name(value) or value.lower() in {key.lower() for key in targets}:
            raise ValueError("别名无效、与命令同名或已使用，请重新填写")
        return value

    for owner, name, _, identity, _ in _prompt("请选择环境序号（逗号分隔）", "全部", selection):
        workflow_common.require(identity != "-" and sum(identity in (r[1], r[3], r[4]) for r in rows) == 1,
                                "环境 ID 缺失或不唯一，请检查 npussh list")
        unique = sum(owner == r[0] and name in (r[1], r[3], r[4]) for r in rows) == 1
        selector = name if unique and re.fullmatch(r"[A-Za-z0-9_.-]+", name) else identity
        suggested = name if valid_env_name(name) and name not in targets else None
        key = _prompt(f"{owner} / {name} 的环境别名", suggested, alias)
        targets[key] = {"account": owner, "environment": selector}

    def choose_default(value):
        workflow_common.require(value in targets, "请选择已配置的别名：" + ", ".join(targets))
        return value

    default = next(iter(targets))
    if len(targets) > 1:
        default = _prompt("默认环境（" + ", ".join(targets) + "）", default, choose_default)
    return default, targets


def write_template(source, output, *, environment=None, account=None, afxx_root=None,
                   mlir=None, llvm_build_dir=None, lld_bin=None, interactive=False):
    """Create an annotated configuration; terminal callers may fill required fields."""
    from importlib.resources import files

    output = Path(output).expanduser().resolve()
    if output.exists():
        raise FileExistsError(f"配置已存在，不覆盖：{output}")
    if source is None:
        if not interactive:
            raise ValueError("非交互模式需要 --source；在终端运行 afxx config init 可逐项填写")
        source = _prompt("本地 graph-autofusion 源码目录", validate=_source)
    source = _source(source)
    targets = {}
    if interactive:
        if environment is None:
            default, targets = _choose_environments(account)
        if afxx_root is None:
            afxx_root = _prompt("远端 afxx_root", "/mnt/workspace/afxx-workspace", _remote_path)
        if mlir is None:
            mlir = _prompt("是否启用 MLIR 部署构建？(y/n)", "y", _yes_no)
        if mlir:
            if llvm_build_dir is None:
                llvm_build_dir = _prompt("远端 LLVM/MLIR 根目录（可稍后配置）", "",
                                         lambda value: _remote_path(value) if value else None)
            if lld_bin is None:
                lld_bin = _prompt("远端 ld.lld 绝对路径（可稍后配置）", "",
                                  lambda value: _remote_path(value) if value else None)
    mirrors = {}
    if interactive and _prompt("是否配置引导下载镜像？(y/n)", "n", _yes_no):
        from afxx.environment.bootstrap import validate_mirrors
        for key, label in (("uv_download_mirror", "uv wheel 镜像根地址（默认华为云）"),
                           ("python_install_mirror", "CPython 发布镜像根地址（留空使用默认源）")):
            def validate(value, key=key):
                validate_mirrors({key: value or None})
                return value
            mirrors[key] = _prompt(label, package_source("uv_download_mirror") if key == "uv_download_mirror" else "", validate) or None
    overrides = {}
    install_triton = True
    if interactive:
        def matching(pattern, message):
            def validate(value):
                if not re.fullmatch(pattern, value):
                    raise ValueError(message)
                return value
            return validate
        def date(value):
            if value != "latest":
                if not re.fullmatch(r"[0-9]{8}", value):
                    raise ValueError("请输入 latest 或 YYYYMMDD")
                datetime.datetime.strptime(value, "%Y%m%d")
            return value
        overrides["build.gcc_bin_dir"] = _prompt("远端 GCC bin 目录（留空使用系统默认）", "",
            lambda v: _remote_path(v) if v else v) or None
        overrides["python_env.torch_version"] = _prompt("Torch 版本", "2.10.0+cpu",
            matching(r"[0-9]+\.[0-9]+\.[0-9]+(?:\+[A-Za-z0-9.]+)?", "请输入完整 Torch 版本"))
        overrides["python_env.torch_npu.date"] = _prompt("Torch NPU Daily 日期", "latest", date)
        version = matching(r"latest|[0-9][A-Za-z0-9.!+_-]*", "请输入 latest 或具体版本")
        overrides["python_env.afx.version"] = _prompt("AFX 版本", "latest", version)
        install_triton = _prompt("是否安装 Triton Ascend？(y/n)", "y", _yes_no)
        if install_triton:
            overrides["python_env.triton_ascend.version"] = _prompt("Triton Ascend 版本", "latest", version)
        overrides["cann.install_root"] = _prompt("CANN 安装根目录", str(Path(afxx_root) / "Ascend"), _remote_path)
        overrides["cann.date"] = _prompt("CANN 发布日期", "latest", date)
        ops = _prompt("OPS 包系列（auto 自动识别，none 跳过）", "auto",
            matching(r"[A-Za-z0-9_-]+", "请输入包系列、auto 或 none"))
        overrides["cann.ops"] = None if ops == "auto" else ops
        overrides["cann.nnal"] = _prompt("是否安装 NNAL（ATB/SiP）？(y/n)", "n", _yes_no)
        overrides["platform.agent_id"] = _prompt("平台 agent_id", "af-repair-agent",
            matching(r"[A-Za-z0-9_.:-]{1,64}", "agent_id 需为 1–64 位字母、数字或 _ . : -"))
    mlir = True if mlir is None else mlir
    if environment is not None:
        environment = _environment(environment)
    for value in (afxx_root, llvm_build_dir, lld_bin):
        if value is not None:
            _remote_path(value)
    text = files("afxx").joinpath("resources/config.example.yaml").read_text(encoding="utf-8")
    text = text.replace("source_dir: null", "source_dir: " + json.dumps(source, ensure_ascii=False), 1)
    if not targets:
        default = environment if valid_env_name(environment) else "npu1"
        target = {"environment": environment or "DevEnv_**"}
        if account is not None:
            target["account"] = account
        targets[default] = target
    import yaml
    block = yaml.safe_dump({"default_environment": default, "environments": targets},
                           sort_keys=False, allow_unicode=True)
    start = text.index("\ndefault_environment:") + 1
    end = text.index("\nafxx_root:", start) + 1
    text = text[:start] + block + text[end:]
    if afxx_root is not None:
        text = text.replace('afxx_root: "/path/to/afxx"', "afxx_root: " + json.dumps(afxx_root), 1)
    if not mlir:
        text = text.replace("enable_mlir: true", "enable_mlir: false", 1)
    for key, value in (("llvm_build_dir", llvm_build_dir), ("lld_bin", lld_bin)):
        if value is not None:
            text = text.replace(key + ": null", key + ": " + json.dumps(value), 1)
        elif not mlir:
            text = "".join(line for line in text.splitlines(keepends=True)
                           if not line.lstrip().startswith(key + ":"))
    for key, value in mirrors.items():
        if value is not None:
            text = text.replace(key + ": null", key + ": " + json.dumps(value), 1)
    if not install_triton:
        text = text.replace("  triton_ascend:\n    version: latest", "  triton_ascend: null")
    # Replace values by YAML key path, preserving the annotated template.
    parents = []
    lines = []
    for line in text.splitlines(keepends=True):
        match = re.match(r"( *)([A-Za-z_]+):(.*)", line)
        if match:
            indent, key, tail = match.groups()
            while parents and parents[-1][0] >= len(indent):
                parents.pop()
            path = ".".join([item[1] for item in parents] + [key])
            if path in overrides:
                comment = ("  #" + tail.split("#", 1)[1]) if "#" in tail else ""
                line = indent + key + ": " + json.dumps(overrides[path], ensure_ascii=False) + comment + "\n"
            if not tail.strip():
                parents.append((len(indent), key))
        lines.append(line)
    text = "".join(lines)
    ready = (interactive or environment is not None) and afxx_root is not None
    if ready:
        raw = yaml.safe_load(text)
        for name in targets:
            validate_config(normalize_config(select_environment(raw, name)))
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as stream:
        stream.write(text)
    return {"config": str(output), "source_dir": source, "ready": ready}
