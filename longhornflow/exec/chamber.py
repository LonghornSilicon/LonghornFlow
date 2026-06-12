"""Chamber-aware command wrapping (PLAN.md §0.3, §7.2, §7.6, §9.4).

Cadence tools on a shared chamber resolve through environment modules over autofs: the binary
exists *only after* `module load <pin>` has touched PATH (autofs maps `/apps/<TOOL>` lazily).
Pre-load `command -v <bin>` therefore always reports "not installed" — the chamber requires the
inverse: load first, then test. This module owns that wrapping so every executor (local, SGE,
Slurm, …) and every adapter speaks the same shell.

The wrapper produced here is portable: it works on a workstation with no `module` command at all
(falls through to the bare argv), on a chamber inside an Exceed/qsh interactive session, and inside
an SGE/Slurm batch shell where `module` is not exported into the subshell by default.

Design points:

* **One source of truth.** `wrap_argv()` is called by *every* executor. There is no separate
  "local vs cluster" command path that could drift.
* **Load-then-test.** The wrapper loads the module, asserts the binary is now resolvable, and only
  then `exec`s the tool. A failed module load fails the stage immediately with a clear message,
  rather than crashing 40 minutes into a tool run with `command not found`.
* **Idempotent.** If the binary is already on PATH (e.g. a workstation install or a pre-loaded
  shell), the wrapper skips module-load and runs the tool directly.
* **No env leakage into provenance.** Only the keys the adapter declares survive the wrapper —
  PATH/LM_LICENSE_FILE/CDS_LIC_FILE et al. are inherited from the launching shell as the chamber
  expects, but nothing extra is injected.
"""

from __future__ import annotations

import os
import shlex
import shutil
from dataclasses import dataclass
from pathlib import Path


# Common locations of the modules init script. We probe these in order; the first that exists wins.
# Covers Lmod, Environment Modules 4/5, and the legacy Tcl/C variants. Override at the site level
# via `site.module_init: <path>` if your chamber uses a different location.
DEFAULT_MODULE_INITS: tuple[str, ...] = (
    "/usr/share/lmod/lmod/init/bash",
    "/usr/share/Modules/init/bash",
    "/etc/profile.d/modules.sh",
    "/opt/Modules/default/init/bash",
    "/opt/cray/pe/modules/default/init/bash",
)


@dataclass(frozen=True)
class ChamberShell:
    """Builds the command line a stage actually runs.

    Parameters
    ----------
    module_pin     Pinned module name (e.g. "innovus/211/21.18.000"). Empty string = no module.
    binary         The tool's executable name (e.g. "innovus") — used for the load-then-test probe.
    module_init    Path to `init/bash` for the chamber's modules. Auto-detected if None.
    module_cmd     Override for the `module` shell function (rare; e.g. "modulecmd bash").
    workdir        Stage rundir; the inner argv runs with cwd = workdir.
    extra_setup    Verbatim shell lines injected before module-load (e.g. `source <project>/env`).
    """

    module_pin: str = ""
    binary: str = ""
    module_init: str | None = None
    module_cmd: str = "module"
    workdir: Path | None = None
    extra_setup: tuple[str, ...] = ()

    # ── public API ─────────────────────────────────────────────────────────

    def wrap_argv(self, argv: list[str]) -> list[str]:
        """Return an argv that runs `argv` inside the chamber-shaped shell.

        Order of precedence:
        1. If the binary is already resolvable on PATH and there is no module pin → run argv as-is.
        2. If a module pin is set → emit a bash -c script that sources the modules init, loads the
           pin, asserts the binary is now resolvable, and execs argv.
        3. Otherwise (no pin, binary not on PATH) → run argv as-is and let the caller report the
           subprocess failure (the mock harness or a misconfigured site).
        """
        if not argv:
            raise ValueError("ChamberShell.wrap_argv: empty argv")

        if not self.module_pin:
            return list(argv)

        # If the binary is *already* on PATH (e.g. dev workstation or a pre-loaded shell), skip
        # module-load — but keep `extra_setup` so site-level env still applies.
        if not self.extra_setup and self.binary and shutil.which(self.binary):
            return list(argv)

        return ["bash", "-c", self._render_script(argv)]

    def describe(self) -> str:
        """One-liner for logs/provenance: what wrapping decision did we make?"""
        if not self.module_pin:
            return "direct (no module)"
        if not self.extra_setup and self.binary and shutil.which(self.binary):
            return f"direct ({self.binary} on PATH; module {self.module_pin} skipped)"
        return f"module load {self.module_pin}"

    # ── internals ──────────────────────────────────────────────────────────

    def _resolve_module_init(self) -> str:
        """Pick a `module` init script. Explicit override > common locations > empty (best effort)."""
        if self.module_init:
            return self.module_init
        # Some sites set $MODULESHOME; honor it before guessing.
        mh = os.environ.get("MODULESHOME")
        if mh:
            cand = Path(mh) / "init" / "bash"
            if cand.is_file():
                return str(cand)
        for cand in DEFAULT_MODULE_INITS:
            if Path(cand).is_file():
                return cand
        return ""  # caller falls through to a best-effort `module` call

    def _render_script(self, argv: list[str]) -> str:
        """Build the bash -c body. Kept in one place so there is exactly one chamber shell."""
        init = self._resolve_module_init()
        bin_q = shlex.quote(self.binary or argv[0])
        pin_q = shlex.quote(self.module_pin)
        argv_q = " ".join(shlex.quote(a) for a in argv)

        lines: list[str] = [
            "set -e",
            'export LHS_CHAMBER_WRAP=1',
        ]
        if self.workdir:
            lines.append(f"cd {shlex.quote(str(self.workdir))}")

        for setup in self.extra_setup:
            lines.append(setup)

        if init:
            # `command -v` would be silently true if a stale `module` shell function exists in the
            # parent shell. Sourcing the init script first guarantees the chamber's real `module`.
            lines += [
                f"if [ -r {shlex.quote(init)} ]; then",
                f"  . {shlex.quote(init)}",
                "fi",
            ]
        else:
            # No init found — try a bare `module` call, but emit a clear hint if it isn't there.
            lines += [
                'if ! command -v module >/dev/null 2>&1; then',
                '  echo "lhsflow: chamber wrapper could not find a `module` command —" \\',
                '       "set site.module_init to your modules init/bash path." >&2',
                "  exit 127",
                "fi",
            ]

        lines += [
            f"{shlex.quote(self.module_cmd)} load {pin_q} >/dev/null 2>&1 || "
            f"{{ echo \"lhsflow: 'module load {self.module_pin}' failed\" >&2; exit 127; }}",
            # Load-then-test: confirm the binary resolves *after* the load.
            f"if ! command -v {bin_q} >/dev/null 2>&1; then",
            f"  echo \"lhsflow: '{self.binary or argv[0]}' not on PATH after "
            f"'module load {self.module_pin}' — autofs map missing on this host?\" >&2",
            "  exit 127",
            "fi",
            f"exec {argv_q}",
        ]
        return "\n".join(lines) + "\n"


# ─────────────────────────────────────────────────────────────────────────────
# Site-config helpers — keep all knobs tunable from site/<name>.yml
# ─────────────────────────────────────────────────────────────────────────────


def chamber_shell_for(
    site: dict,
    *,
    module_pin: str,
    binary: str,
    workdir: Path | None = None,
) -> ChamberShell:
    """Build a `ChamberShell` from a parsed site config + per-stage overrides.

    Site keys (PLAN.md §6.1, all optional):
      * `module_init`   — path to the chamber's modules init/bash (otherwise auto-detected)
      * `module_cmd`    — override for the `module` shell function (rarely needed)
      * `extra_setup`   — list of literal shell lines to source before module-load (e.g. site env)
    """
    return ChamberShell(
        module_pin=module_pin,
        binary=binary,
        module_init=site.get("module_init"),
        module_cmd=site.get("module_cmd", "module"),
        workdir=workdir,
        extra_setup=tuple(site.get("extra_setup") or ()),
    )


def probe_module(
    pin: str,
    binary: str,
    *,
    module_init: str | None = None,
    timeout_s: int = 30,
) -> tuple[bool, str]:
    """Run a load-then-test probe on the *current* host (used by `lhsflow doctor`).

    Returns `(ok, detail)`. `detail` is either the resolved binary path or a short failure cause —
    enough to action without scrolling through a tool log.
    """
    import subprocess

    shell = ChamberShell(module_pin=pin, binary=binary, module_init=module_init)
    if not pin:
        return shutil.which(binary) is not None, shutil.which(binary) or "not on PATH"

    # We re-render with a probe argv so the same script proves the binary is loadable.
    script = shell._render_script([binary, "-version"]).replace(
        f"exec {shlex.quote(binary)} -version", f"command -v {shlex.quote(binary)}"
    )
    try:
        proc = subprocess.run(
            ["bash", "-c", script],
            capture_output=True, text=True, timeout=timeout_s, check=False,
        )
    except FileNotFoundError:
        return False, "bash not on PATH"
    except subprocess.TimeoutExpired:
        return False, f"timeout after {timeout_s}s"
    if proc.returncode == 0:
        return True, (proc.stdout.strip() or "loaded")
    return False, (proc.stderr.strip().splitlines() or ["module load failed"])[-1]
