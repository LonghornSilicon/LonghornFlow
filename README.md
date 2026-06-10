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

## Status: M0 (skeleton & models)

This release implements the control-plane foundation — data models, the layered configuration
resolver, the flow compiler/DAG, the metadata-database schema, and the CLI surface. The **execution
plane is not wired yet**; `run` works in `--dry-run` mode (prints the resolved DAG and execution
plan). Engines, cluster execution, and metrics extraction land in M1+.

What works today:

- `lhsflow doctor` — environment preflight (Python, deps, workspace, database, discovered designs/techs)
- `lhsflow tech list` / `lhsflow tech show <name>` — PDK/technology abstraction introspection
- `lhsflow config show --design <d>` — resolve the layered config and print it + its hash (round-trip)
- `lhsflow run --design <d> --from <stage> --to <stage> --dry-run` — compile and print the stage DAG

---

## Install

```bash
pip install -e .            # from a clone (editable)
# or, once published:
# pip install longhornflow
```

Requires Python ≥ 3.10. Runtime dependencies: `pydantic`, `pyyaml`, `jinja2`.

## Quickstart

The repo ships a bundled example (`designs/example_core`) targeting the Cadence Generic PDK
(`gpdk045`).

```bash
# 1. Check your environment
lhsflow doctor

# 2. Inspect the bundled technology
lhsflow tech list
lhsflow tech show gpdk045

# 3. Resolve the layered config for the example design (round-trips to YAML + a content hash)
lhsflow config show --design example_core

# 4. Compile and print the physical-design DAG for any stage range
lhsflow run --design example_core --from synth --to detail_route --dry-run
lhsflow run --design example_core --from floorplan --to sta_signoff --dry-run
lhsflow run --design example_core --stage global_place --dry-run
```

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
longhornflow/        the platform package (core, store, cli, sdk)
flows/               flow DAG definitions (rtl2gds, _base_pnr, …)
tech/                technology/PDK abstractions (gpdk045, …)
designs/             example design(s)
profiles/            run profiles (quick, signoff, …)
site/                site/cluster config (queues, work_root, …)
PLAN.md              full architecture & roadmap
```

## License

MIT — see [`LICENSE`](LICENSE).
