"""Optional Triton Ascend uses the managed wheel/lock/update lifecycle."""
from pathlib import Path

import pytest

from afxx import common, config, config_save, execution
from afxx.environment import python as env
from test_af_python_env import env_cfg, managed, wheel


@pytest.mark.parametrize("version", ["latest", "3.2.0.dev20261201"])
def test_download_uses_nightly_and_records_exact_version(env_cfg, tmp_path, monkeypatch, version):
    env_cfg["python_env"]["triton_ascend"] = {"version": version}
    staging = tmp_path / "download"
    staging.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()
    calls = []
    def download(command, **kwargs):
        calls.append(command)
        wheel(staging / "triton_ascend-3.2.0.dev20261201-py3-none-any.whl", "triton-ascend", "3.2.0.dev20261201")
    monkeypatch.setattr(common, "run", download)
    monkeypatch.setattr(env, "compatible_wheels", lambda c, names: names)
    result = env.cache_wheel(env_cfg, "triton_ascend", tmp_path, staging, cache)
    assert calls[0][-2:] == ["--extra-index-url", config.package_source("triton_ascend_nightly_index")]
    assert ("triton-ascend" if version == "latest" else "triton-ascend==" + version) in calls[0]
    assert calls[0][calls[0].index("--index-url") + 1] == config.package_source("triton_ascend_dependency_index")
    assert "--pre" not in calls[0]
    assert result["source"] == {"version": "3.2.0.dev20261201"}
    assert common.sha(Path(result["path"])) == result["sha256"]


@pytest.mark.parametrize("failure", [False, True])
def test_first_install_and_rollback_preserve_existing_packages(env_cfg, tmp_path, monkeypatch, failure):
    before, job = managed(env_cfg, tmp_path)
    inventory = dict(before["packages"])
    target = dict(inventory, **{"triton-ascend": "3.2.0"})
    candidate = {"path": str(tmp_path / "triton.whl"), "sha256": "new",
                 "metadata": {"name": "triton-ascend", "version": "3.2.0"},
                 "source": {"version": "3.2.0"}}
    locked = job / "new.toml"
    locked.write_text("".join(f'[[packages]]\nname="{k}"\nversion="{v}"\n' for k,v in target.items()))
    monkeypatch.setattr(env, "packages", lambda c: dict(inventory))
    monkeypatch.setattr(env, "artifact", lambda *a: candidate)
    monkeypatch.setattr(env, "resolve", lambda *a, **k: locked)
    monkeypatch.setattr(common, "capture", lambda *a, **k: "uv fixture")
    calls = []
    def sync(c, lock, job, changed):
        calls.append(lock)
        assert changed == ["triton-ascend"]
        inventory.clear()
        inventory.update(target if lock == locked else before["packages"])
    monkeypatch.setattr(env, "sync", sync)
    def verify(*a):
        if failure and "triton-ascend" in inventory:
            raise ValueError("triton verification failed")
    monkeypatch.setattr(env, "verify", verify)
    if failure:
        with pytest.raises(ValueError, match="triton verification failed"):
            env.update(env_cfg, job, {"triton_ascend": "latest"})
        assert inventory == before["packages"]
        assert common.read(job / "result.json")["rollback"]["state"] == "restored"
        assert len(calls) == 2
    else:
        env.update(env_cfg, job, {"triton_ascend": "latest"})
        assert inventory == target
        assert common.read(env.state_path(env_cfg))["artifacts"]["triton_ascend"] == candidate
        assert len(calls) == 1


def test_unselected_component_uses_manifest_not_init_config(env_cfg, tmp_path):
    before, _ = managed(env_cfg, tmp_path)
    env_cfg["python_env"]["triton_ascend"] = {"version": "latest"}
    assert env.update_config(env_cfg, before, {"afx": "latest"})["python_env"]["triton_ascend"] is None
    before["artifacts"]["triton_ascend"] = {"source": {"version": "3.2.0"}}
    assert env.update_config(env_cfg, before, {"afx": "latest"})["python_env"]["triton_ascend"] == {"version": "3.2.0"}


@pytest.mark.parametrize("value", ["--pre", "", "latest;bad"])
def test_reject_invalid_selector(value):
    with pytest.raises(common.WorkflowError):
        env.validate_selection({"triton_ascend": value})


def test_save_config_optional_null(monkeypatch):
    monkeypatch.setattr(config, "validate_config", lambda c: c)
    monkeypatch.setattr(config, "normalize_config", lambda c: c)
    text = config_save.render("python_env:\n  triton_ascend: null\n", {"python_env": {"triton_ascend": {"version": "3.2.0"}}})
    import yaml
    assert yaml.safe_load(text)["python_env"]["triton_ascend"] == {"version": "3.2.0"}


def test_frozen_config_pins_optional_wheel(env_cfg, tmp_path):
    before, _ = managed(env_cfg, tmp_path)
    before["python"] = "Python 3.11.15"
    before["artifacts"]["afx"]["metadata"] = {"version": "0.6.1"}
    before["artifacts"]["triton_ascend"] = {"metadata": {"version": "3.2.0"}, "sha256": "triton-sha"}
    frozen = execution.frozen_config(env_cfg, before)
    assert frozen["python_env"]["triton_ascend"] == {"version": "3.2.0"}
    assert frozen["environment_lock"]["wheels"]["triton_ascend"] == "triton-sha"


@pytest.mark.parametrize("pin", [None, "3.6.0"])
def test_resolve_optional_wheel_protects_unselected_versions(env_cfg, tmp_path, monkeypatch, pin):
    previous = tmp_path / "previous.toml"
    previous.write_text('[[packages]]\nname="triton-ascend"\nversion="3.2.0"\n')
    artifacts = {name: {"path": str(tmp_path / (name + ".whl"))} for name in env.DISTRIBUTIONS}
    artifacts["triton_ascend"]["metadata"] = {"requires": ["triton>=3" if pin else "triton==3.6.0", "pandas>=2", "torch>=2"]}
    seen = {}
    def compile(c, args, job):
        seen["project"] = env.tomllib.loads((job / "pyproject.toml").read_text())
        seen["constraints"] = (job / "stable-constraints.txt").read_text()
        Path(args[args.index("--output-file") + 1]).write_text(previous.read_text())
    monkeypatch.setattr(env, "uv", compile)
    env.resolve(env_cfg, artifacts, tmp_path, previous=previous, changed=["autofusex"], triton_version=pin)
    project = seen["project"]
    assert "triton==3.6.0" in project["project"]["dependencies"]
    assert "pandas>=2" in project["project"]["dependencies"]
    sources = project["tool"]["uv"]["sources"]
    assert sources["triton"]["index"] == "triton-ascend-dependencies"
    assert sources["pandas"]["index"] == "triton-ascend-dependencies"
    assert "torch" not in sources  # fixture has no dedicated torch index
    assert "numpy" not in sources
    indexes = project["tool"]["uv"]["index"]
    assert next(i for i in indexes if i["name"] == "triton-ascend-dependencies")["explicit"] is True
    triton = [v for v in project["project"]["dependencies"] if v.startswith("triton-ascend")]
    assert triton == ["triton-ascend @ " + Path(artifacts["triton_ascend"]["path"]).as_uri()]
    assert "triton-ascend==3.2.0" in seen["constraints"]


def test_normalize_default_and_optional_config():
    raw = {"afxx_root": "/tmp/afxx-env", "python_env": {"triton_ascend": {"version": "latest"}}}
    assert config.normalize_config(raw)["python_env"]["triton_ascend"] == {"version": "latest"}
    assert config.normalize_config(dict(raw, python_env={}))["python_env"]["triton_ascend"] == {"version": "latest"}
    assert config.normalize_config(dict(raw, python_env={"triton_ascend": None}))["python_env"]["triton_ascend"] is None
