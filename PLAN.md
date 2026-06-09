# LonghornFlow — Implementation Plan

**An open, production-grade physical-design platform: RTL → GDSII → tapeout, built from modular OpenROAD-style engines, driven by one CLI, with reproducible runs, dependency tracking, distributed execution, and tool/PDK abstraction.**

Status: design document (no code yet). This `PLAN.md` is the master spec the implementation tracks against.
Scope: a **general** CAD framework for physical design. It is tool-agnostic and design-agnostic — nothing in it is specific to any one chip, block, or process node.
CLI binary: **`lhsflow`**. Python package: **`longhornflow`**. Config root: **`flow.yml`**.

---

## 0. Context, motivation, and design principles

### 0.1 The problem

Physical design (RTL→GDSII) is a long pipeline of specialized engines — synthesis, floorplanning, power planning, placement, CTS, routing, optimization, extraction, signoff timing/IR/EM, DRC/LVS, ECO, tapeout. In practice teams stitch these together with ad-hoc Makefiles and per-tool Tcl scripts. That works for one block on one node, but it does not scale: there is no dependency tracking, no incremental rebuild, no checkpoint/resume, no canonical metrics, no reproducibility guarantee, and no way to swap one vendor's placer for another's without rewriting the flow.

LonghornFlow is the orchestration platform that fixes this. It treats **the flow as a portable asset and each tool as a replaceable vendor**, exactly the way OpenROAD/OpenLane treat physical design as a sequence of composable engines, and the way large industrial flows (Apple iFlow, and the internal flows at Intel/NVIDIA, plus Cadence/Synopsys reference flows) treat QoR as a first-class, dashboarded, regression-gated quantity.

### 0.2 OpenROAD-style modular engines (the core mental model)

LonghornFlow is organized the way OpenROAD is: **each physical-design component is its own engine** with a narrow, well-defined contract (consume these artifacts, produce those, emit these metrics). The orchestrator sequences engines; it never embeds tool commands. An "engine" is the unit a `ToolAdapter` (§5) implements for a given vendor.

```
                     LonghornFlow physical-design engine pipeline
   ┌──────────────────────────────────────────────────────────────────────────┐
   │  RTL → synth → floorplan → io_place → pdn → tapcell → global_place →       │
   │  resize/opt → detail_place → cts → global_route → detail_route →           │
   │  antenna_repair → fill → extract → sta_signoff → ir_drop → em →            │
   │  drc → lvs → eco* → tapeout                                                 │
   └──────────────────────────────────────────────────────────────────────────┘
   Each box = one engine. OpenROAD provides native engines (RePlAce global
   placement, OpenDP detailed placement, TritonCTS, FastRoute global route,
   TritonRoute detailed route, resizer, OpenRCX extract, OpenSTA, PSM IR-drop).
   Commercial adapters (Innovus/ICC2/PrimeTime/Tempus/Calibre) plug into the
   SAME engine slots. The flow DAG does not change when the engine changes.
```

Mapping to the canonical OpenROAD command surface (so adapter authors have a concrete reference):

| LonghornFlow engine | OpenROAD-native command(s) | Commercial equivalent (example) |
|---|---|---|
| `floorplan` | `initialize_floorplan` | `innovus: floorPlan` / `icc2: initialize_floorplan` |
| `io_place` | `place_pins` | `editPin` / `place_pins` |
| `pdn` | `pdngen` | `addStripe`/`sroute` / `create_pg_*` |
| `tapcell` | `tapcell` | `addWellTap` / `add_tap_cells` |
| `global_place` | `global_placement` (RePlAce) | `place_opt` / `place_opt_design` |
| `resize`/`opt` | `repair_design`, `repair_timing` (resizer) | `optDesign` / `place_opt -optimize` |
| `detail_place` | `detailed_placement` (OpenDP) | `refinePlace` / `legalize_placement` |
| `cts` | `clock_tree_synthesis` (TritonCTS) | `ccopt_design` / `clock_opt` |
| `global_route` | `global_route` (FastRoute) | `routeDesign -globalDetail` |
| `detail_route` | `detailed_route` (TritonRoute) | `routeDesign` / `route_auto` |
| `antenna_repair` | `repair_antennas` | native antenna fix |
| `extract` | `extract_parasitics` (OpenRCX) | `quantus` / `starrc` |
| `sta_signoff` | OpenSTA `report_checks` | `tempus` / `primetime` |
| `ir_drop` | `analyze_power_grid` (PSM) | `voltus` / `redhawk-SC` |
| `drc`/`lvs` | KLayout / Magic / Netgen | `pegasus` / `calibre` / `icv` |

### 0.3 Non-negotiable design principles

1. **Declarative flow, imperative tools.** The *what/when/order* is data (a YAML DAG). The *how* (Tcl / OpenROAD-Python / tool commands) lives in versioned recipe templates. Order is never hardcoded in Python.
2. **Everything is content-addressed and provenance-stamped.** A stage's identity = hash(inputs + config + recipe + tool-version + tech). This is what makes "incremental rebuild" and "reproducible" the *same* mechanism (§10).
3. **The artifact store is the source of truth; the database is an index.** The DB is fully rebuildable by re-scanning on-disk manifests. Nothing lives only in the DB.
4. **Tool-agnostic core, tool-specific edges.** The orchestrator runs an OpenROAD flow and an Innovus flow with the *same* command and the *same* DAG — only the adapter changes.
5. **Run from any stage to any stage.** `--from`/`--to`/`--stage`/`--resume` are the core execution model, not conveniences. Any contiguous sub-range of the pipeline is independently runnable given a valid upstream checkpoint (§10).
6. **Per-stage QoR is always extractable.** Every engine emits a canonical `MetricSet`; `lhsflow metrics --stage <stage>` returns QoR for any stage of any run, live or historical (§11).
7. **No silent nondeterminism.** Seeds, thread counts, tool versions, and host class are captured and pinned. A "PASS" that isn't reproducible is a defect.
8. **Open core, vendor plugins.** The OpenROAD/Yosys path is the default, license-free reference flow, so the platform is fully usable (and CI-able) with zero commercial licenses; commercial adapters are drop-in.

### 0.4 Glossary

- **Design** — a top-level block under implementation. Has RTL, constraints, a target tech.
- **Flow** — an ordered DAG of stages (e.g., `rtl2gds`). A design selects a flow.
- **Stage / engine** — one atomic physical-design component (`global_place`, `cts`). Maps to one or more tool invocations via a recipe.
- **Step** — an optional sub-unit inside a stage (e.g., `route.global`, `route.detail`).
- **Run** — one execution of a flow (or a sub-range) for a design at a config. Identified by a `run-id`.
- **Scenario** — an MCMM (corner × mode) view used for analysis/optimization.
- **Checkpoint** — a restorable design-state snapshot at a stage boundary (DB + DEF/Verilog/SDC/SPEF + metrics + provenance).
- **Recipe** — the templated tool script(s) implementing a stage for a given adapter.
- **Adapter** — a plugin that drives one tool (OpenROAD, Innovus, ICC2, …).
- **Workspace** — the run-area root (`$LHS_WORK`).

---

## 1. High-level architecture & component breakdown

### 1.1 System diagram

```
┌──────────────────────────────────────────────────────────────────────────────┐
│                                USER SURFACES                                   │
│   lhsflow CLI   │   Python SDK (longhornflow)   │   Web dashboard (read API)   │
└───────┬──────────────────┬───────────────────────────────┬────────────────────┘
        │                  │                               │
        ▼                  ▼                               ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                          CONTROL PLANE  (longhornflow.core)                    │
│  ┌────────────────┐  ┌────────────────┐  ┌───────────────┐  ┌───────────────┐  │
│  │ Config Resolver│  │  Flow Compiler │  │  Flow Manager │  │ Provenance &  │  │
│  │ (layered YAML, │→ │ (YAML DAG →    │→ │ (orchestrator,│  │ Incremental   │  │
│  │  Jinja, schema)│  │  validated DAG)│  │  state machine)│ │ Engine (hashes)│ │
│  └────────────────┘  └────────────────┘  └──────┬────────┘  └───────────────┘  │
│  ┌────────────────┐  ┌────────────────┐         │      ┌──────────────────┐    │
│  │ Tech/PDK Layer │  │ MCMM/Scenario  │         │      │ Metrics Collector│    │
│  │ (abstraction)  │  │ Manager        │         │      │ + Reporter (QoR) │    │
│  └────────────────┘  └────────────────┘         │      └──────────────────┘    │
└─────────────────────────────────────────────────│─────────────────────────────┘
                                                   │ dispatches StageJob
                                                   ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                       EXECUTION PLANE (longhornflow.exec)                      │
│   Executor API ──► [ LocalExecutor │ SGEExecutor │ SlurmExecutor │ LSF │ k8s ] │
│        │                                                                        │
│        ▼                                                                        │
│   Adapter Runtime ──► Engine Adapter Plugin (OpenROAD│Innovus│ICC2│Yosys│…)     │
│        │                 - renders recipe template → tool script                │
│        │                 - loads pinned tool version                            │
│        │                 - runs engine, streams logs, parses metrics, writes ckpt│
└────────┼───────────────────────────────────────────────────────────────────────┘
         ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                          DATA PLANE  (longhornflow.store)                      │
│  Artifact Store (CAS + run dirs)  │  Metadata DB (SQLite→Postgres)  │  Manifest │
│  $LHS_WORK/<design>/<stage>/<run> │  designs/runs/stages/metrics/…  │ (append)  │
│  release/ contract + checkpoints  │  index, rebuildable from disk   │           │
└──────────────────────────────────────────────────────────────────────────────┘
```

### 1.2 Component inventory

| # | Component | Package path | Responsibility |
|---|---|---|---|
| C1 | **Config Resolver** | `core.config` | Load + merge layered YAML, apply Jinja, validate against schema → frozen `ResolvedConfig` |
| C2 | **Flow Compiler** | `core.flow` | Turn flow + design into a concrete, validated stage DAG (`FlowGraph`) |
| C3 | **Flow Manager** | `core.manager` | Orchestrate: topological scheduling, state machine, retries, resume |
| C4 | **Provenance/Incremental Engine** | `core.provenance` | Compute stage fingerprints; decide stale vs cached; build run signatures |
| C5 | **Tech/PDK Layer** | `core.tech` | Abstract PDK files (LEF/LIB/QRC/tech-LEF/map/rules) behind a stable interface |
| C6 | **MCMM/Scenario Manager** | `core.mcmm` | Define corners/modes; assemble analysis views; drive multi-scenario optimization |
| C7 | **Executor API + backends** | `exec.executor` | Submit jobs to local/SGE/Slurm/LSF/k8s; track, stream, reap |
| C8 | **Adapter Runtime + plugins** | `adapters.*` | Drive a specific engine/tool: render recipe, load module, run, parse |
| C9 | **Artifact Store** | `store.artifacts` | Content-addressed storage, run dirs, release contract, checkpoints |
| C10 | **Metadata DB** | `store.db` | Index of designs/runs/stages/metrics/checkpoints |
| C11 | **Metrics Collector/Reporter** | `core.metrics` | Normalize tool metrics into a canonical schema; emit QoR reports & diffs |
| C12 | **Logging/Debug subsystem** | `core.obs` | Structured logs, per-stage log capture, debug bundles |
| C13 | **CLI** | `cli` | `lhsflow` argument surface |
| C14 | **Python SDK** | `sdk` | Programmatic API mirroring the CLI |
| C15 | **Dashboard service** | `web` | Read-only metrics/run browser over the DB + artifact store |
| C16 | **Regression harness** | `regress` | Multi-design/multi-config batch runs + golden QoR comparison |

---

## 2. Flow Manager design & orchestration strategy

### 2.1 Responsibilities

Given a *request* (design, stage range, config) the Flow Manager:

1. Asks the Flow Compiler for the validated `FlowGraph`.
2. Computes the **target set** of stages from `--from/--to/--stage/--resume`.
3. For each target, asks the Incremental Engine whether it is **cached** (fingerprint hit) or **stale**.
4. Topologically schedules stale stages in waves, respecting `max_parallel` and resource classes.
5. For each stage: builds a `StageContext`, picks the `Executor`, submits the `StageJob`, tracks state.
6. On completion: validates `StageResult`, ingests metrics, publishes checkpoint + release artifacts, writes DB rows + manifest.
7. On failure: applies the retry/abort policy, writes a `FAILED` status, surfaces a debug bundle.

### 2.2 Stage state machine

```
        ┌─────────┐  fingerprint hit          ┌──────────┐
        │ PENDING │ ───────────────────────►  │  CACHED  │
        └────┬────┘                            └──────────┘
             │ deps satisfied + stale
             ▼
        ┌─────────┐  executor accepts   ┌──────────┐  rc=0 + checks pass  ┌────────┐
        │  READY  │ ─────────────────►  │ RUNNING  │ ────────────────────►│ PASSED │
        └─────────┘                     └────┬─────┘                       └────────┘
                                             │ rc≠0 / check fail / timeout
                                             ▼
                                       ┌──────────┐  retries left   ┌─────────┐
                                       │  FAILED  │ ──────────────► │ RETRYING│──┐
                                       └────┬─────┘                 └─────────┘  │ back to RUNNING
                                            │ no retries / fatal                 │
                                            ▼  ◄─────────────────────────────────┘
                                       ┌──────────┐
                                       │ ABORTED  │   Special: SKIPPED (gated off), BLOCKED (upstream aborted)
                                       └──────────┘
```

The terminal state is also projected to an on-disk `STATUS` file (`PASSED|FAILED + UTC + rc`) per stage, so run state is greppable without the DB.

### 2.3 Orchestration strategy

- **Topological wave scheduling.** Independent DAG nodes run in parallel waves. MCMM analysis stages (per-corner STA/IR/EM) fan out as sibling nodes and join at a `merge` node.
- **Resource-class aware.** Each stage declares a `resource_class` (e.g., `place.big` = 16 threads/64 GB). The manager maps classes → executor queues.
- **Backpressure.** `max_parallel_jobs` / `max_parallel_per_design` throttle submission so a large MCMM fan-out doesn't exhaust the license pool or the farm.
- **License-aware gating.** Before submitting, the manager consults the License Broker (§7.5): a saturated feature holds the stage in `READY` (a queue wait) rather than failing.
- **Failure policy** per stage: `abort` (default for blocking PD stages), `continue` (for non-blocking analysis), `retry: {max, backoff}`. A `FAILED` blocking stage marks transitive descendants `BLOCKED`.
- **Idempotent + interruptible.** Killing `lhsflow` never corrupts state: intent is persisted before submit; orphaned jobs are reconciled on the next invocation (`lhsflow reconcile`).

### 2.4 Orchestration core (class sketch)

```python
class FlowManager:
    def __init__(self, cfg, graph, store, executor, incr, metrics): ...

    def plan(self, req: RunRequest) -> ExecutionPlan:
        """Resolve target stages from --from/--to/--stage/--resume,
        classify each as CACHED or STALE, topologically order the stale set."""

    def execute(self, plan: ExecutionPlan) -> Run:
        run = self.store.open_run(plan)
        for wave in plan.waves():
            jobs = [self._submit(s, run) for s in wave if not s.cached]
            for result in self.executor.as_completed(jobs):
                self._ingest(result, run)          # metrics, checkpoint, manifest, STATUS
                if result.failed and result.stage.policy.abort:
                    self._block_descendants(result.stage, run)
        return self.store.close_run(run)

    def _submit(self, stage, run) -> StageJob:
        ctx     = StageContext.build(stage, run, self.cfg, self.tech, self.scenarios)
        adapter = AdapterRegistry.get(stage.adapter)     # e.g. "openroad"
        recipe  = adapter.render(ctx)                    # templated script on disk
        return self.executor.submit(StageJob(ctx, recipe, adapter, stage.resource_class))
```

### 2.5 Execution-flow diagram (one stage, end to end)

```
lhsflow run --design cpu_core --stage global_place
   │
   ▼  CLI parses → RunRequest
ConfigResolver.resolve(design=cpu_core)        → ResolvedConfig (frozen)
FlowCompiler.compile(cfg)                       → FlowGraph
FlowManager.plan(req)                           → ExecutionPlan{ targets=[global_place] }
   │
   ▼  Incremental check
IncrementalEngine.fingerprint(global_place,cfg) → 0xA1B2…
  └─ upstream checkpoint (pdn/floorplan) valid? ── no ──► error: "need --from floorplan"
  └─ cache hit in store?  ── yes ──► CACHED, restore release artifacts, DONE
   │ no (stale)
   ▼
StageContext.build  ← pulls release/<d>.floorplan.def, tech LEF/LIB, MCMM views, SDC
Adapter("openroad").render(ctx) → runs/<run-id>/global_place/scripts/gp.tcl
Executor.submit(job)            → run global_placement (RePlAce), stream → logs/openroad.log
   │  engine finishes rc=0
Adapter.parse(reports)          → MetricSet{ util, hpwl, overflow, wns_est, … }
Adapter.checkpoint()            → runs/<run-id>/global_place/checkpoint/cpu_core.gp.odb(+def)
Store.publish_release()         → release/cpu_core.placed_global.def + MANIFEST append
Store.finalize()                → STATUS=PASSED; DB stage row; per-stage metrics rows
   ▼
Reporter.update()               → QoR delta vs previous run; `lhsflow metrics --stage global_place` now answerable
```

---

## 3. Data model definitions

All models are **Pydantic v2** (validation + JSON/YAML round-trip + schema export). On disk they serialize to YAML manifests; in the DB they map to tables (§8).

### 3.1 Design

```python
class Design(BaseModel):
    name: str                       # primary key, [a-z0-9_]+
    top_module: str
    rtl_sources: list[SourceSpec]   # files/globs/filelists + language + defines
    constraints: ConstraintSet      # SDC/UPF refs (§3.6)
    technology: str                 # FK → Technology.name
    flow: str                       # FK → Flow.name
    default_scenarios: list[str]
    params: dict[str, Any]          # clk period, util target, aspect ratio, …
    owners: list[str]; tags: list[str]
```

### 3.2 Flow (the DAG definition)

```python
class Flow(BaseModel):
    name: str
    stages: list[StageDef]
    edges: list[Edge]               # explicit or inferred from `needs`
    abstract: bool = False

class StageDef(BaseModel):
    name: str                       # "global_place"
    kind: StageKind                 # FLOORPLAN | PDN | GLOBAL_PLACE | CTS | ROUTE | ...
    adapter: str                    # default engine adapter; overridable
    recipe: str                     # template id
    needs: list[str]                # upstream stage names
    consumes: list[ArtifactKind]
    produces: list[ArtifactKind]
    resource_class: str
    scenarios: ScenarioSelector
    gates: list[Gate]               # require_pdk, require_license("invs"), ...
    checks: list[QoRCheck]          # pass/fail predicates on metrics
    metrics: list[MetricKey]        # the canonical QoR keys this stage MUST emit
    policy: FailurePolicy
    optional: bool = False
```

### 3.3 Run

```python
class Run(BaseModel):
    run_id: str                     # UTC "YYYYMMDD-HHMMSS-<shorthash>"
    design: str; flow: str
    config_hash: str
    range: StageRange               # from→to actually requested
    state: RunState                 # RUNNING | PASSED | FAILED | PARTIAL | ABORTED
    started_utc: datetime; ended_utc: datetime | None
    git_sha: str; flow_sha: str; host: str; user: str
    stages: list[StageInstance]
    parent_run: str | None          # for --resume lineage
    label: str | None               # human tag ("runA")
```

### 3.4 StageInstance + StageResult

```python
class StageInstance(BaseModel):
    stage: str; run_id: str
    state: StageState               # §2.2 state machine
    fingerprint: str                # §4/§10 incremental key
    cached_from: str | None
    rundir: Path
    started_utc: datetime | None; ended_utc: datetime | None; rc: int | None
    tool: ToolInvocation            # adapter, version pin, host, threads, seed
    metrics: MetricSet              # the per-stage QoR
    artifacts: list[ArtifactRef]
    checkpoint: CheckpointRef | None
    checks: list[CheckResult]
    log_refs: list[Path]
```

### 3.5 Metrics (canonical, tool-independent)

The single most valuable normalization in the system: it makes `--compare`, the dashboard, and `lhsflow metrics` tool-agnostic. Every adapter maps its native report into these keys; the core never sees vendor terms.

```python
class MetricSet(BaseModel):
    scope: MetricScope              # STAGE | SCENARIO | DESIGN
    scenario: str | None
    values: dict[MetricKey, Metric]

class Metric(BaseModel):
    key: MetricKey
    value: float | int | str
    unit: str                       # "ns","um2","mW","count","%"
    direction: Direction            # HIGHER_BETTER | LOWER_BETTER | INFORMATIONAL
    source: str                     # "openroad:report_checks" provenance
```

**Canonical metric catalog (excerpt).**

| Domain | Canonical keys |
|---|---|
| Timing | `timing.wns`, `timing.tns`, `timing.whs`, `timing.ths`, `timing.failing_endpoints`, `timing.fmax` |
| Area/util | `area.cell`, `area.total`, `area.util`, `area.instances`, `area.macro` |
| Power | `power.total`, `power.dynamic`, `power.leakage`, `power.switching` |
| Placement | `place.hpwl`, `place.density`, `place.displacement`, `place.legalized` |
| Congestion/route | `route.overflow_h`, `route.overflow_v`, `route.global_overcon`, `route.drc_count`, `route.wirelength`, `route.vias` |
| Clock | `cts.skew`, `cts.latency`, `cts.buffers`, `cts.clock_power` |
| Phys verify | `drc.violations`, `lvs.clean` (bool), `antenna.violations`, `density.min`, `density.max` |
| Signoff | `ir.static_worst`, `ir.dynamic_worst`, `em.violations`, `sta.mcmm_wns` |
| Flow health | `flow.wall_sec`, `flow.cpu_sec`, `flow.peak_rss_gb`, `flow.license_wait_sec` |

### 3.6 Constraints & MCMM (Scenario)

```python
class ConstraintSet(BaseModel):
    sdc: list[SdcRef]               # per-mode SDC
    upf: UpfRef | None              # power intent
    io: IoConstraintRef | None
    exceptions: list[TimingException]

class Corner(BaseModel):            # PVT + RC
    name: str                       # "ss_0p72_125c_cworst"
    process: str; voltage: float; temp: float
    rc_corner: str                  # "cworst" | "rcbest" | ...
    libs: list[str]; qrc_tech: str

class Mode(BaseModel):
    name: str                       # "func" | "scan" | "lowpower"
    sdc: SdcRef; active_clocks: list[str]

class Scenario(BaseModel):          # MCMM view = corner × mode + analysis
    name: str                       # "func.ss125.setup"
    corner: str; mode: str
    analysis: AnalysisType          # SETUP | HOLD | POWER | EM | IR
    weight: float = 1.0
```

### 3.7 Technology

```python
class Technology(BaseModel):
    name: str                       # "sky130hd", "asap7", "nangate45", ...
    node_nm: int; foundry: str
    pdk_root: Path                  # resolved at runtime
    tech_lef: Path; lefs: list[Path]
    liberty: dict[str, Path]        # corner-name → .lib/.db
    qrc: dict[str, Path]            # rc-corner → extraction tech
    drc_rules: Path; lvs_rules: Path
    map_file: Path; layer_map: Path
    fill_rules: Path | None; track_def: Path
    units: TechUnits
    available: bool                 # resolved by preflight (path readable / NDA-gated)
    fallback: str | None            # alternate tech if primary unreadable
```

`available` + `fallback` let the flow stay runnable on an open PDK (sky130/asap7/nangate45) while a restricted/NDA foundry PDK is unavailable, flipping to the real node by a data change with no code change.

### 3.8 Checkpoint

```python
class Checkpoint(BaseModel):
    id: str                         # "<design>.<stage>.<run-id>"
    design: str; stage: str; run_id: str
    fingerprint: str
    db_format: DbFormat             # OPENROAD_ODB | INNOVUS_ENC | ICC2_NDM | DEF_ONLY
    primary: ArtifactRef            # restorable DB (.odb/.enc/.dat)
    exchange: list[ArtifactRef]     # neutral exchange: DEF + Verilog + SDC + SPEF
    tool_version: str               # must match to restore natively
    parent: str | None
    created_utc: datetime
```

**Rule:** a checkpoint's `tool_version` is part of its identity. Native DB restore requires a matching tool family; cross-tool/cross-version handoff always uses the **neutral exchange** set (DEF + Verilog + SDC + SPEF). Checkpoints are an optimization; the neutral exchange in `release/` is the guarantee (§10.3).

### 3.9 ER overview

```
Technology 1───* Corner     Design *───1 Technology     Design *───1 Flow
Design 1───* Run            Run 1───* StageInstance      StageInstance 1───1 MetricSet
StageInstance 1───? Checkpoint   Scenario *───1 Corner, *───1 Mode
Flow 1───* StageDef         Run *───? Run (parent_run lineage)
```

---

## 4. Dependency graph design between stages

### 4.1 Two graphs, one truth

LonghornFlow distinguishes the **stage DAG** (static, from the Flow) from the **artifact DAG** (dynamic, what was actually produced/consumed). The stage DAG schedules; the artifact DAG validates and powers incremental rebuild.

**Default `rtl2gds` stage DAG (OpenROAD-style granularity):**

```
 import → lint → cdc/rdc → synth → floorplan → io_place → pdn → tapcell →
                                                                    │
        ┌───────────────────────────────────────────────────────────┘
        ▼
 global_place → resize/opt → detail_place → cts → global_route → detail_route →
                                                                    │
        ┌───────────────────────────────────────────────────────────┘
        ▼
 antenna_repair → fill → extract ──┬──────────┬───────────┬─────────────┐
                                   ▼          ▼           ▼             ▼
                              sta_signoff   ir_drop    em_analysis   drc / lvs
                                   │          │           │             │
                                   └──────────┴────┬──────┴─────────────┘
                                                   ▼
                                              eco (timing/drc) ──► (loop to detail_route)
                                                   │
                                                   ▼
                                              tapeout (gds merge, seal, fill, signoff manifest)
```

Signoff analyses are **parallel siblings** that all depend on `extract`/`fill` and feed the `eco` decision node — the natural MCMM fan-out/fan-in the manager schedules in waves.

### 4.2 Edge semantics

```python
class Edge(BaseModel):
    src: str; dst: str
    artifact: ArtifactKind          # what flows along this edge
    kind: EdgeKind                  # HARD (must complete) | SOFT (advisory metric)
    optional: bool = False          # dst can run on a fallback if src absent
```

- **HARD edge** — `dst` cannot start until `src` produced the named artifact and passed its gate (`detail_route` needs `cts`'s clock-tree netlist).
- **SOFT edge** — informational dependency for reporting/comparison, not scheduling.
- **OPTIONAL edge** — graceful degradation: `global_place` can consume a real `pdn` or a synthesized stub when PDN is deferred.

### 4.3 ECO feedback (cycles handled explicitly)

The raw flow has cycles (ECO → route → signoff → ECO). The *graph* stays acyclic by modeling ECO iterations as **versioned re-entries** (`eco.iter1`, `eco.iter2`), each a fresh node whose upstream is the prior signoff and whose downstream is an incremental route/opt. The manager caps `eco.max_iters` and exits on a convergence predicate (`timing.wns ≥ 0 AND drc.violations == 0`).

### 4.4 Graph construction & validation

```python
class FlowCompiler:
    def compile(self, cfg) -> FlowGraph:
        g = FlowGraph()
        for s in cfg.flow.stages: g.add_node(Stage.from_def(s, cfg))
        for s in cfg.flow.stages:
            for need in s.needs: g.add_edge(need, s.name, self._infer_artifact(need, s))
        g.validate()   # cycles (non-ECO), missing producer for a consumes[],
                       # unsatisfiable tech/PDK gate, undefined adapter,
                       # scenario referencing unknown corner/mode → all fail-fast
        return g
```

Validation is **fail-fast at compile time**, before any tool launches: a `consumes:[MAPPED_NETLIST]` with no upstream `produces:[MAPPED_NETLIST]` is a compile error, not a 40-minute tool crash.

---

## 5. Plugin architecture (engine/tool adapters)

### 5.1 The adapter contract

Every tool integration is a plugin implementing `ToolAdapter`, discovered via Python entry points (`longhornflow.adapters`). An adapter implements one or more **engines** (PD components) for a vendor.

```python
class ToolAdapter(ABC):
    name: str                          # "openroad"
    tool_family: ToolFamily            # PNR | SYNTH | STA | SIM | PV | EXTRACT | POWER
    supported_stages: set[StageKind]
    db_format: DbFormat

    @abstractmethod
    def capabilities(self) -> AdapterCaps: ...      # stages/MCMM/eco supported; compile-time gating
    @abstractmethod
    def module_spec(self, tech) -> ModuleSpec: ...  # pinned tool version(s)
    @abstractmethod
    def render(self, ctx) -> RenderedRecipe: ...    # Jinja render → concrete script in run dir
    @abstractmethod
    def command(self, ctx, recipe) -> list[str]: ...# argv to launch the engine
    @abstractmethod
    def parse_metrics(self, rundir) -> MetricSet: ...# vendor reports → canonical MetricSet (powers QoR)
    @abstractmethod
    def make_checkpoint(self, rundir) -> Checkpoint: ...
    @abstractmethod
    def restore_checkpoint(self, ckpt, rundir) -> None: ...
    def preflight(self, ctx) -> PreflightReport: ...# load-then-test tool availability, license, PDK
```

### 5.2 Recipe templates

Recipes are **Jinja2 templates rendering native tool script** (Tcl for Innovus/ICC2/PrimeTime/OpenROAD-Tcl, Python for OpenROAD-Python). They live in `recipes/<adapter>/<stage>.<ext>.j2`, are versioned, and receive a sandboxed context. The template owns the tool commands; the adapter owns invocation + parsing.

```tcl
{# recipes/openroad/global_place.tcl.j2 #}
read_db {{ ckpt.pdn.primary }}
global_placement -density {{ ctx.params.util_target | default(0.7) }} \
                 -routability_driven -timing_driven
estimate_parasitics -placement
report_worst_slack > reports/timing.rpt
report_design_area > reports/area.rpt
write_db {{ ctx.checkpoint_dir }}/{{ design }}.gp.odb
```

### 5.3 Adapter / engine matrix (initial targets)

| Adapter | Family | Engines covered | Checkpoint fmt | Priority |
|---|---|---|---|---|
| `openroad` | PNR | floorplan, io_place, pdn, tapcell, global_place, resize/opt, detail_place, cts, global_route, detail_route, antenna, fill, extract(OpenRCX), ir_drop(PSM) | ODB | **P0 (reference flow)** |
| `opensta` | STA | sta_signoff | — | **P0** |
| `yosys` | SYNTH | synth | Verilog | **P0** |
| `klayout`/`magic`/`netgen` | PV | drc, lvs, fill, gds-merge | GDS | **P0** |
| `openlane2` | META | full rtl2gds wrap (import existing) | mixed | P1 |
| `genus` | SYNTH | synth | DDC/Verilog | P1 |
| `innovus` | PNR | floorplan→route, opt, eco | `.enc` | P1 |
| `tempus` | STA | sta_signoff, eco-sta | — | P2 |
| `voltus` | POWER | ir_drop, em, power | — | P2 |
| `quantus` | EXTRACT | extraction (SPEF) | SPEF | P2 |
| `pegasus` | PV | drc, lvs, fill | — | P2 |
| `dc` | SYNTH | synth | DDC | P2 |
| `icc2` | PNR | floorplan→route | NDM | P2 |
| `primetime` | STA | sta_signoff | — | P2 |
| `starrc` | EXTRACT | extraction | SPEF | P2 |
| `calibre` | PV | drc, lvs | — | P2 |
| `spyglass`/`vc_lp` | LINT/CDC | lint, cdc/rdc | — | P2 |
| `xcelium`/`verilator` | SIM | gate-sim, eco verify | — | P3 |

**P0 = a complete, license-free OpenROAD/Yosys/KLayout reference flow.** The platform is demonstrably useful with P0 alone; every commercial tool is drop-in into the same engine slots.

### 5.4 Adapter selection

Adapter for a stage is resolved by precedence: **CLI `--adapter` > design config > flow StageDef default > tech default**. One design can run `synth` on `yosys` and another on `genus`, or swap `openroad` detail-route for `innovus`, with no flow change.

### 5.5 Cross-tool exchange (the interoperability spine)

When adjacent stages use different vendors (e.g., `yosys` synth → `innovus` PNR, or `openroad` route → `calibre` DRC), handoff goes through **neutral exchange artifacts** in `release/`: Verilog netlist, DEF, SDC, SPEF, LEF, GDS, UPF. Native DB checkpoints (`.odb`/`.enc`/`.ndm`) are only used for *same-tool* resume.

---

## 6. Configuration system & inheritance model

### 6.1 Format & layering

**YAML** is the authoring format (diffable, comments, anchors). TOML/JSON accepted for machine-generated overlays. Config is resolved by **deep-merging an ordered layer stack**, Jinja-templating, then schema-validating into a frozen `ResolvedConfig`.

**Layer precedence (low → high):**

```
1. platform defaults     longhornflow/defaults/*.yml
2. site config           $LHS_SITE/site.yml          (cluster queues, module pins, work_root, lic server)
3. technology config     tech/<tech>/tech.yml         (PDK abstraction)
4. flow config           flows/<flow>.yml             (stage DAG)
5. design config         designs/<design>/design.yml  (RTL, constraints, params)
6. run profile           profiles/<profile>.yml       ("quick","signoff","eco")
7. CLI overrides         --set place.cong_effort=high (highest)
```

### 6.2 Inheritance & composition

```yaml
# flows/rtl2gds.yml
extends: flows/_base_pnr.yml
stages:
  global_place:
    adapter: openroad
    recipe: openroad/global_place.tcl.j2
    needs: [pdn]
    resource_class: place.big
    metrics: [place.hpwl, place.density, area.util, timing.wns]   # required QoR keys
    checks:
      - {metric: place.density, op: "<=", value: 0.95, severity: error}
    scenarios: {select: setup_corners}
```

```yaml
# designs/cpu_core/design.yml
extends: designs/_template.yml
name: cpu_core
top_module: cpu_core
technology: sky130hd
flow: rtl2gds
rtl_sources: [{glob: "rtl/**/*.sv", lang: systemverilog, defines: [SYNTHESIS]}]
params: {clk_period_ns: 5.0, util_target: 0.65}
constraints:
  sdc: [{file: constraints/func.sdc, mode: func}]
default_scenarios: [func.tt.setup, func.ff.hold]
```

**Merge rules:** dicts deep-merge; lists replace by default but support `+` (append) and keyed-merge (`!merge key=name`) for stage lists. `extends` chains; intra-file anchors allowed; cross-file reuse via `extends`/`include`.

### 6.3 Validation & determinism

- Unknown keys → error (no silent typos), with `--allow-unknown` escape hatch.
- The fully-resolved, post-Jinja config is serialized into the run dir (`runs/<run-id>/resolved-config.yml`); its hash is the `config_hash` in provenance.
- **No environment leakage:** the Jinja context is an explicit allowlist (paths, params, scenarios). `os.environ` is not exposed except via declared `env_passthrough` keys.

---

## 7. Distributed execution & cluster scheduling

### 7.1 Executor abstraction

```python
class Executor(ABC):
    def submit(self, job: StageJob) -> JobHandle: ...
    def poll(self, h) -> JobState: ...
    def stream_logs(self, h) -> Iterator[str]: ...
    def cancel(self, h) -> None: ...
    def as_completed(self, jobs) -> Iterator[JobResult]: ...
    def reconcile(self, run) -> list[JobResult]: ...   # recover orphans
```

Backends: `LocalExecutor` (subprocess; dev/laptop + OpenROAD), `SGEExecutor`, `SlurmExecutor`, `LSFExecutor`, `K8sExecutor` (containerized open tools). The core never knows which is active.

### 7.2 Shared-cluster realities (handled generically)

Shared EDA clusters commonly: (a) install tools on compute nodes via an automount that only resolves after the tool's module is loaded; (b) use a login shell whose `module` function does not propagate into batch subshells; (c) provide only NFS-home as reliable cross-node writable space; (d) meter licenses by feature with scarce counts; (e) have heterogeneous nodes where some lack a given tool. The `SGEExecutor`/`SlurmExecutor` wrapper script handles all of these:

```python
class SGEExecutor(Executor):
    def submit(self, job) -> JobHandle:
        slots = self._slots_for(job.resource_class)        # place.big → -pe smp 16
        qsub = ["qsub", "-q", self.queue, "-pe", "smp", str(slots), "-V",
                "-N", f"lhs-{job.design}-{job.stage}",
                "-o", str(job.rundir/"sched.out"), "-e", str(job.rundir/"sched.err"),
                "-l", f"h_vmem={self._mem(job)}G",
                self._wrapper(job)]                         # see below
        return JobHandle(self._qsub(qsub))
```

The `_wrapper` script: re-bootstraps `module` in the batch shell (`source $MODULESHOME/init/bash`), does a **load-then-test** availability check (`module load <pin>` → `command -v <binary>`) to trigger the automount before launch, falls back to a different node when a node lacks the tool, and falls back `work_root → /tmp/$USER` when NFS-home is unwritable.

### 7.3 Resource classes → queue mapping

| Resource class | Threads | Mem | Typical stages |
|---|---|---|---|
| `report.small` | 1 | 4 G | report, metrics, diff |
| `synth.med` | 8 | 32 G | synth, lint, cdc |
| `place.big` | 16 | 64 G | global_place, detail_place, cts, route, opt |
| `signoff.big` | 16 | 96 G | sta, ir, em, drc, lvs |
| `pv.huge` | 32 | 256 G | full-chip DRC/LVS, GDS merge |

### 7.4 Parallelism model

- **Inter-stage:** wave scheduling (independent DAG nodes in parallel).
- **MCMM fan-out:** N scenarios → N parallel signoff jobs → join (dominant farm load).
- **Regression fan-out:** M designs × K configs → M·K independent runs (§16).
- **Intra-stage:** tool multithreading matched to the SGE slot count, so requested slots and tool threads agree (a common silent inefficiency in hand-rolled flows).

### 7.5 License Broker

```python
class LicenseBroker:
    def acquire(self, feature, qty, timeout_s) -> LicenseLease: ...
    def status(self) -> dict[str, FeatureStat]:   # parses `lmstat -a -c $LIC_FILE`
```

Holds stages in `READY` (queue wait) when a feature is saturated, instead of failing — turning license contention from a crash into backpressure.

### 7.6 Containerization (open-tool path)

OpenROAD/Yosys/KLayout/Magic/Netgen run in pinned OCI images (`K8sExecutor` or local Docker/Apptainer). Commercial tools run via cluster executors against site installs. The platform treats both uniformly behind `Executor`.

---

## 8. Artifact management & database schema

### 8.1 Storage layout

```
$LHS_WORK/                                  (run-area root; outside any git mirror)
└── <design>/                               cpu_core/
    ├── <stage>/                            global_place/
    │   ├── <run-id>/                       20260609-141233-a1b2c3/
    │   │   ├── scripts/gp.tcl              rendered recipe (provenance)
    │   │   ├── resolved-config.yml         frozen config (provenance)
    │   │   ├── logs/openroad.log, sched.out
    │   │   ├── reports/*.rpt               native reports
    │   │   ├── metrics.json                canonical MetricSet (per-stage QoR)
    │   │   ├── checkpoint/cpu_core.gp.odb(+def,v,sdc,spef)
    │   │   ├── MANIFEST                     this run's artifact provenance (append)
    │   │   └── STATUS                       PASSED|FAILED + UTC + rc
    │   ├── latest -> <run-id>              newest run symlink
    │   └── best   -> <run-id>              best-QoR run symlink
    ├── release/                            cross-stage handoff contract
    │   ├── cpu_core.mapped.v               synth → place
    │   ├── cpu_core.placed.def             place → cts
    │   ├── cpu_core.routed.{def,v,spef,gds}
    │   ├── cpu_core.signoff.sdc
    │   └── MANIFEST                        UTC, tool, run-id, git-sha, fingerprint per artifact
    └── cas/                                content-addressed blob store (dedup)
        └── sha256/ab/cd/<hash>             immutable; run dirs/release symlink into here
```

**Content-addressed store (CAS):** large artifacts (GDS, DEF, `.lib`) are stored once by content hash and referenced by symlink/hardlink from run dirs and `release/`, making parametric sweeps and ECO iterations cheap.

### 8.2 Metadata DB schema (SQLite dev → Postgres team)

The DB is an **index over the manifests**, rebuildable via `lhsflow reindex`.

```sql
CREATE TABLE design (name TEXT PRIMARY KEY, top_module TEXT, technology TEXT,
  flow TEXT, created_utc TEXT, owners TEXT, tags TEXT);

CREATE TABLE technology (name TEXT PRIMARY KEY, node_nm INT, foundry TEXT,
  pdk_root TEXT, available INT, fallback TEXT, meta JSON);

CREATE TABLE run (run_id TEXT PRIMARY KEY, design TEXT REFERENCES design(name),
  flow TEXT, config_hash TEXT, range_from TEXT, range_to TEXT, state TEXT,
  started_utc TEXT, ended_utc TEXT, git_sha TEXT, flow_sha TEXT, host TEXT,
  user TEXT, parent_run TEXT REFERENCES run(run_id), label TEXT);

CREATE TABLE stage_instance (id INTEGER PRIMARY KEY, run_id TEXT REFERENCES run(run_id),
  stage TEXT, kind TEXT, state TEXT, fingerprint TEXT, cached_from TEXT, rundir TEXT,
  started_utc TEXT, ended_utc TEXT, rc INT, adapter TEXT, tool_version TEXT,
  host TEXT, threads INT, seed INT, wall_sec REAL, cpu_sec REAL,
  peak_rss_gb REAL, license_wait_sec REAL, UNIQUE(run_id, stage));

CREATE TABLE metric (id INTEGER PRIMARY KEY, stage_id INT REFERENCES stage_instance(id),
  scenario TEXT, key TEXT, value REAL, value_str TEXT, unit TEXT, direction TEXT, source TEXT);
CREATE INDEX idx_metric_lookup ON metric(stage_id, scenario, key);

CREATE TABLE artifact (id INTEGER PRIMARY KEY, stage_id INT REFERENCES stage_instance(id),
  kind TEXT, path TEXT, sha256 TEXT, bytes INT, role TEXT);   -- native|exchange|release
CREATE INDEX idx_artifact_hash ON artifact(sha256);

CREATE TABLE checkpoint (id TEXT PRIMARY KEY, design TEXT, stage TEXT, run_id TEXT,
  fingerprint TEXT, db_format TEXT, primary_sha TEXT, tool_version TEXT,
  parent TEXT REFERENCES checkpoint(id), created_utc TEXT);

CREATE TABLE check_result (id INTEGER PRIMARY KEY, stage_id INT, name TEXT,
  metric_key TEXT, op TEXT, threshold REAL, actual REAL, severity TEXT, passed INT);

CREATE TABLE fingerprint_cache (fingerprint TEXT PRIMARY KEY, stage TEXT, design TEXT,
  run_id TEXT, checkpoint_id TEXT, created_utc TEXT);
```

### 8.3 Manifest format (on disk, authoritative)

```yaml
# release/MANIFEST  (append-only; one record per published artifact)
- artifact: cpu_core.routed.gds
  kind: GDS
  sha256: 9f86d0818...
  produced_by: {stage: detail_route, run_id: 20260609-141233-a1b2c3}
  tool: {adapter: openroad, version: openroad-2.0_14820}
  git_sha: e924bbc
  fingerprint: 0xA1B2C3D4
  utc: 2026-06-09T14:55:01Z
```

---

## 9. Logging, debugging & reproducibility strategy

### 9.1 Three log planes

| Plane | Location | Format | Consumer |
|---|---|---|---|
| **Structured event log** | DB + `runs/<run-id>/events.jsonl` | JSONL | dashboard, `lhsflow trace`, postmortem |
| **Tool-native log** | `runs/<run-id>/<stage>/logs/<tool>.log` | vendor text | engineers, `--report`, adapter parsers |
| **Flat cross-run log** | `$LHS_LOGS/<tool>.<design>.<stage>.<utc>.log` | line-tail | `tail -f` across all runs |

### 9.2 Reproducibility: the provenance bundle

```python
class Provenance(BaseModel):
    fingerprint: str
    inputs: dict[ArtifactKind, str]   # consumed artifact → sha256
    config_hash: str; recipe_hash: str
    tool: ToolInvocation              # adapter + exact version pin + binary path
    env: dict[str, str]               # allowlisted env (THREADS, SEED, LM paths)
    seed: int                         # RNG seed pinned (placement/CTS determinism)
    host_class: str; flow_sha: str; design_git_sha: str
    started_utc: datetime; wall_sec: float
```

**Guarantee:** `lhsflow reproduce <run-id> --stage detail_route` re-renders the recipe from captured config+template, re-pins the exact tool version, re-seeds, and re-runs. An output-hash mismatch is a *reported defect* (`reproduce` exits nonzero with a diff), making nondeterminism visible.

### 9.3 Debug bundles

On any `FAILED` stage, the platform auto-assembles `runs/<run-id>/<stage>/debug-bundle.tgz`: rendered recipe, tool-log tail, scheduler out/err, resolved config, env snapshot, last-checkpoint pointer, parsed partial metrics. One artifact to attach to a ticket.

### 9.4 `lhsflow doctor` (preflight)

Autofs-aware tool availability (`module load` then `command -v`), node-class detection (login vs compute), `$DISPLAY`/X11 check, license `lmstat` probe, PDK readability, work-area writability fallback detection, DB connectivity. Runs automatically before any flow and on demand.

---

## 10. Incremental flow & restart mechanisms

### 10.1 The fingerprint (one mechanism, two features)

Incremental rebuild and reproducibility are the same hash:

```
fingerprint(stage) = H(
    H(consumed_artifacts)        # upstream outputs' content hashes
  ⊕ config_hash(stage subtree)   # only the config keys this stage reads
  ⊕ recipe_hash                  # rendered template
  ⊕ tool_version_pin
  ⊕ tech_fingerprint             # PDK file hashes for views this stage uses
  ⊕ scenario_set_hash )
```

**Cache decision:** a PASSED `fingerprint_cache` entry with a valid on-disk checkpoint → `CACHED` (restore `release/` artifacts, skip execution). Else → `STALE` (run). This is build-system rigor for silicon: change the clock period → only timing-affected stages rerun; edit an unrelated comment → nothing reruns.

### 10.2 Restart verbs (run from any stage to any stage)

| Verb | Semantics |
|---|---|
| `--from <stage>` | start at `<stage>` (requires a valid upstream checkpoint); run forward |
| `--to <stage>` | stop after `<stage>` |
| `--stage <stage>` | run exactly one stage |
| `--resume <stage>` | restart an interrupted run from the last good checkpoint at/before `<stage>` |
| `--rerun-from <stage>` | force re-execution from `<stage>` even if cached (invalidate downstream) |
| `--checkpoint <stage>` | run forward and *force* a checkpoint write at `<stage>` |

Any contiguous range works: `--from floorplan --to cts`, `--from cts --to detail_route`, `--from extract --to signoff`, etc.

### 10.3 Restart resolution algorithm

```
lhsflow run --design cpu_core --resume detail_route
  1. Load the latest (or --run) Run for cpu_core.
  2. Walk the DAG backward from detail_route to the nearest PASSED stage with a valid checkpoint.
     valid = file exists AND tool_version family matches AND its fingerprint still equals
             the recomputed upstream fingerprint.
  3. Nearest valid checkpoint = global_route → restore it, schedule detail_route→(targets).
  4. If no valid NATIVE checkpoint (tool family drifted) → fall back to neutral exchange
     (DEF+v+SDC+SPEF from release/) and re-init the tool DB from those.
  5. If neither → error with the minimal --from the user must supply.
```

Step 4 is the key robustness property: a checkpoint that can't be restored natively still resumes via the tool-neutral `release/` artifacts. **Checkpoints are an optimization; the release contract is the guarantee.**

### 10.4 ECO incremental

ECO stages consume a *signoff delta* (failing paths / DRC markers) + the prior routed checkpoint, then run an incremental place/route. The fingerprint includes the ECO change-list hash, so re-running the same violations is cached, and a new violation set triggers exactly one more ECO iteration (§4.3).

---

## 11. Metrics extraction, QoR & dashboard architecture

This is a first-class subsystem: **every stage emits QoR, and there is always a command to extract it.**

### 11.1 Per-stage metrics extraction (the `metrics` command)

Each engine's adapter `parse_metrics()` writes a canonical `MetricSet` to `runs/<run-id>/<stage>/metrics.json` and to the DB at stage finalize. QoR is then queryable for **any stage of any run**:

```bash
# QoR for a single stage of the latest run
lhsflow metrics --design cpu_core --stage global_place
#   place.hpwl=1.83e6 um   place.density=0.71   area.util=0.69   timing.wns=-0.04 ns

# Machine-readable, for CI / scripting
lhsflow metrics --design cpu_core --stage route --json
lhsflow metrics --design cpu_core --stage cts --keys cts.skew,cts.latency,cts.buffers

# A specific historical run, and across all stages of a run
lhsflow metrics --design cpu_core --stage sta_signoff --run 20260609-141233-a1b2c3
lhsflow metrics --design cpu_core --all-stages            # full QoR table, stage × metric

# Per-scenario (MCMM) QoR
lhsflow metrics --design cpu_core --stage sta_signoff --scenario func.ss125.setup
```

Resolution: the command reads `metrics.json` from the run dir (fast path) and falls back to the DB (historical / cross-run). If a stage hasn't run, it reports `not-run` rather than guessing. Adapters are *required* to populate the `metrics:` keys a StageDef declares (§3.2); a missing required key fails the stage's QoR check, so QoR coverage is enforced, not optional.

### 11.2 Per-stage canonical QoR catalog

| Stage | Required QoR keys |
|---|---|
| `synth` | `area.cell`, `area.instances`, `timing.wns` (estimated), `power.total` (est) |
| `floorplan` | `area.total`, `area.util`, `area.macro` |
| `pdn` | `ir.static_worst` (estimate), `density.min` |
| `global_place` | `place.hpwl`, `place.density`, `area.util`, `timing.wns` |
| `detail_place` | `place.displacement`, `place.legalized`, `timing.wns` |
| `cts` | `cts.skew`, `cts.latency`, `cts.buffers`, `cts.clock_power`, `timing.wns`, `timing.whs` |
| `global_route` | `route.overflow_h`, `route.overflow_v`, `route.wirelength` |
| `detail_route` | `route.drc_count`, `route.wirelength`, `route.vias`, `timing.wns` |
| `extract` | `route.wirelength`, parasitic summary |
| `sta_signoff` | `timing.wns`, `timing.tns`, `timing.whs`, `timing.failing_endpoints`, `sta.mcmm_wns` |
| `ir_drop` | `ir.static_worst`, `ir.dynamic_worst` |
| `em_analysis` | `em.violations` |
| `drc` | `drc.violations` |
| `lvs` | `lvs.clean` |
| `tapeout` | aggregate signoff manifest (all of the above, gated) |

### 11.3 Reporting & comparison

```bash
lhsflow report  --design cpu_core --stage cts --kind timing      # rendered timing report
lhsflow report  --design cpu_core --all --html                   # full self-contained QoR report
lhsflow compare --design cpu_core runA runB                      # metric diff with deltas + significance
lhsflow compare --design cpu_core runA runB --stage detail_route --metrics timing.wns,route.drc_count
```

`compare` shows per-stage, per-metric deltas with direction-aware coloring (improvement vs regression).

### 11.4 Dashboard (read-only over the same DB)

```
Browser SPA (React/Svelte)  ──REST/GraphQL──►  Dashboard service (FastAPI)
   Run browser │ QoR trend │ MCMM heatmap │ stage timeline │ compare view
                                              │
                                  Metadata DB (read replica) + artifact store (logs)
```

Strictly read-only over the DB the control plane writes — metrics are live the instant a stage finalizes. Air-gapped fallback: `lhsflow report --html` renders a static self-contained report needing no service. Views: run browser, QoR trend (per-commit `timing.wns`/`area.util`/`power.total`), MCMM heatmap (scenarios × metrics, red/green by check), stage Gantt (wall_sec), compare, flow-health (license-wait, farm utilization, cache-hit rate).

---

## 12. API design (CLI + Python SDK)

### 12.1 CLI grammar

```
lhsflow [GLOBAL] <command> [ARGS]
GLOBAL: --workspace PATH  --site FILE  --profile NAME  --run RUN_ID
        --set k=v (repeatable)  --adapter name  --dry-run  --json  -v/-q

Flow-range form (run from any stage to any stage):
  lhsflow --design cpu_core --from synthesis --to route
  lhsflow --design cpu_core --from floorplan --to signoff
  lhsflow --design cpu_core --from cts --to detail_route
  lhsflow --design cpu_core --stage global_place
  lhsflow --design cpu_core --resume route
  lhsflow --design cpu_core --checkpoint cts
  lhsflow --design cpu_core --report timing
  lhsflow --design cpu_core --metrics --stage cts          # extract per-stage QoR
  lhsflow --design cpu_core --compare runA runB
  lhsflow --design cpu_core --src rtl/ --dest runs/

Sub-command form (equivalent, scriptable):
  lhsflow run     --design D --from <stage> --to <stage> [--scenarios setup]
  lhsflow import  --design D --src rtl/ --top D --tech sky130hd
  lhsflow stage   --design D <stage>
  lhsflow resume  --design D <stage>
  lhsflow metrics --design D --stage <stage> [--json] [--keys k1,k2] [--all-stages] [--run ID] [--scenario S]
  lhsflow report  --design D --kind timing|area|power|drc|all [--stage S] [--run ID] [--html]
  lhsflow compare --design D runA runB [--stage S] [--metrics ...]
  lhsflow list    runs|designs|checkpoints [--design D]
  lhsflow show    run RUN_ID | stage RUN_ID:global_place | checkpoint ID
  lhsflow clean   --design D [--stage S] [--keep-latest N]
  lhsflow doctor  [--adapter openroad]
  lhsflow reconcile | reindex
  lhsflow reproduce RUN_ID --stage detail_route
  lhsflow tech    list|show sky130hd|check
  lhsflow regress --suite nightly
```

The flag form (`--from/--to/--stage/--resume/--checkpoint/--report/--metrics/--compare/--src`) is sugar over the sub-commands; both resolve to the same `RunRequest`.

### 12.2 Exit codes (CI-friendly)

`0` success / all checks pass · `1` flow error (tool rc≠0) · `2` QoR check failure (e.g. WNS<0, DRC>0) · `3` config/compile error · `4` preflight/environment failure · `5` license unavailable (after timeout) · `6` reproduce mismatch.

### 12.3 Python SDK (mirrors the CLI, returns objects)

```python
from longhornflow import Project, RunRequest

proj   = Project.open(workspace="~/work", site="site.yml")
design = proj.design("cpu_core")

# Run any stage range
run = design.run(RunRequest(from_="floorplan", to="detail_route",
                            scenarios=["func.tt.setup"],
                            overrides={"global_place.density": 0.7}))

# Per-stage QoR extraction
print(run.metrics("cts"))                       # MetricSet for one stage
print(run.metric("detail_route", "timing.wns")) # one canonical key
qor = design.metrics(stage="sta_signoff", scenario="func.ss125.setup")

# Resume / single stage
design.resume("detail_route")
design.stage("global_place")

# Compare + report
design.compare("runA", "runB", metrics=["timing.wns","route.drc_count"]).to_html("cmp.html")

# Programmatic sweep (DSE / regression)
for util in (0.65, 0.70, 0.75):
    design.run(RunRequest(from_="floorplan", to="detail_route",
                          overrides={"floorplan.util_target": util}, label=f"util_{util}"))
```

The CLI is a thin shim over the SDK; everything the CLI does is reachable programmatically.

---

## 13. Example repository structure

```
LonghornFlow/
├── PLAN.md
├── README.md
├── pyproject.toml                   packaging; entry_points for adapters
├── longhornflow/
│   ├── core/
│   │   ├── config.py  flow.py  manager.py  provenance.py
│   │   ├── tech.py  mcmm.py  metrics.py  obs.py  models.py
│   ├── exec/
│   │   ├── executor.py  local.py  sge.py  slurm.py  lsf.py  k8s.py  license.py
│   ├── store/
│   │   ├── artifacts.py  db.py  manifest.py
│   ├── adapters/
│   │   ├── base.py
│   │   ├── openroad.py  opensta.py  yosys.py  klayout.py  magic.py  netgen.py
│   │   ├── openlane2.py  genus.py  innovus.py  tempus.py  voltus.py  quantus.py
│   │   ├── pegasus.py  dc.py  icc2.py  primetime.py  starrc.py  calibre.py
│   ├── cli/__main__.py
│   ├── sdk/__init__.py
│   ├── web/
│   └── regress/
├── recipes/
│   ├── openroad/{floorplan,io_place,pdn,tapcell,global_place,resize,detail_place,
│   │             cts,global_route,detail_route,antenna,fill,extract,ir_drop}.tcl.j2
│   ├── opensta/sta.tcl.j2   yosys/synth.ys.j2   klayout/{drc,lvs}.j2
│   ├── innovus/{floorplan,powerplan,place,cts,route,opt,eco}.tcl.j2
│   └── tempus/sta.tcl.j2  pegasus/{drc,lvs}.rsf.j2  ...
├── flows/
│   ├── _base_pnr.yml  rtl2gds.yml  synth_only.yml  signoff_only.yml  eco.yml
├── tech/
│   ├── sky130hd/tech.yml   asap7/tech.yml   nangate45/tech.yml
├── profiles/
│   ├── quick.yml  signoff.yml  eco.yml  regression.yml
├── site/
│   ├── cluster.yml          (SGE/Slurm queue, module pins, work_root, lic server)
│   └── local.yml            (laptop / OpenROAD defaults)
├── designs/
│   ├── _template.yml
│   └── cpu_core/{design.yml, rtl/, constraints/}
├── tests/
│   ├── unit/  integration/  golden/
└── docs/
    ├── architecture.md  adapter-guide.md  recipe-guide.md  cluster-ops.md
```

---

## 14. Implementation roadmap & milestones

| Milestone | Scope | Exit criterion |
|---|---|---|
| **M0 — Skeleton & models** (wks 1–3) | `pyproject`, Pydantic models (§3), config resolver (§6), DB schema (§8) + migrations, CLI arg surface (no exec) | `lhsflow doctor` + `lhsflow tech show` work; config round-trips; `--dry-run` prints the resolved DAG |
| **M1 — Local OpenROAD rtl2gds** (wks 4–9) | `LocalExecutor`, `yosys`+`openroad`+`opensta`+`klayout` adapters, recipes for the full PD engine pipeline, artifact store + CAS + release contract, fingerprint/incremental engine, **per-stage `metrics`** | `lhsflow run --design <open-design> --from synth --to detail_route` produces GDS on sky130 locally; `--resume`/`--stage`/incremental cache all work; `lhsflow metrics --stage <any>` returns QoR |
| **M2 — Cluster executor + signoff** (wks 10–16) | `SGEExecutor`/`SlurmExecutor` (wrapper, load-then-test, node fallback), License Broker, signoff stages (sta/ir/em via OpenSTA/PSM), QoR checks → exit codes | full `--from floorplan --to signoff` on a cluster; MCMM-light; check-fail → exit 2 |
| **M3 — MCMM + commercial P1** (wks 17–23) | MCMM scenario manager + fan-out/join, `genus`/`innovus` adapters, neutral-exchange handoff, dashboard service + compare/heatmap | MCMM signoff fan-out; yosys→innovus via DEF; dashboard live; `compare runA runB` |
| **M4 — ECO + reproducibility** (wks 24–29) | ECO iteration nodes + convergence, `reproduce`, debug bundles, `reconcile`/`reindex` | ECO loop converges WNS≥0 on a seeded case; `reproduce` bit-stable |
| **M5 — Regression + tapeout** (wks 30–35) | Regression harness (multi-design×config), golden QoR gating in CI, tapeout stage (GDS merge/seal/fill, signoff manifest), Postgres backend | nightly regression green; tapeout manifest produced for a test design |
| **M6 — Second commercial family + hardening** (wks 36–43) | Synopsys path (`dc`/`icc2`/`primetime`/`starrc`), `calibre`, k8s executor, perf/scale, docs | the *same* `rtl2gds` flow runs end-to-end on a Synopsys stack with only `--adapter`/config change |

---

## 15. Comparison vs Apple iFlow & modern industrial EDA infrastructures

| Capability | Apple iFlow / hyperscaler internal | Cadence (iSpatial/vManager) | OpenLane 2 / OpenROAD-flow | **LonghornFlow** |
|---|---|---|---|---|
| Tool-agnostic flow abstraction | ✅ (flow = asset, tool = vendor) | ⚠️ Cadence-centric | ⚠️ OpenROAD-centric | ✅ adapter plugins; P0 = open + commercial |
| Modular per-component PD engines | ✅ | ✅ (within tool) | ✅ (OpenROAD apps) | ✅ §0.2 engine model |
| Declarative DAG + dependency tracking | ✅ | ✅ (within tool) | ✅ (step graph) | ✅ §4 |
| Incremental / content-hash caching | ✅ (build-system grade) | ⚠️ session-based | ⚠️ partial | ✅ §10 fingerprint = repro key |
| Run any-stage-to-any-stage | ✅ | ✅ | ⚠️ partial | ✅ §10 restart verbs |
| Per-stage QoR extraction command | ✅ (internal) | ✅ (reports) | ⚠️ JSON metrics, ad-hoc | ✅ §11 `lhsflow metrics --stage` |
| MCMM first-class | ✅ | ✅ (native MMMC) | ⚠️ limited | ✅ §3.6/§6 |
| Distributed/cluster native | ✅ | ✅ (JobScheduler) | ⚠️ local-first | ✅ §7 SGE/Slurm/LSF/k8s |
| Reproducibility guarantee + provenance | ✅ | ⚠️ | ⚠️ (Nix helps) | ✅ §9 provenance + `reproduce` |
| Metrics DB + dashboard + trend | ✅ | ✅ (vManager) | ⚠️ CSV/reports | ✅ §11 live DB-backed |
| Regression/benchmark infra | ✅ | ✅ | ⚠️ smoke tests | ✅ §16 / M5 |
| Open / license-free dev path | ❌ | ❌ | ✅ | ✅ P0 OpenROAD path |
| Cost: build vs buy | internal eng investment | $$$ licenses | free | open core + plugins |

**What we borrow from iFlow:** flow-as-asset; build-system rigor (content-hash incrementalism where the fingerprint *and* the reproducibility key are the same object); a single pane of QoR every run writes to; farm-native execution + license brokering + MCMM fan-out from day one.

**Where we differ:** open core (a complete OpenROAD/Yosys/KLayout reference flow so the platform is usable and CI-able with zero commercial licenses); explicit handling of constrained shared clusters (automount tools, scarce license features, NFS-home-only, NDA-gated PDKs); v1 targets single-block → small-SoC, not hierarchical multi-partition SoC assembly (a v2 extension).

---

## 16. Gaps in typical ad-hoc / script-driven flows, and how LonghornFlow closes them

Most teams start with per-tool Tcl + a Makefile (or a thin launcher layer that just loads modules and runs one tool per target). That baseline is correct but thin. The gaps and their resolution:

| # | Capability | Ad-hoc baseline | Gap | Resolved by |
|---|---|---|---|---|
| G1 | Flow DAG / orchestration | `make <target>` runs one tool; order is in the user's head | no dependency tracking, no multi-stage runs, no waves | Flow Compiler + Manager (§2, §4) |
| G2 | Incremental / caching | always re-runs from scratch | no "what's stale" | Fingerprint engine (§10) |
| G3 | Checkpoint/resume | at best a one-hop handoff file | no `--resume`, no DB restore, no lineage | Checkpoint model + restart verbs (§3.8, §10) |
| G4 | MCMM | single-view only | no corners/modes/scenarios | Scenario manager (§3.6, §6) |
| G5 | Metrics / QoR | logs only, human-read | no canonical metrics, no per-stage extraction, no trend/compare | Canonical MetricSet + `lhsflow metrics` + DB + dashboard (§3.5, §11) |
| G6 | Multi-tool abstraction | per-tool bespoke scripts | adding ICC2/Innovus = rewrite | Adapter plugin API (§5) |
| G7 | Config system | flat env-var overrides | no layering, schema, validation, inheritance | Layered YAML + Pydantic (§6) |
| G8 | Distributed exec | manual interactive cluster shell per run | no batch submit, fan-out, or license gating | Executor + License Broker (§7) |
| G9 | Reproducibility | maybe a tool-version pin | no provenance bundle, no determinism check, env leakage | Provenance + `reproduce` (§9) |
| G10 | Signoff stages | stubs / partial | STA/IR/EM/DRC/LVS not wired | Adapters opensta/voltus/quantus/pegasus/klayout (§5.3, M2) |
| G11 | ECO | none | no timing/DRC ECO loop | ECO nodes + convergence (§4.3, §10.4) |
| G12 | Regression/benchmark | manual smoke tests | no automated multi-design QoR gating | Regression harness (§16 / M5) |
| G13 | Packaging/tapeout | none | no GDS merge/seal/fill/signoff-manifest | Tapeout stage (M5) |
| G14 | PDK abstraction | hardcoded paths/pins in scripts | tech facts scattered, not data | Technology model + tech.yml (§3.7) |

**Highest-leverage recommendations (priority order):**

1. **Land the canonical metrics + `lhsflow metrics` first (G5).** Even wrapping an existing per-tool flow to emit a `MetricSet` JSON and DB rows delivers per-stage QoR, trend, and compare on day one — high signal, low cost, and it de-risks the schema before the orchestrator is finished.
2. **Build the fingerprint/incremental engine early (G2/G3).** It is the spine from which resume, reproduce, and regression all fall out; retrofitting hashing later is painful.
3. **Keep a tool-neutral `release/` + `MANIFEST` handoff as the interoperability guarantee (G6/G3).** Build native checkpoints as an *optimization above* it, never a replacement, so resume degrades gracefully across tool/version drift.
4. **Make every StageDef declare required `metrics:` keys (G5).** This enforces QoR coverage — a stage that fails to emit its QoR fails its check — rather than leaving metrics optional and patchy.
5. **Turn PDK facts into `tech.yml` data with `available`+`fallback` (G14)** so the flow runs today on an open PDK and flips to a restricted node by data change, with no code change at PDK delivery.
6. **Wire QoR checks → exit codes (G12).** The moment `lhsflow` returns `2` on `WNS<0` or `DRC>0`, regression and PR gating become trivial.

### 16.1 Explicit non-goals for v1

- Hierarchical/partitioned SoC assembly (block→top, budgeting, ILM/ETM) — **v2**.
- Analog/mixed-signal & custom layout integration — **v2** (adapter API accommodates it).
- Formal verification / LEC as a gating stage — **v2** (adapter slot reserved).
- Built-in ML-driven DSE/autotuning — the SDK sweep API (§12.3) is the v1 substrate; an autotuner is **v2**.
- Hosted multi-tenant SaaS control plane — v1 is single-team, SQLite→Postgres, cluster-local.

---

## Appendix A — End-to-end command walkthrough

```bash
# Import RTL + initialize the run area
lhsflow --design cpu_core --src rtl/ --dest runs/

# Run any contiguous stage range (incremental: caches unchanged stages)
lhsflow --design cpu_core --from synthesis --to detail_route
lhsflow --design cpu_core --from floorplan --to signoff
lhsflow --design cpu_core --from cts --to detail_route

# A single stage in isolation (restores upstream checkpoint)
lhsflow --design cpu_core --stage global_place

# Resume an interrupted run from the last good checkpoint
lhsflow --design cpu_core --resume detail_route

# Force a checkpoint before a risky experiment
lhsflow --design cpu_core --checkpoint cts

# Extract per-stage QoR (the metrics command)
lhsflow --design cpu_core --metrics --stage cts
lhsflow metrics --design cpu_core --stage detail_route --json
lhsflow metrics --design cpu_core --all-stages

# Reporting + comparison
lhsflow --design cpu_core --report timing
lhsflow --design cpu_core --compare runA runB
```

## Appendix B — Stage catalog (canonical names ↔ StageKind ↔ default adapters)

| Stage | StageKind | Open adapter | Commercial adapter | Key produces |
|---|---|---|---|---|
| `import` | IMPORT | (core) | (core) | normalized RTL filelist |
| `lint` | LINT | verilator | spyglass/hal | lint report |
| `cdc`/`rdc` | CDC | (—) | spyglass-cdc/jaspergold | cdc report |
| `synth` | SYNTH | yosys | genus / dc | mapped netlist |
| `floorplan` | FLOORPLAN | openroad | innovus / icc2 | floorplan DEF |
| `io_place` | IO_PLACE | openroad | innovus / icc2 | pin-placed DEF |
| `pdn` | PDN | openroad (pdngen) | innovus / icc2 | PDN DEF |
| `tapcell` | TAPCELL | openroad | innovus / icc2 | tap/endcap DEF |
| `global_place` | GLOBAL_PLACE | openroad (RePlAce) | innovus / icc2 | globally-placed DEF |
| `resize`/`opt` | OPT | openroad (resizer) | innovus / icc2 | optimized netlist |
| `detail_place` | DETAIL_PLACE | openroad (OpenDP) | innovus / icc2 | legalized DEF |
| `cts` | CTS | openroad (TritonCTS) | innovus / icc2 | clock-tree netlist+DEF |
| `global_route` | GLOBAL_ROUTE | openroad (FastRoute) | innovus / icc2 | global-route guides |
| `detail_route` | DETAIL_ROUTE | openroad (TritonRoute) | innovus / icc2 | routed DEF+SPEF |
| `antenna_repair` | ANTENNA | openroad | innovus / icc2 | antenna-fixed DB |
| `fill` | FILL | openroad/KLayout | pegasus / icv | filled GDS |
| `extract` | EXTRACT | openrcx | quantus / starrc | SPEF |
| `sta_signoff` | STA | opensta | tempus / primetime | timing reports (MCMM) |
| `ir_drop` | IR | openroad (PSM) | voltus / redhawk-SC | IR map |
| `em_analysis` | EM | (—) | voltus / redhawk-SC | EM report |
| `drc` | PV | klayout/magic | pegasus / calibre / icv | DRC report |
| `lvs` | PV | klayout/netgen | pegasus / calibre / icv | LVS report |
| `eco` | ECO | openroad | innovus / icc2 | ECO'd DB |
| `tapeout` | TAPEOUT | klayout | (merge/seal) / icv | final GDS + signoff manifest |

---

*End of PLAN.md. This document is the contract for the LonghornFlow implementation; each `core/`, `exec/`, `store/`, and `adapters/` module references the section number it implements.*
