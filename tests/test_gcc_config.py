import json
import pytest
from afxx import config
from afxx.environment import runtime


@pytest.mark.parametrize("mlir", [True, False])
def test_gcc_override(cfg, monkeypatch, mlir):
    cfg["build"].update(gcc_bin_dir="/opt/gcc-13/bin", enable_mlir=mlir)
    config.validate_config(cfg)
    monkeypatch.setattr(runtime.workflow_common, "capture", lambda *a, **k: json.dumps({
        "CC": "/usr/bin/cc", "CXX": "/usr/bin/c++"}))
    env = runtime.environment(cfg)
    assert env["CC"] == "/opt/gcc-13/bin/gcc"
    assert env["CXX"] == "/opt/gcc-13/bin/g++"


def test_no_gcc_override_preserves_environment(cfg, monkeypatch):
    cfg["build"]["gcc_bin_dir"] = None
    config.validate_config(cfg)
    monkeypatch.setattr(runtime.workflow_common, "capture", lambda *a, **k: json.dumps({
        "CC": "/custom/gcc", "CXX": "/custom/g++"}))
    env = runtime.environment(cfg)
    assert env["CC"] == "/custom/gcc" and env["CXX"] == "/custom/g++"


def test_relative_gcc_directory_rejected(cfg):
    cfg["build"]["gcc_bin_dir"] = "gcc/bin"
    with pytest.raises(ValueError, match="absolute path"):
        config.validate_config(cfg)
