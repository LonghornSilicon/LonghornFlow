"""`lhsflow` command-line interface (PLAN.md §12.1).

Supports both the flag form (`lhsflow --design d --from synth --to route`) and the sub-command form
(`lhsflow run --design d --from synth --to route`); both resolve to the same RunRequest. Global
flags (--workspace/--site/--json/--dry-run/-v/-q) are accepted anywhere on the line.

Implemented: version, doctor, tech (list/show/check), config show, list, run/stage/resume
(execution + --dry-run planning), and per-stage `metrics`. Reporting/compare/reproduce land in M2+.
"""

from __future__ import annotations

import argparse
import json as jsonlib
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from longhornflow import __version__
from longhornflow.core.flow import FlowError
from longhornflow.sdk import Project, RunRequest

# Exit codes (PLAN.md §12.2)
EXIT_OK = 0
EXIT_FLOW = 1
EXIT_QOR = 2
EXIT_CONFIG = 3
EXIT_PREFLIGHT = 4
EXIT_NOTIMPL = 70

COMMANDS = {
    "run", "import", "stage", "resume", "metrics", "report", "compare",
    "list", "show", "clean", "doctor", "reconcile", "reindex", "reproduce",
    "tech", "regress", "config", "version",
}

# Stubs that land in M2+.
_NOT_IMPL = {
    "import": "RTL import",
    "report": "QoR reporting",
    "compare": "run comparison",
    "show": "run/stage/checkpoint inspection",
    "clean": "run-area cleanup",
    "reconcile": "orphaned-job recovery",
    "reindex": "DB reindex from manifests",
    "reproduce": "determinism check",
    "regress": "regression harness",
}


# ─────────────────────────────────────────────────────────────────────────────
# Output helpers
# ─────────────────────────────────────────────────────────────────────────────


def _supports_color() -> bool:
    return sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def _c(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _supports_color() else text


def status_line(label: str, state: str, detail: str = "") -> str:
    colors = {"OK": "32", "WARN": "33", "FAIL": "31", "INFO": "36"}
    tag = _c(f"[{state:^4}]", colors.get(state, "0"))
    return f"  {tag} {label}" + (f"  — {detail}" if detail else "")


def emit_json(obj: Any) -> None:
    print(jsonlib.dumps(obj, indent=2, default=str))


# ─────────────────────────────────────────────────────────────────────────────
# Global-flag extraction (accepted anywhere) + flag-form normalization
# ─────────────────────────────────────────────────────────────────────────────


def extract_globals(argv: list[str]) -> tuple[dict[str, Any], list[str]]:
    g: dict[str, Any] = {"workspace": ".", "site": "local", "json": False,
                         "dry_run": False, "verbose": 0}
    rest: list[str] = []
    it = iter(argv)
    for tok in it:
        if tok in ("--workspace", "-w"):
            g["workspace"] = next(it, ".")
        elif tok.startswith("--workspace="):
            g["workspace"] = tok.split("=", 1)[1]
        elif tok == "--site":
            g["site"] = next(it, "local")
        elif tok.startswith("--site="):
            g["site"] = tok.split("=", 1)[1]
        elif tok == "--json":
            g["json"] = True
        elif tok == "--dry-run":
            g["dry_run"] = True
        elif tok in ("-v", "--verbose"):
            g["verbose"] += 1
        elif tok in ("-q", "--quiet"):
            g["verbose"] -= 1
        else:
            rest.append(tok)
    return g, rest


def _has(rest: list[str], *flags: str) -> bool:
    return any(t in flags or any(t.startswith(f + "=") for f in flags) for t in rest)


def normalize(rest: list[str]) -> list[str]:
    """Map the flag form to an explicit sub-command."""
    if any(tok in COMMANDS for tok in rest):
        return rest
    if "--metrics" in rest:
        return ["metrics"] + [t for t in rest if t != "--metrics"]
    if "--report" in rest:
        i = rest.index("--report")
        kind = rest[i + 1] if i + 1 < len(rest) else "all"
        return ["report", "--kind", kind] + rest[:i] + rest[i + 2:]
    if "--compare" in rest:
        i = rest.index("--compare")
        a = rest[i + 1] if i + 1 < len(rest) else ""
        b = rest[i + 2] if i + 2 < len(rest) else ""
        return ["compare", a, b] + rest[:i] + rest[i + 3:]
    if _has(rest, "--from", "--to", "--stage", "--resume", "--checkpoint", "--design", "-d"):
        return ["run"] + rest
    return rest


# ─────────────────────────────────────────────────────────────────────────────
# Argument parser (sub-commands)
# ─────────────────────────────────────────────────────────────────────────────


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="lhsflow",
        description="LonghornFlow — Cadence-native physical-design platform (RTL → GDSII).",
    )
    p.add_argument("--version", action="version", version=f"lhsflow {__version__}")
    sub = p.add_subparsers(dest="command")

    def design_args(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--design", "-d", required=True, help="design name")
        sp.add_argument("--profile", help="run profile (profiles/<name>.yml)")
        sp.add_argument("--adapter", help="override the engine adapter for all stages")
        sp.add_argument("--set", action="append", default=[], metavar="k=v",
                        help="config override (repeatable)")

    sp_run = sub.add_parser("run", help="run a stage range")
    design_args(sp_run)
    sp_run.add_argument("--from", dest="from_", help="start stage")
    sp_run.add_argument("--to", help="end stage")
    sp_run.add_argument("--stage", help="run exactly one stage")
    sp_run.add_argument("--resume", help="resume from last good checkpoint at/before stage")
    sp_run.add_argument("--checkpoint", help="force a checkpoint at this stage")
    sp_run.add_argument("--label", help="human label for the run")

    sp_stage = sub.add_parser("stage", help="run exactly one stage")
    design_args(sp_stage)
    sp_stage.add_argument("stage", help="stage name")

    sp_resume = sub.add_parser("resume", help="resume a run")
    design_args(sp_resume)
    sp_resume.add_argument("stage", help="stage to resume at")

    sp_metrics = sub.add_parser("metrics", help="per-stage canonical QoR extraction")
    sp_metrics.add_argument("--design", "-d", required=True, help="design name")
    sp_metrics.add_argument("--stage", help="stage name (omit with --all-stages)")
    sp_metrics.add_argument("--all-stages", action="store_true")
    sp_metrics.add_argument("--run", help="run id (default: latest run)")
    sp_metrics.add_argument("--keys", help="comma-separated canonical keys to select")

    sp_cfg = sub.add_parser("config", help="config introspection")
    cfg_sub = sp_cfg.add_subparsers(dest="config_cmd")
    sp_cfg_show = cfg_sub.add_parser("show", help="resolve + print the layered config")
    design_args(sp_cfg_show)

    sp_tech = sub.add_parser("tech", help="technology/PDK introspection")
    tech_sub = sp_tech.add_subparsers(dest="tech_cmd")
    tech_sub.add_parser("list", help="list technologies")
    sp_tech_show = tech_sub.add_parser("show", help="show a technology")
    sp_tech_show.add_argument("name")
    sp_tech_check = tech_sub.add_parser("check", help="verify a technology's PDK files")
    sp_tech_check.add_argument("name")

    sp_list = sub.add_parser("list", help="list designs | techs | runs")
    sp_list.add_argument("what", choices=["designs", "techs", "runs"])

    sub.add_parser("doctor", help="environment preflight")
    sub.add_parser("version", help="print version")
    # Not-implemented commands (import/metrics/report/compare/show/clean/...) are intercepted in
    # main() before argparse, so their M1+ flags don't need declaring yet.
    return p


# ─────────────────────────────────────────────────────────────────────────────
# Command handlers
# ─────────────────────────────────────────────────────────────────────────────


def cmd_version(g: dict, args) -> int:
    if g["json"]:
        emit_json({"version": __version__})
    else:
        print(f"lhsflow {__version__}")
    return EXIT_OK


def cmd_doctor(g: dict, args) -> int:
    checks: list[tuple[str, str, str]] = []

    # Python + deps
    pyok = sys.version_info >= (3, 10)
    checks.append(("Python ≥ 3.10",
                   "OK" if pyok else "FAIL",
                   f"{sys.version_info.major}.{sys.version_info.minor}"))
    for mod in ("pydantic", "yaml", "jinja2"):
        try:
            __import__(mod)
            checks.append((f"dependency: {mod}", "OK", ""))
        except ImportError:
            checks.append((f"dependency: {mod}", "FAIL", "not importable"))

    # workspace
    ws = Path(g["workspace"]).resolve()
    checks.append(("workspace", "OK" if ws.is_dir() else "FAIL", str(ws)))
    writable = os.access(ws, os.W_OK)
    checks.append(("workspace writable", "OK" if writable else "WARN",
                   "" if writable else "read-only; runs would fall back to /tmp"))

    # database
    try:
        from longhornflow.store.db import open_db
        proj = Project.open(ws, site=g["site"])
        db = open_db(proj.db_path)
        checks.append(("metadata DB", "OK", f"v{db.current_version()}, {len(db.tables())} tables"))
        db.close()
    except Exception as exc:  # noqa: BLE001
        checks.append(("metadata DB", "FAIL", str(exc)))

    # project discovery
    proj = Project.open(ws, site=g["site"])
    designs, techs = proj.designs(), proj.techs()
    flows = sorted(f.stem for f in proj.paths.flows_dir.glob("*.yml")) \
        if proj.paths.flows_dir.is_dir() else []
    checks.append(("designs discovered",
                   "OK" if designs else "WARN",
                   ", ".join(designs) or "none (create designs/<name>/design.yml)"))
    checks.append(("technologies discovered",
                   "OK" if techs else "WARN", ", ".join(techs) or "none"))
    checks.append(("flows discovered",
                   "OK" if flows else "WARN", ", ".join(flows) or "none"))

    # Cadence tools (informational; not required in M0). On the chamber these resolve via
    # `module load <pin>` (autofs), so "not on PATH" before a module load is expected — the
    # executor wrapper does the real load-then-test check at submit time (PLAN.md §7.2, §9.4).
    for tool in ("genus", "innovus", "tempus", "voltus", "pegasus", "xrun"):
        path = shutil.which(tool)
        checks.append((f"tool: {tool}", "OK" if path else "WARN",
                       path or "not on PATH (module load <pin> resolves it on the chamber)"))

    # Cadence license environment (informational)
    lic = os.environ.get("CDS_LIC_FILE") or os.environ.get("LM_LICENSE_FILE")
    checks.append(("license env (CDS_LIC_FILE/LM_LICENSE_FILE)",
                   "OK" if lic else "WARN", lic or "unset (license-gated stages would wait)"))

    # X11 (informational)
    checks.append(("X11 $DISPLAY", "OK" if os.environ.get("DISPLAY") else "WARN",
                   os.environ.get("DISPLAY", "unset (GUI tools unavailable)")))

    if g["json"]:
        emit_json([{"check": c, "state": s, "detail": d} for c, s, d in checks])
    else:
        print(_c("lhsflow doctor", "1"))
        for label, state, detail in checks:
            print(status_line(label, state, detail))

    fails = sum(1 for _, s, _ in checks if s == "FAIL")
    if not g["json"]:
        print()
        print(_c(f"  {fails} FAIL", "31" if fails else "32") + ", "
              + f"{sum(1 for _, s, _ in checks if s == 'WARN')} WARN")
    return EXIT_PREFLIGHT if fails else EXIT_OK


def cmd_tech(g: dict, args) -> int:
    proj = Project.open(g["workspace"], site=g["site"])
    if args.tech_cmd == "list" or args.tech_cmd is None:
        techs = proj.techs()
        if g["json"]:
            emit_json(techs)
        else:
            print(_c("technologies", "1"))
            for name in techs:
                t = proj.tech(name)
                avail = _c("available", "32") if t.available else _c("unavailable", "33")
                print(f"  {name:<14} {t.node_nm}nm  {t.foundry:<8} {avail}")
            if not techs:
                print("  (none — add tech/<name>/tech.yml)")
        return EXIT_OK

    if args.tech_cmd == "show":
        t = proj.tech(args.name)
        if g["json"]:
            emit_json(t.model_dump())
        else:
            print(_c(f"technology: {t.name}", "1"))
            print(f"  node            {t.node_nm} nm")
            print(f"  foundry         {t.foundry}")
            print(f"  pdk_root        {t.pdk_root or '(unset)'}")
            print(f"  available       {t.available}")
            print(f"  fallback        {t.fallback or '(none)'}")
            print(f"  liberty corners {', '.join(t.liberty) or '(none)'}")
            print(f"  corners         {', '.join(c.name for c in t.corners) or '(none)'}")
        return EXIT_OK

    if args.tech_cmd == "check":
        t = proj.tech(args.name)
        files = {
            "pdk_root": t.pdk_root, "tech_lef": t.tech_lef,
            "drc_rules": t.drc_rules, "lvs_rules": t.lvs_rules,
            **{f"lef[{i}]": p for i, p in enumerate(t.lefs)},
            **{f"liberty[{k}]": v for k, v in t.liberty.items()},
        }
        missing = 0
        print(_c(f"tech check: {t.name}", "1"))
        for label, path in files.items():
            if not path:
                continue
            ok = Path(path).exists()
            missing += 0 if ok else 1
            print(status_line(label, "OK" if ok else "FAIL", path))
        print()
        print(_c(f"  {missing} missing path(s)", "31" if missing else "32"))
        return EXIT_PREFLIGHT if missing else EXIT_OK
    return EXIT_OK


def cmd_config(g: dict, args) -> int:
    if args.config_cmd != "show":
        print("usage: lhsflow config show --design <name>", file=sys.stderr)
        return EXIT_CONFIG
    proj = Project.open(g["workspace"], site=g["site"])
    cfg = proj.design(args.design).resolve(
        RunRequest(profile=args.profile, overrides=args.set)
    )
    if g["json"]:
        emit_json({"config_hash": cfg.config_hash, "merged": cfg.merged})
    else:
        print(_c(f"# resolved config for design '{args.design}'", "1"))
        print(f"# config_hash: {cfg.config_hash}")
        print(f"# technology:  {cfg.technology.name} (available={cfg.technology.available})")
        print(f"# flow:        {cfg.flow.name} ({len(cfg.flow.stages)} stages)")
        print()
        print(cfg.to_yaml())
    return EXIT_OK


def cmd_list(g: dict, args) -> int:
    proj = Project.open(g["workspace"], site=g["site"])
    if args.what == "designs":
        items = proj.designs()
    elif args.what == "techs":
        items = proj.techs()
    else:  # runs
        from longhornflow.store.db import open_db
        db = open_db(proj.db_path)
        rows = db.conn.execute(
            "SELECT run_id, design, state FROM run ORDER BY run_id DESC"
        ).fetchall()
        db.close()
        items = [f"{r['run_id']}  {r['design']}  {r['state']}" for r in rows]
    if g["json"]:
        emit_json(items)
    else:
        for it in items:
            print(it)
        if not items:
            print(f"(no {args.what})")
    return EXIT_OK


def _run_request_from(args, g: dict) -> RunRequest:
    return RunRequest(
        from_=getattr(args, "from_", None),
        to=getattr(args, "to", None),
        only=getattr(args, "stage", None),
        resume=getattr(args, "resume", None),
        checkpoint=getattr(args, "checkpoint", None),
        profile=getattr(args, "profile", None),
        adapter=getattr(args, "adapter", None),
        overrides=getattr(args, "set", []) or [],
        label=getattr(args, "label", None),
        dry_run=g["dry_run"],
    )


def _print_plan(plan, g: dict) -> None:
    if g["json"]:
        emit_json({
            "design": plan.design, "flow": plan.flow,
            "config_hash": plan.config_hash, "targets": plan.targets,
            "waves": plan.waves,
        })
        return
    print(_c(f"flow '{plan.flow}'  design '{plan.design}'", "1"))
    print(f"  config_hash : {plan.config_hash[:16]}…")
    print(f"  targets     : {len(plan.targets)} stage(s)")
    print()
    print(_c("  execution waves (parallel groups):", "36"))
    for i, wave in enumerate(plan.waves):
        for name in wave:
            st = plan.graph.stages[name]
            needs = ", ".join(st.needs) or "—"
            print(f"    wave {i}: {name:<16} adapter={st.adapter:<10} needs=[{needs}]")


def cmd_run(g: dict, args) -> int:
    proj = Project.open(g["workspace"], site=g["site"])
    design = proj.design(args.design)
    req = _run_request_from(args, g)
    if req.dry_run:
        _print_plan(design.plan(req), g)
        return EXIT_OK
    handle = design.run(req, console=print)
    if g["json"]:
        emit_json({
            "run_id": handle.run_id, "state": handle.state.value,
            "exit_code": handle.exit_code,
            "stages": handle._outcome.stage_states,
        })
    else:
        color = "32" if handle.exit_code == 0 else "31"
        print()
        print(_c(f"run {handle.run_id}: {handle.state.value.upper()}", color)
              + f"  (work area: {handle.work_root / args.design})")
        if handle.exit_code == EXIT_QOR:
            print(_c("  QoR check failure — see check results above.", "31"))
    return handle.exit_code


def cmd_metrics(g: dict, args) -> int:
    proj = Project.open(g["workspace"], site=g["site"])
    if not args.stage and not args.all_stages:
        print("usage: lhsflow metrics --design D --stage S | --all-stages", file=sys.stderr)
        return EXIT_CONFIG
    from longhornflow.store.db import open_db

    db = open_db(proj.db_path)
    try:
        run_id = args.run
        if not run_id:
            row = db.conn.execute(
                "SELECT run_id FROM run WHERE design=? ORDER BY started_utc DESC LIMIT 1",
                (args.design,),
            ).fetchone()
            if not row:
                print(f"no runs recorded for design '{args.design}'", file=sys.stderr)
                return EXIT_FLOW
            run_id = row["run_id"]
        sql = (
            "SELECT si.stage, m.key, m.value, m.value_str, m.unit, m.direction, m.source "
            "FROM stage_instance si JOIN metric m ON m.stage_id = si.id "
            "WHERE si.run_id = ?"
        )
        params: list = [run_id]
        if args.stage:
            sql += " AND si.stage = ?"
            params.append(args.stage)
        sql += " ORDER BY si.stage, m.key"
        rows = db.conn.execute(sql, params).fetchall()
    finally:
        db.close()
    keys = set(args.keys.split(",")) if args.keys else None
    rows = [r for r in rows if keys is None or r["key"] in keys]
    if g["json"]:
        emit_json([dict(r) for r in rows])
        return EXIT_OK
    if not rows:
        print(f"(no metrics for run {run_id}"
              + (f", stage {args.stage})" if args.stage else ")"))
        return EXIT_OK
    print(_c(f"metrics — design '{args.design}'  run {run_id}", "1"))
    cur_stage = None
    for r in rows:
        if r["stage"] != cur_stage:
            cur_stage = r["stage"]
            print(_c(f"  {cur_stage}", "36"))
        val = r["value_str"] if r["value"] is None else f"{r['value']:g}"
        unit = f" {r['unit']}" if r["unit"] else ""
        print(f"    {r['key']:<28} {val:>14}{unit}   [{r['source']}]")
    return EXIT_OK


def cmd_notimpl(g: dict, args) -> int:
    name = args.command
    print(_c(f"[M0] '{name}' ({_NOT_IMPL.get(name, 'feature')}) is not implemented yet.", "33"),
          file=sys.stderr)
    print("     It depends on the execution plane (M1+). See PLAN.md §14.", file=sys.stderr)
    return EXIT_NOTIMPL


# ─────────────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    g, rest = extract_globals(argv)
    rest = normalize(rest)
    parser = build_parser()

    if not rest:
        parser.print_help()
        return EXIT_OK

    # Intercept not-yet-implemented commands before argparse (their M1+ flags aren't declared).
    if rest[0] in _NOT_IMPL:
        print(
            _c(f"[M0] '{rest[0]}' ({_NOT_IMPL[rest[0]]}) is not implemented yet.", "33"),
            file=sys.stderr,
        )
        print("     It depends on the execution plane (M1+). See PLAN.md §14.", file=sys.stderr)
        return EXIT_NOTIMPL

    args = parser.parse_args(rest)
    if args.command is None:
        parser.print_help()
        return EXIT_OK

    handlers = {
        "version": cmd_version,
        "doctor": cmd_doctor,
        "tech": cmd_tech,
        "config": cmd_config,
        "list": cmd_list,
        "run": cmd_run,
        "stage": cmd_run,
        "resume": cmd_run,
        "metrics": cmd_metrics,
    }
    handler = handlers.get(args.command, cmd_notimpl)

    try:
        return handler(g, args)
    except (FlowError, FileNotFoundError, ValueError) as exc:
        print(_c(f"error: {exc}", "31"), file=sys.stderr)
        return EXIT_CONFIG
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
