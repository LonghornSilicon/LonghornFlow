"""ChamberShell — wrapping decisions and load-then-test semantics (PLAN.md §7.2)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from longhornflow.exec.chamber import ChamberShell, chamber_shell_for


def test_no_pin_returns_argv_unchanged():
    shell = ChamberShell(module_pin="", binary="echo")
    assert shell.wrap_argv(["echo", "hi"]) == ["echo", "hi"]
    assert "no module" in shell.describe()


def test_pin_with_binary_already_on_path_skips_module(monkeypatch: pytest.MonkeyPatch):
    """If the user has a workstation install on PATH, never force a module load."""
    real = shutil.which("python3") or shutil.which("python")
    assert real, "test relies on python being on PATH"
    shell = ChamberShell(module_pin="python/3.11.0", binary=Path(real).name)
    assert shell.wrap_argv([real, "-V"]) == [real, "-V"]
    assert "skipped" in shell.describe()


def test_pin_with_missing_binary_emits_module_script(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """The chamber path: binary not on PATH → wrap in `bash -c <load-then-test>`."""
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    shell = ChamberShell(
        module_pin="innovus/211/21.18.000",
        binary="innovus",
        module_init=str(tmp_path / "modules" / "init" / "bash"),
        workdir=tmp_path,
    )
    argv = shell.wrap_argv(["innovus", "-stylus", "-files", "x.tcl"])
    assert argv[:2] == ["bash", "-c"]
    script = argv[2]
    # Required guarantees of the chamber wrapper:
    assert "module load innovus/211/21.18.000" in script
    assert "command -v innovus" in script           # load-then-test (PLAN.md §9.4)
    assert "exec innovus -stylus -files x.tcl" in script
    assert "set -e" in script                        # any failed step aborts
    assert f"cd {tmp_path}" in script                # workdir applied (shlex.quote skips safe paths)


def test_extra_setup_lines_are_inlined_before_module_load(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    shell = ChamberShell(
        module_pin="genus/211/21.18.000",
        binary="genus",
        extra_setup=("source /apps/site/env.sh", "umask 022"),
    )
    script = shell.wrap_argv(["genus", "-batch"])[2]
    assert script.index("source /apps/site/env.sh") < script.index("module load")
    assert script.index("umask 022") < script.index("module load")


def test_chamber_shell_for_reads_site_config(monkeypatch: pytest.MonkeyPatch):
    """Site config is the single tunable surface for chamber-shape (PLAN.md §6.1)."""
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    site = {
        "module_init": "/opt/Modules/init/bash",
        "module_cmd": "module",
        "extra_setup": ["source /chamber/env"],
    }
    shell = chamber_shell_for(site, module_pin="tempus/251/25.12.000", binary="tempus")
    script = shell.wrap_argv(["tempus", "-cmd", "-files", "sta.tcl"])[2]
    assert "/opt/Modules/init/bash" in script
    assert "source /chamber/env" in script
    assert "exec tempus -cmd -files sta.tcl" in script


def test_modules_home_env_is_honored(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """When MODULESHOME points at a real init/bash, prefer it over the hardcoded list."""
    init = tmp_path / "MyMod" / "init" / "bash"
    init.parent.mkdir(parents=True)
    init.write_text("# fake modules init\n")
    monkeypatch.setenv("MODULESHOME", str(tmp_path / "MyMod"))
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    shell = ChamberShell(module_pin="x/1", binary="x")
    script = shell.wrap_argv(["x"])[2]
    assert str(init) in script


def test_describe_reports_decision():
    assert ChamberShell().describe() == "direct (no module)"
    real = shutil.which("ls")
    assert real, "test relies on ls being on PATH"
    assert "skipped" in ChamberShell(module_pin="ls/x", binary="ls").describe()
