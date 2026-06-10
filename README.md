# LonghornFlow

A Cadence-native, production-grade **physical-design platform**: RTL → GDSII → tapeout, built from
modular per-engine adapters over the Cadence digital-implementation and signoff toolchain (Genus,
Innovus, Tempus/Quantus/Voltus, Pegasus), driven by one CLI, with dependency tracking, reproducible
runs, distributed execution, and PDK abstraction.

LonghornFlow treats **the flow as a portable asset and each engine as a versioned, swappable Cadence
tool**. The same flow DAG runs unchanged when a tool version is re-pinned (`genus/211` ↔
`genus/251`) — only the adapter's module pin changes, never the flow.

See [`PLAN.md`](PLAN.md) for the full architecture and roadmap.

---

## Status: M1 (local execution + per-stage QoR)

The control plane **and** a local execution plane are wired. A full `rtl2gds` flow runs end to end
today, produces a GDS plus canonical per-stage QoR, and rebuilds incrementally on re-run.

Crucially, this works **without any Cadence tools installed**: when an engine's binary is not on
`PATH`, LonghornFlow runs an **explicit mock** of that engine (recorded in provenance as
`tool_version=mock(<pin>)`, surfaced in the CLI with a `[WARN]`). The mock fabricates native-format
reports and placeholder artifacts so the *real* render → run → parse → check → publish → metrics path
is exercised off-chamber. A mocked PASS is a pipeline test, **never** a silicon result. See
[Mock vs. chamber](#mock-vs-chamber) below.

What works today:

- `lhsflow doctor` — environment preflight (Python, deps, workspace, DB, discovered designs/techs, tool/license probe)
- `lhsflow tech list` / `lhsflow tech show <name>` / `lhsflow tech check <name>` — PDK/technology introspection and file-readability check
- `lhsflow config show --design <d>` — resolve the layered config and print it + its content hash
- `lhsflow run --design <d> [--from <stage>] [--to <stage>] [--dry-run]` — compile the DAG and execute a stage range; `--dry-run` prints the planned waves
- `lhsflow run --design <d> --stage <stage>` / `--resume <stage>` — single-stage / resume execution from upstream `release/` artifacts
- `lhsflow metrics --design <d> --stage <stage> | --all-stages [--keys ...] [--run ID]` — per-stage canonical QoR extraction (text or `--json`)
- `lhsflow list designs | techs | runs`
- Incremental rebuild: a second identical run is served from the content-hash cache (`[CACHE]` hits), not re-executed

Not implemented yet (tracked in [`PLAN.md` §14](PLAN.md)):

- Cluster executors (SGE/Slurm/LSF/k8s) and the autofs module load-then-test wrapper — only `LocalExecutor` exists
- License Broker, MCMM/scenario manager, the web dashboard, and the regression harness
- The `import`, `report`, `compare`, `show`, `clean`, `reconcile`, `reindex`, `reproduce`, `regress` CLI verbs (stubbed; return "not implemented")
- ECO-loop convergence and full tapeout realism; HLS/Xcelium/Verisium/Conformal/Virtuoso adapters

---

## Install

Requires Python ≥ 3.10. Runtime dependencies: `pydantic`, `pyyaml`, `jinja2`.

```bash
pip install -e .            # from a clone (editable)
pip install -e ".[dev]"     # also install pytest/ruff/mypy for the test suite
# or, once published:
# pip install longhornflow
```

LonghornFlow is pure Python and runs anywhere Python does — macOS, Linux, or WSL. There are no
platform-specific build steps. (The macOS-only chamber-sync runner described elsewhere in the org is
unrelated to LonghornFlow itself.)

## Quickstart

The repo ships a bundled example (`designs/example_core`) targeting the Cadence Generic PDK
(`gpdk045`). Every command below works on a fresh clone with **no Cadence tools installed** — the
engines run as explicit mocks.

```bash
# 1. Check your environment (Cadence tools show as WARN off-chamber — expected)
lhsflow doctor

# 2. Inspect the bundled technology
lhsflow tech list
lhsflow tech show gpdk045
lhsflow tech check gpdk045          # FAILs until a real PDK is readable (expected off-chamber)

# 3. Resolve the layered config (round-trips to YAML + a content hash)
lhsflow config show --design example_core

# 4. Preview the physical-design DAG for any stage range
lhsflow run --design example_core --from synth --to detail_route --dry-run

# 5. Run the full rtl2gds flow end to end (mock engines off-chamber → GDS + QoR)
lhsflow run --design example_core
#   → produces work/example_core/release/example_core.routed.gds and per-stage metrics

# 6. Extract per-stage canonical QoR
lhsflow metrics --design example_core --stage cts
lhsflow metrics --design example_core --all-stages
lhsflow --json metrics --design example_core --stage detail_route --keys timing.wns,route.drc_count

# 7. Re-run: unchanged stages are served from the incremental cache ([CACHE] hits)
lhsflow run --design example_core

# 8. Inspect runs
lhsflow list runs
```

Generated state lives under `work/` (artifact store: run dirs, `release/` contract, CAS) and
`.lhsflow/` (the SQLite metadata index). Both are gitignored; delete them anytime to start clean.

## Mock vs. chamber

| | Off-chamber (macOS / Linux / WSL, no Cadence) | On the chamber (Cadence available) |
|---|---|---|
| Engine execution | Explicit mock (`tool_version=mock(<pin>)`, `[WARN]` in CLI) | Real Genus/Innovus/… subprocess |
| `mock_missing_tools` | `true` (default in `site/local.yml`) | set **`false`** so a missing tool fails loudly |
| Tool resolution | n/a | `module load <pin>` in your interactive shell *before* `lhsflow` (the `LocalExecutor` inherits the environment; autofs/SGE wrapping is M2) |
| PDK | `gpdk045.available = false`; flow still runs (mock) | set `PDK_ROOT`; `lhsflow tech check gpdk045` should be clean |
| Result meaning | Pipeline / plumbing test only | Real QoR |

The recipes under `recipes/` are genuine Cadence Tcl/RSF (Stylus Common UI, Pegasus RSF) but have
not yet been hardened against live tools, so the first real chamber run should expect per-stage
recipe iteration.

## Concepts

| Term | Meaning |
|---|---|
| **Design** | a top-level block under implementation (RTL + constraints + target tech) |
| **Flow** | an ordered DAG of stages (e.g. `rtl2gds`) |
| **Stage / engine** | one physical-design component (`global_place`, `cts`, `detail_route`, …) |
| **Run** | one execution of a flow (or sub-range) for a design, identified by a `run-id` |
| **Scenario** | an MCMM (corner × mode) analysis view |
| **Adapter** | a plugin that drives one Cadence tool (Genus, Innovus, Tempus, …) |

## Configuration layering

Config is resolved by deep-merging an ordered layer stack (low → high precedence), then
Jinja-templating, then schema-validating:

```
platform defaults  →  site  →  technology  →  flow  →  design  →  profile  →  CLI --set overrides
```

Project files live under `flows/`, `tech/`, `designs/`, `profiles/`, and `site/`. See
[`PLAN.md` §6](PLAN.md) for the inheritance model.

## Repository layout

```
longhornflow/        the platform package (core, exec, store, adapters, cli, sdk)
recipes/             Jinja-templated Cadence Tcl/RSF, one per engine stage
flows/               flow DAG definitions (rtl2gds, _base_pnr, …)
tech/                technology/PDK abstractions (gpdk045, …)
designs/             example design(s)
profiles/            run profiles (quick, signoff, …)
site/                site/cluster config (queues, work_root, module pins, mock toggle)
tests/               pytest smoke test (end-to-end mock run)
PLAN.md              full architecture & roadmap
```

## Tests

```bash
pip install -e ".[dev]"
pytest
```

The smoke test runs the full `example_core` flow in mock mode in a temp workspace and asserts the run
passes, the GDS is published to `release/`, per-stage QoR is emitted, and a re-run is served from the
incremental cache.

## License

MIT — see [`LICENSE`](LICENSE).
