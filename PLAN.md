# LonghornFlow — Implementation Plan

**A Cadence-native, production-grade physical-design platform: RTL → GDSII → tapeout, built from modular per-engine adapters over the Cadence digital-implementation and signoff toolchain (Genus, Innovus, Tempus/Quantus/Voltus, Pegasus, plus Stratus/Xcelium/Verisium), driven by one CLI, with reproducible runs, dependency tracking, distributed execution, and PDK abstraction — matched to a shared hosted Cadence chamber.**

Status: design document (no code yet). This `PLAN.md` is the master spec the implementation tracks against.
Scope: a **general** CAD framework for physical design. It is design-agnostic — nothing in it is specific to any one chip, block, or process node — but it commits to the **Cadence** toolchain end to end. Non-Cadence (open-source / Synopsys / Siemens) engines are an explicit non-goal (§16.1).
CLI binary: **`lhsflow`**. Python package: **`longhornflow`**. Config root: **`flow.yml`**.

---

## 0. Context, motivation, and design principles

### 0.1 The problem

Physical design (RTL→GDSII) is a long pipeline of specialized engines — synthesis, floorplanning, power planning, placement, CTS, routing, optimization, extraction, signoff timing/IR/EM, DRC/LVS, ECO, tapeout. In practice teams stitch these together with ad-hoc Makefiles and per-tool Tcl scripts. That works for one block on one node, but it does not scale: there is no dependency tracking, no incremental rebuild, no checkpoint/resume, no canonical metrics, no reproducibility guarantee, and no clean separation between the *flow* and the *tool commands* that implement each step.

LonghornFlow is the orchestration platform that fixes this. It treats **the flow as a portable asset and each engine as a versioned, swappable Cadence tool**, the way large industrial flows (Apple iFlow, and the internal flows at Intel/NVIDIA, plus the Cadence digital full-flow reference) treat QoR as a first-class, dashboarded, regression-gated quantity. It is designed from day one to run on a **shared hosted Cadence environment**: autofs-mounted tools, module-pinned versions, scarce per-feature licenses, NFS-home-only run areas, and NDA-gated PDKs.

### 0.2 Modular per-engine implementation (the core mental model)

LonghornFlow is organized so that **each physical-design component is its own engine** with a narrow, well-defined contract (consume these artifacts, produce those, emit these metrics). The orchestrator sequences engines; it never embeds tool commands. An "engine" is the unit a `ToolAdapter` (§5) implements over a Cadence tool.

```
                     LonghornFlow physical-design engine pipeline
   ┌──────────────────────────────────────────────────────────────────────────┐
   │  RTL → synth → floorplan → io_place → pdn → tapcell → global_place →       │
   │  resize/opt → detail_place → cts → global_route → detail_route →           │
   │  antenna_repair → fill → extract → sta_signoff → ir_drop → em →            │
   │  drc → lvs → eco* → tapeout                                                 │
   └──────────────────────────────────────────────────────────────────────────┘
   Each box = one engine, implemented over a Cadence tool. Genus provides synth;
   Innovus provides floorplan / PDN / placement / CCOpt CTS / NanoRoute / opt /
   antenna / fill; Quantus provides extraction; Tempus provides signoff STA;
   Voltus provides IR/EM/power; Pegasus provides DRC/LVS/fill/merge. An optional
   Stratus HLS front-end emits the RTL. The flow DAG does not change when a tool
   version changes (genus/211 ↔ genus/251); only the adapter's module pin does.
```

Mapping each engine to the canonical Cadence command surface (so recipe authors have a concrete reference):

| LonghornFlow engine | Cadence tool | Representative command(s) |
|---|---|---|
| `hls` (optional) | Stratus HLS | `define_hls_module`, `define_hls_config`, `cynth <cfg>` |
| `synth` | Genus | `read_hdl` / `elaborate` / `syn_generic` / `syn_map` / `syn_opt` |
| `floorplan` | Innovus | `init_design` / `create_floorplan` |
| `io_place` | Innovus | `place_pin` / `edit_pin` |
| `pdn` | Innovus | `create_pg_grid` / `add_stripes` / `route_special` |
| `tapcell` | Innovus | `add_well_tap` / `add_endcap` |
| `global_place` | Innovus | `place_opt_design` |
| `resize`/`opt` | Innovus | `opt_design -pre_cts | -post_cts | -post_route` |
| `detail_place` | Innovus | `refine_placement` |
| `cts` | Innovus | `ccopt_design` (CCOpt) |
| `global_route` | Innovus | `route_design -global_detail` (NanoRoute) |
| `detail_route` | Innovus | `route_design` (NanoRoute) |
| `antenna_repair` | Innovus | NanoRoute antenna repair |
| `extract` | Quantus | QRC extraction → SPEF |
| `sta_signoff` | Tempus | `read_timing` / `report_timing` |
| `ir_drop` | Voltus | power-grid IR / EM analysis |
| `drc`/`lvs` | Pegasus | `pegasus -drc` / `pegasus -lvs` |

### 0.3 Non-negotiable design principles

1. **Declarative flow, imperative tools.** The *what/when/order* is data (a YAML DAG). The *how* (Cadence Tcl: Genus / Innovus Stylus Common UI / Tempus / Voltus / Pegasus RSF) lives in versioned recipe templates. Order is never hardcoded in Python.
2. **Everything is content-addressed and provenance-stamped.** A stage's identity = hash(inputs + config + recipe + tool-version + tech). This is what makes "incremental rebuild" and "reproducible" the *same* mechanism (§10).
3. **The artifact store is the source of truth; the database is an index.** The DB is fully rebuildable by re-scanning on-disk manifests. Nothing lives only in the DB.
4. **Single-vendor by design, swappable by version.** The orchestrator never embeds Cadence Tcl — the *how* lives in recipes — so the same DAG drives Genus synth and Innovus PnR, and a tool can be re-pinned across the Cadence release family (e.g. `genus/211/21.18.000` ↔ `genus/251/25.14`) by a data change with no flow change.
5. **Run from any stage to any stage.** `--from`/`--to`/`--stage`/`--resume` are the core execution model, not conveniences. Any contiguous sub-range of the pipeline is independently runnable given a valid upstream checkpoint (§10).
6. **Per-stage QoR is always extractable.** Every engine emits a canonical `MetricSet`; `lhsflow metrics --stage <stage>` returns QoR for any stage of any run, live or historical (§11).
7. **No silent nondeterminism.** Seeds, thread counts, tool versions, and host class are captured and pinned. A "PASS" that isn't reproducible is a defect.
8. **Chamber-native by default.** The platform targets a shared hosted Cadence environment as a first-class deployment: autofs tool mounts resolved by load-then-test, module-pinned versions, scarce per-feature licenses (brokered, not crashed on), NFS-home-only run areas, and NDA-gated PDKs that flip in by a data change.

### 0.4 Glossary

- **Design** — a top-level block under implementation. Has RTL (or HLS C++), constraints, a target tech.
- **Flow** — an ordered DAG of stages (e.g., `rtl2gds`). A design selects a flow.
- **Stage / engine** — one atomic physical-design component (`global_place`, `cts`). Maps to one or more Cadence-tool invocations via a recipe.
- **Step** — an optional sub-unit inside a stage (e.g., `route.global`, `route.detail`).
- **Run** — one execution of a flow (or a sub-range) for a design at a config. Identified by a `run-id`.
- **Scenario** — an MCMM (corner × mode) view used for analysis/optimization (Cadence MMMC).
- **Checkpoint** — a restorable design-state snapshot at a stage boundary (Cadence DB + DEF/Verilog/SDC/SPEF + metrics + provenance).
- **Recipe** — the templated Cadence Tcl script(s) implementing a stage for a given adapter.
- **Adapter** — a plugin that drives one Cadence tool (Genus, Innovus, Tempus, …).
- **Workspace** — the run-area root (`$LHS_WORK`, NFS-home-backed).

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
│  │ (abstraction)  │  │ Manager (MMMC) │         │      │ + Reporter (QoR) │    │
│  └────────────────┘  └────────────────┘         │      └──────────────────┘    │
└─────────────────────────────────────────────────│─────────────────────────────┘
                                                   │ dispatches StageJob
                                                   ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                       EXECUTION PLANE (longhornflow.exec)                      │
│   Executor API ──► [ LocalExecutor │ SGEExecutor │ SlurmExecutor │ LSF │ k8s ] │
│        │                                                                        │
│        ▼                                                                        │
│   Adapter Runtime ──► Engine Adapter Plugin (Genus│Innovus│Tempus│Quantus│…)   │
│        │                 - renders recipe template → Cadence Tcl script         │
│        │                 - module-loads the pinned tool version (autofs)        │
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
| C5 | **Tech/PDK Layer** | `core.tech` | Abstract PDK files (LEF/LIB/QRC-tech/map/Pegasus rules) behind a stable interface |
| C6 | **MCMM/Scenario Manager** | `core.mcmm` | Define corners/modes; assemble Cadence MMMC views; drive multi-scenario optimization |
| C7 | **Executor API + backends** | `exec.executor` | Submit jobs to local/SGE/Slurm/LSF/k8s; track, stream, reap |
| C8 | **Adapter Runtime + plugins** | `adapters.*` | Drive a specific engine/tool: render recipe, module-load, run, parse |
| C9 | **Artifact Store** | `store.artifacts` | Content-addressed storage, run dirs, release contract, checkpoints |
| C10 | **Metadata DB** | `store.db` | Index of designs/runs/stages/metrics/checkpoints |
| C11 | **Metrics Collector/Reporter** | `core.metrics` | Normalize Cadence reports into a canonical schema; emit QoR reports & diffs |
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
- **License-aware gating.** Before submitting, the manager consults the License Broker (§7.5): a saturated feature (`Genus_Synthesis`, `Innovus_Impl`, `Tempus_TA`, …) holds the stage in `READY` (a queue wait) rather than failing.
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
        adapter = AdapterRegistry.get(stage.adapter)     # e.g. "innovus"
        recipe  = adapter.render(ctx)                    # templated Cadence Tcl on disk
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
StageContext.build  ← pulls release/<d>.floorplan.def, tech LEF/LIB, MMMC views, SDC
Adapter("innovus").render(ctx) → runs/<run-id>/global_place/scripts/gp.tcl
Executor.submit(job)           → module load innovus/<pin>; innovus -stylus -no_gui
                                 -files gp.tcl, stream → logs/innovus.log
   │  engine finishes rc=0
Adapter.parse(reports)          → MetricSet{ util, hpwl, density, wns_est, … }
Adapter.checkpoint()            → runs/<run-id>/global_place/checkpoint/cpu_core.place.db(+def)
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
    hls_sources: list[SourceSpec]   # optional C++/SystemC for the Stratus front-end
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
    gates: list[Gate]               # require_pdk, require_license("Innovus_Impl"), ...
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
    tool: ToolInvocation            # adapter, module pin, host, threads, seed
    metrics: MetricSet              # the per-stage QoR
    artifacts: list[ArtifactRef]
    checkpoint: CheckpointRef | None
    checks: list[CheckResult]
    log_refs: list[Path]
```

### 3.5 Metrics (canonical, tool-independent)

The single most valuable normalization in the system: it makes `--compare`, the dashboard, and `lhsflow metrics` uniform across tools and tool versions. Every adapter maps its native Cadence report into these keys; the core never sees vendor-report terms.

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
    source: str                     # "tempus:report_timing" provenance
```

**Canonical metric catalog (excerpt).**

| Domain | Canonical keys |
|---|---|
| HLS | `hls.latency`, `hls.ii`, `hls.area_est`, `hls.fmax_est` |
| Timing | `timing.wns`, `timing.tns`, `timing.whs`, `timing.ths`, `timing.failing_endpoints`, `timing.fmax` |
| Area/util | `area.cell`, `area.total`, `area.util`, `area.instances`, `area.macro` |
| Power | `power.total`, `power.dynamic`, `power.leakage`, `power.switching` |
| Placement | `place.hpwl`, `place.density`, `place.displacement`, `place.legalized` |
| Congestion/route | `route.overflow_h`, `route.overflow_v`, `route.global_overcon`, `route.drc_count`, `route.wirelength`, `route.vias` |
| Clock | `cts.skew`, `cts.latency`, `cts.buffers`, `cts.clock_power` |
| Phys verify | `drc.violations`, `lvs.clean` (bool), `antenna.violations`, `density.min`, `density.max` |
| Signoff | `ir.static_worst`, `ir.dynamic_worst`, `em.violations`, `sta.mcmm_wns` |
| Flow health | `flow.wall_sec`, `flow.cpu_sec`, `flow.peak_rss_gb`, `flow.license_wait_sec` |

### 3.6 Constraints & MCMM (Scenario / MMMC)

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
    libs: list[str]; qrc_tech: str  # Liberty + Quantus QRC tech
                                    # (assembled into a Cadence MMMC view)

class Mode(BaseModel):
    name: str                       # "func" | "scan" | "lowpower"
    sdc: SdcRef; active_clocks: list[str]

class Scenario(BaseModel):          # MMMC view = corner × mode + analysis
    name: str                       # "func.ss125.setup"
    corner: str; mode: str
    analysis: AnalysisType          # SETUP | HOLD | POWER | EM | IR
    weight: float = 1.0
```

### 3.7 Technology

```python
class Technology(BaseModel):
    name: str                       # "gpdk045", "advgpdk", "tsmc_n16ffc", ...
    node_nm: int; foundry: str
    pdk_root: Path                  # resolved at runtime (/process/hosted/...)
    tech_lef: Path; lefs: list[Path]
    liberty: dict[str, Path]        # corner-name → .lib/.lib.gz
    qrc: dict[str, Path]            # rc-corner → Quantus QRC tech
    drc_rules: Path; lvs_rules: Path  # Pegasus rule decks
    map_file: Path; layer_map: Path   # GDS stream-out map
    fill_rules: Path | None; track_def: Path
    units: TechUnits
    available: bool                 # resolved by preflight (path readable / NDA-gated)
    fallback: str | None            # alternate tech if primary unreadable
```

`available` + `fallback` let the flow stay runnable on the Cadence Generic PDK (`gpdk045`, or `advgpdk` = `cds_ff_mpt` for a FinFET-class vehicle) while a restricted/NDA foundry PDK (`tsmc_n16ffc`) is unavailable, flipping to the real node by a data change with no code change at PDK delivery.

### 3.8 Checkpoint

```python
class Checkpoint(BaseModel):
    id: str                         # "<design>.<stage>.<run-id>"
    design: str; stage: str; run_id: str
    fingerprint: str
    db_format: DbFormat             # GENUS_DB | INNOVUS_DB | DEF_ONLY
    primary: ArtifactRef            # restorable Cadence DB (.db dir)
    exchange: list[ArtifactRef]     # neutral exchange: DEF + Verilog + SDC + SPEF
    tool_version: str               # must match family to restore natively
    parent: str | None
    created_utc: datetime
```

**Rule:** a checkpoint's `tool_version` is part of its identity. Native DB restore requires a matching Cadence release family (Genus and Innovus on the *same* family share database format); cross-family/version handoff always uses the **neutral exchange** set (DEF + Verilog + SDC + SPEF). Checkpoints are an optimization; the neutral exchange in `release/` is the guarantee (§10.3).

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

**Default `rtl2gds` stage DAG (per-engine granularity; optional `hls` front-end):**

```
 hls* → import → lint → cdc/rdc → synth → floorplan → io_place → pdn → tapcell →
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

`hls` (Stratus) is optional — designs that begin at RTL skip it. Signoff analyses are **parallel siblings** that all depend on `extract`/`fill` and feed the `eco` decision node — the natural MCMM fan-out/fan-in the manager schedules in waves.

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

Every Cadence-tool integration is a plugin implementing `ToolAdapter`, discovered via Python entry points (`longhornflow.adapters`). An adapter implements one or more **engines** (PD components) over a tool.

```python
class ToolAdapter(ABC):
    name: str                          # "innovus"
    tool_family: ToolFamily            # HLS | SYNTH | PNR | STA | SIM | PV | EXTRACT | POWER
    supported_stages: set[StageKind]
    db_format: DbFormat

    @abstractmethod
    def capabilities(self) -> AdapterCaps: ...      # stages/MCMM/eco supported; compile-time gating
    @abstractmethod
    def module_spec(self, tech) -> ModuleSpec: ...  # pinned module (e.g. innovus/211/21.18.000)
    @abstractmethod
    def render(self, ctx) -> RenderedRecipe: ...    # Jinja render → concrete Tcl in run dir
    @abstractmethod
    def command(self, ctx, recipe) -> list[str]: ...# argv to launch the engine
    @abstractmethod
    def parse_metrics(self, rundir) -> MetricSet: ...# Cadence reports → canonical MetricSet (powers QoR)
    @abstractmethod
    def make_checkpoint(self, rundir) -> Checkpoint: ...
    @abstractmethod
    def restore_checkpoint(self, ckpt, rundir) -> None: ...
    def preflight(self, ctx) -> PreflightReport: ...# load-then-test tool availability, license, PDK
```

### 5.2 Recipe templates

Recipes are **Jinja2 templates rendering native Cadence Tcl** (Genus / Innovus Stylus Common UI / Tempus / Voltus Tcl, Pegasus RSF, Stratus Tcl). They live in `recipes/<adapter>/<stage>.<ext>.j2`, are versioned, and receive a sandboxed context. The template owns the tool commands; the adapter owns invocation + parsing.

```tcl
{# recipes/innovus/global_place.tcl.j2  —  Innovus Stylus Common UI #}
read_db {{ ckpt.pdn.primary }}
set_db place_global_uniform_density true
place_opt_design -no_clock_opt \
                 -target_density {{ ctx.params.util_target | default(0.7) }}
report_timing  -nworst 10 > reports/timing.rpt
report_area                > reports/area.rpt
write_db {{ ctx.checkpoint_dir }}/{{ design }}.place.db
```

### 5.3 Adapter / engine matrix (initial targets)

| Adapter | Family | Engines covered | Checkpoint fmt | Module pin (chamber) | Priority |
|---|---|---|---|---|---|
| `genus` | SYNTH | synth (+lint via HAL) | GENUS_DB / Verilog | `genus/211/21.18.000` | **P0 (reference flow)** |
| `innovus` | PNR | floorplan, io_place, pdn, tapcell, global_place, resize/opt, detail_place, cts (CCOpt), global_route, detail_route, antenna, fill, eco | INNOVUS_DB (`.db`) | `innovus/211/21.18.000` | **P0 (reference flow)** |
| `tempus` | STA | sta_signoff, eco-sta (SSV) | — | `ssv/251/25.12.000` | P1 |
| `quantus` | EXTRACT | extraction → SPEF (QRC/SSV) | SPEF | `ssv/251/25.12.000` | P1 |
| `voltus` | POWER | ir_drop, em, power (SSV) | — | `ssv/251/25.12.000` | P1 |
| `pegasus` | PV | drc, lvs, fill, gds-merge | GDS | `pegasus/232/23.24.000` | P1 |
| `xcelium` | SIM | rtl-sim, gate-sim, eco-verify (`xrun`) | — | `xcelium/2403/24.03.005` | P1 |
| `verisium` | DEBUG | waveform debug (SimVision fallback) | — | `verisiumdebug/2403/24.03.001` | P2 |
| `stratus` | HLS | hls (C++/SystemC → Verilog) | Verilog | `stratus/2201/22.01.009` | P2 |
| `conformal` | LEC | logical equivalence (post-synth, post-eco) | — | (catalog) | P2 |
| `jaspergold` | FV/CDC | cdc/rdc, formal Superlint, property | — | (catalog) | P3 |
| `virtuoso` | CUSTOM | custom/analog layout integration | OA | (catalog) | P3 |

**P0 = a complete Cadence `Genus → Innovus` rtl2gds reference flow** on the shared chamber; signoff (`Tempus`/`Quantus`/`Voltus`/`Pegasus`) is P1. The platform is demonstrably useful with P0 alone; each signoff/verification engine drops into the same engine slots.

**Module pins (load-bearing).** Pins are **three-level leaves** matched to a single Cadence release family, for two reasons: reproducibility (locks the version against silent default drift across nodes/time) and **matched DB format** (Genus and Innovus on the *same* family share database format — so `genus/211/21.18.000` + `innovus/211/21.18.000` avoid a cross-version DB handoff). Pins are overridable per-design and per-site (§6.1); a project that needs a newer family flips both Genus and Innovus together.

### 5.4 Adapter selection

Adapter (and module pin) for a stage is resolved by precedence: **CLI `--adapter`/`--set <stage>.module=…` > design config > flow StageDef default > tech default**. One design can pin `synth` to `genus/211` and another to `genus/251`, or run `detail_route` on `innovus/211` vs `innovus/251`, with no flow change — the swap is a version-family data change, not a code change.

### 5.5 Cross-tool exchange (the interoperability spine)

When adjacent stages cross a tool or release-family boundary (e.g., `genus` synth → `innovus` PNR, or `innovus` route → `pegasus` DRC, or a version-family drift mid-run), handoff goes through **neutral exchange artifacts** in `release/`: Verilog netlist, DEF, SDC, SPEF, LEF, GDS, UPF. Native Cadence DB checkpoints (`.db`) are only used for *same-family* resume.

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
    adapter: innovus
    recipe: innovus/global_place.tcl.j2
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
technology: gpdk045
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
- **No environment leakage:** the Jinja context is an explicit allowlist (paths, params, scenarios). `os.environ` is not exposed except via declared `env_passthrough` keys (e.g. `CDS_LIC_FILE`, `LM_LICENSE_FILE`).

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

Backends: `LocalExecutor` (subprocess; an interactive Cadence compute node via `qsh`), `SGEExecutor` (the chamber default), `SlurmExecutor`, `LSFExecutor`, `K8sExecutor` (licensed Cadence container images where a site provides them). The core never knows which is active.

### 7.2 Shared-cluster realities (handled generically)

Shared hosted Cadence chambers commonly: (a) install tools on compute nodes via an **autofs automount** that only resolves `/apps/<TOOL>` after the tool's module is loaded and PATH is touched; (b) use a login (csh) shell whose `module` function does not propagate into batch subshells; (c) provide only NFS-home as reliable cross-node writable space (no `/rscratch/$USER`, no `/projects/<group>`); (d) meter Cadence licenses by feature with scarce counts; (e) have heterogeneous nodes where some lack a given tool's autofs map. The `SGEExecutor`/`SlurmExecutor` wrapper script handles all of these:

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

The `_wrapper` script: re-bootstraps `module` in the batch shell (`source $MODULESHOME/init/bash`), does a **load-then-test** availability check (`module load <pin>` → `command -v <binary>`) to trigger the autofs automount before launch, falls back to a different node when a node lacks the tool's map, and falls back `work_root → /tmp/$USER` when NFS-home is unwritable.

### 7.3 Resource classes → queue mapping

| Resource class | Threads | Mem | Typical stages |
|---|---|---|---|
| `report.small` | 1 | 4 G | report, metrics, diff |
| `synth.med` | 8 | 32 G | synth (Genus), lint, cdc |
| `place.big` | 16 | 64 G | global_place, detail_place, cts, route, opt (Innovus) |
| `signoff.big` | 16 | 96 G | sta (Tempus), ir/em (Voltus), drc/lvs (Pegasus) |
| `pv.huge` | 32 | 256 G | full-chip DRC/LVS (Pegasus), GDS merge |

### 7.4 Parallelism model

- **Inter-stage:** wave scheduling (independent DAG nodes in parallel).
- **MCMM fan-out:** N scenarios → N parallel signoff jobs → join (dominant farm load).
- **Regression fan-out:** M designs × K configs → M·K independent runs (§16).
- **Intra-stage:** tool multithreading (Innovus/Tempus `set_multi_cpu_usage`, Pegasus `-control`) matched to the SGE slot count, so requested slots and tool threads agree (a common silent inefficiency in hand-rolled flows).

### 7.5 License Broker

```python
class LicenseBroker:
    def acquire(self, feature, qty, timeout_s) -> LicenseLease: ...
    def status(self) -> dict[str, FeatureStat]:   # parses `lmstat -a -c $CDS_LIC_FILE`
```

Holds stages in `READY` (queue wait) when a Cadence feature (`Innovus_Impl`, `Tempus_TA`, `Pegasus_PV`, …) is saturated, instead of failing — turning license contention from a crash into backpressure.

### 7.6 Tool provisioning (autofs / module path)

Cadence tools resolve from autofs `/apps/<TOOL>` via `module load <pin>`; the SGE/Slurm wrapper triggers the automount with the **load-then-test** check (§7.2) before launch, so a cold mount never reads as "tool not installed." A `K8sExecutor` runs the same module-pinned tools from licensed Cadence container images where a site provides them. The platform treats both uniformly behind `Executor`.

---

## 8. Artifact management & database schema

### 8.1 Storage layout

```
$LHS_WORK/                                  (run-area root; NFS-home-backed; outside any git mirror)
└── <design>/                               cpu_core/
    ├── <stage>/                            global_place/
    │   ├── <run-id>/                       20260609-141233-a1b2c3/
    │   │   ├── scripts/gp.tcl              rendered recipe (provenance)
    │   │   ├── resolved-config.yml         frozen config (provenance)
    │   │   ├── logs/innovus.log, sched.out
    │   │   ├── reports/*.rpt               native Cadence reports
    │   │   ├── metrics.json                canonical MetricSet (per-stage QoR)
    │   │   ├── checkpoint/cpu_core.place.db(+def,v,sdc,spef)
    │   │   ├── MANIFEST                     this run's artifact provenance (append)
    │   │   └── STATUS                       PASSED|FAILED + UTC + rc
    │   ├── latest -> <run-id>              newest run symlink
    │   └── best   -> <run-id>              best-QoR run symlink
    ├── release/                            cross-stage handoff contract
    │   ├── cpu_core.hls.v                  stratus → genus  (when HLS front-end is used)
    │   ├── cpu_core.mapped.v               genus  → innovus
    │   ├── cpu_core.placed.def             place  → cts
    │   ├── cpu_core.routed.{def,v,spef,gds}
    │   ├── cpu_core.signoff.sdc
    │   └── MANIFEST                        UTC, tool, run-id, git-sha, fingerprint per artifact
    └── cas/                                content-addressed blob store (dedup)
        └── sha256/ab/cd/<hash>             immutable; run dirs/release symlink into here
```

**Content-addressed store (CAS):** large artifacts (GDS, DEF, `.lib`) are stored once by content hash and referenced by symlink/hardlink from run dirs and `release/`, making parametric sweeps and ECO iterations cheap. **run-id** = UTC `YYYYMMDD-HHMMSS-<shorthash>`; batch runs never clobber prior runs (reproducibility + sweeps); the `release/` contract decouples a messy run from the current-good artifact — the next stage reads from `release/`, never from a sibling's run dir.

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
  tool: {adapter: innovus, version: innovus/211/21.18.000}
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
| **Tool-native log** | `runs/<run-id>/<stage>/logs/<tool>.log` | Cadence text | engineers, `--report`, adapter parsers |
| **Flat cross-run log** | `$LHS_LOGS/<tool>.<design>.<stage>.<utc>.log` | line-tail | `tail -f` across all runs |

### 9.2 Reproducibility: the provenance bundle

```python
class Provenance(BaseModel):
    fingerprint: str
    inputs: dict[ArtifactKind, str]   # consumed artifact → sha256
    config_hash: str; recipe_hash: str
    tool: ToolInvocation              # adapter + exact module pin + binary path
    env: dict[str, str]               # allowlisted env (THREADS, SEED, CDS_LIC_FILE)
    seed: int                         # RNG seed pinned (placement/CTS determinism)
    host_class: str; flow_sha: str; design_git_sha: str
    started_utc: datetime; wall_sec: float
```

**Guarantee:** `lhsflow reproduce <run-id> --stage detail_route` re-renders the recipe from captured config+template, re-pins the exact module version, re-seeds, and re-runs. An output-hash mismatch is a *reported defect* (`reproduce` exits nonzero with a diff), making nondeterminism visible.

### 9.3 Debug bundles

On any `FAILED` stage, the platform auto-assembles `runs/<run-id>/<stage>/debug-bundle.tgz`: rendered recipe, Cadence-log tail, scheduler out/err, resolved config, env snapshot, last-checkpoint pointer, parsed partial metrics. One artifact to attach to a ticket.

### 9.4 `lhsflow doctor` (preflight)

Autofs-aware tool availability (`module load <pin>` then `command -v <binary>`), node-class detection (login vs compute), `$DISPLAY`/X11 check, Cadence license `lmstat` probe, PDK readability, work-area writability fallback detection, DB connectivity. Runs automatically before any flow and on demand. Mirrors the chamber's `chamber-diagnose` conventions: load-then-test, not pre-load `command -v` (which always fails before the autofs trigger).

---

## 10. Incremental flow & restart mechanisms

### 10.1 The fingerprint (one mechanism, two features)

Incremental rebuild and reproducibility are the same hash:

```
fingerprint(stage) = H(
    H(consumed_artifacts)        # upstream outputs' content hashes
  ⊕ config_hash(stage subtree)   # only the config keys this stage reads
  ⊕ recipe_hash                  # rendered template
  ⊕ tool_version_pin             # module pin (e.g. innovus/211/21.18.000)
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
  4. If no valid NATIVE checkpoint (Cadence family drifted) → fall back to neutral exchange
     (DEF+v+SDC+SPEF from release/) and re-init the tool DB from those.
  5. If neither → error with the minimal --from the user must supply.
```

Step 4 is the key robustness property: a checkpoint that can't be restored natively (e.g. `innovus/211` DB against an `innovus/251` binary) still resumes via the tool-neutral `release/` artifacts. **Checkpoints are an optimization; the release contract is the guarantee.**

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
| `hls` | `hls.latency`, `hls.ii`, `hls.area_est`, `hls.fmax_est` |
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
  lhsflow import  --design D --src rtl/ --top D --tech gpdk045
  lhsflow stage   --design D <stage>
  lhsflow resume  --design D <stage>
  lhsflow metrics --design D --stage <stage> [--json] [--keys k1,k2] [--all-stages] [--run ID] [--scenario S]
  lhsflow report  --design D --kind timing|area|power|drc|all [--stage S] [--run ID] [--html]
  lhsflow compare --design D runA runB [--stage S] [--metrics ...]
  lhsflow list    runs|designs|checkpoints [--design D]
  lhsflow show    run RUN_ID | stage RUN_ID:global_place | checkpoint ID
  lhsflow clean   --design D [--stage S] [--keep-latest N]
  lhsflow doctor  [--adapter innovus]
  lhsflow reconcile | reindex
  lhsflow reproduce RUN_ID --stage detail_route
  lhsflow tech    list|show gpdk045|check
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
│   │   ├── genus.py  innovus.py  tempus.py  quantus.py  voltus.py  pegasus.py
│   │   ├── xcelium.py  verisium.py  stratus.py  conformal.py  jaspergold.py  virtuoso.py
│   ├── cli/__main__.py
│   ├── sdk/__init__.py
│   ├── web/
│   └── regress/
├── recipes/
│   ├── genus/synth.tcl.j2
│   ├── innovus/{floorplan,io_place,pdn,tapcell,global_place,resize,detail_place,
│   │             cts,global_route,detail_route,antenna,fill,opt,eco}.tcl.j2
│   ├── tempus/sta.tcl.j2   quantus/extract.tcl.j2   voltus/{ir,em}.tcl.j2
│   ├── pegasus/{drc,lvs}.rsf.j2
│   └── stratus/hls.tcl.j2  xcelium/sim.tcl.j2
├── flows/
│   ├── _base_pnr.yml  rtl2gds.yml  hls2gds.yml  synth_only.yml  signoff_only.yml  eco.yml
├── tech/
│   ├── gpdk045/tech.yml   advgpdk/tech.yml   tsmc_n16ffc/tech.yml
├── profiles/
│   ├── quick.yml  signoff.yml  eco.yml  regression.yml
├── site/
│   ├── cluster.yml          (SGE/Slurm queue, module pins, work_root, CDS_LIC_FILE)
│   └── local.yml            (interactive compute-node defaults)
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
| **M1 — Cadence rtl2gds (Genus + Innovus)** (wks 4–9) | `LocalExecutor` (interactive compute node), `genus`+`innovus` adapters, recipes for the full PD engine pipeline, artifact store + CAS + release contract, fingerprint/incremental engine, **per-stage `metrics`** | `lhsflow run --design <d> --from synth --to detail_route` produces GDS on `gpdk045`/`advgpdk` on a compute node; `--resume`/`--stage`/incremental cache all work; `lhsflow metrics --stage <any>` returns QoR |
| **M2 — Cluster executor + signoff** (wks 10–16) | `SGEExecutor`/`SlurmExecutor` (autofs load-then-test, node fallback, NFS-home fallback), License Broker, signoff stages (`tempus` STA, `quantus` extract, `voltus` IR/EM, `pegasus` DRC/LVS), QoR checks → exit codes | full `--from floorplan --to signoff` on the chamber; MCMM-light; check-fail → exit 2 |
| **M3 — MCMM + dashboard** (wks 17–23) | MCMM/MMMC scenario manager + fan-out/join, neutral-exchange handoff hardening (genus→innovus, innovus→pegasus), dashboard service + compare/heatmap | MCMM signoff fan-out; dashboard live; `compare runA runB` |
| **M4 — ECO + reproducibility** (wks 24–29) | ECO iteration nodes + convergence (Innovus ECO), `reproduce`, debug bundles, `reconcile`/`reindex` | ECO loop converges WNS≥0 on a seeded case; `reproduce` bit-stable |
| **M5 — Regression + tapeout** (wks 30–35) | Regression harness (multi-design×config), golden QoR gating in CI, tapeout stage (Pegasus GDS merge/seal/fill, signoff manifest), Postgres backend | nightly regression green; tapeout manifest produced for a test design |
| **M6 — HLS front-end + formal + N16FFC** (wks 36–43) | `stratus` HLS adapter (C++/SystemC → RTL), `xcelium`/`verisium` verification stages, `conformal` LEC gating, k8s executor + scale/perf hardening, real **TSMC N16FFC** PDK swap | the *same* `rtl2gds`/`hls2gds` flow runs end-to-end on `tsmc_n16ffc` by a data change once the NDA PDK is delivered |

---

## 15. Comparison vs Apple iFlow & modern industrial EDA infrastructures

| Capability | Apple iFlow / hyperscaler internal | Cadence native (iSpatial / vManager / Joules) | Ad-hoc Cadence Tcl + Make | **LonghornFlow** |
|---|---|---|---|---|
| Flow-as-portable-asset abstraction | ✅ (flow = asset) | ⚠️ tool-session-centric | ❌ order in the user's head | ✅ declarative DAG; recipes own the Tcl |
| Modular per-component PD engines | ✅ | ✅ (within tool) | ⚠️ per-tool scripts | ✅ §0.2 engine model over Cadence tools |
| Declarative DAG + dependency tracking | ✅ | ✅ (within tool) | ❌ | ✅ §4 |
| Incremental / content-hash caching | ✅ (build-system grade) | ⚠️ session-based | ❌ rerun from scratch | ✅ §10 fingerprint = repro key |
| Run any-stage-to-any-stage | ✅ | ✅ | ⚠️ one-hop handoff files | ✅ §10 restart verbs |
| Per-stage QoR extraction command | ✅ (internal) | ✅ (reports) | ⚠️ logs only | ✅ §11 `lhsflow metrics --stage` |
| MCMM first-class | ✅ | ✅ (native MMMC) | ⚠️ hand-wired | ✅ §3.6/§6 |
| Distributed/cluster native | ✅ | ✅ (JobScheduler) | ⚠️ manual `qsh`/`qsub` | ✅ §7 SGE/Slurm/LSF/k8s |
| Reproducibility guarantee + provenance | ✅ | ⚠️ | ❌ | ✅ §9 provenance + `reproduce` |
| Metrics DB + dashboard + trend | ✅ | ✅ (vManager) | ❌ | ✅ §11 live DB-backed |
| Regression/benchmark infra | ✅ | ✅ | ⚠️ smoke tests | ✅ §16 / M5 |
| Shared hosted-chamber realities | ⚠️ (own farm) | ⚠️ | ⚠️ partial launcher scripts | ✅ autofs load-then-test, license broker, NFS-home, NDA-PDK (§7) |
| Cost / footprint | internal eng investment | $$$ Cadence licenses | thin scripts | thin orchestration over existing chamber licenses (no extra tool cost) |

**What we borrow from iFlow:** flow-as-asset; build-system rigor (content-hash incrementalism where the fingerprint *and* the reproducibility key are the same object); a single pane of QoR every run writes to; farm-native execution + license brokering + MCMM fan-out from day one.

**Where we differ:** an unapologetically **Cadence-only** toolchain (Genus → Innovus → Tempus/Quantus/Voltus → Pegasus, with optional Stratus/Xcelium/Verisium) matched to a shared hosted Cadence chamber; explicit handling of constrained shared clusters (autofs tool mounts, scarce license features, NFS-home-only, NDA-gated PDKs); v1 targets single-block → small-SoC, not hierarchical multi-partition SoC assembly (a v2 extension).

---

## 16. Gaps in typical ad-hoc / script-driven flows, and how LonghornFlow closes them

Most teams start with per-tool Cadence Tcl + a Makefile (or a thin launcher layer that just module-loads a tool and runs it per target). That baseline is correct but thin. The gaps and their resolution:

| # | Capability | Ad-hoc baseline | Gap | Resolved by |
|---|---|---|---|---|
| G1 | Flow DAG / orchestration | `make <target>` runs one tool; order is in the user's head | no dependency tracking, no multi-stage runs, no waves | Flow Compiler + Manager (§2, §4) |
| G2 | Incremental / caching | always re-runs from scratch | no "what's stale" | Fingerprint engine (§10) |
| G3 | Checkpoint/resume | at best a one-hop handoff file | no `--resume`, no DB restore, no lineage | Checkpoint model + restart verbs (§3.8, §10) |
| G4 | MCMM | single-view only | no corners/modes/scenarios | Scenario manager / MMMC (§3.6, §6) |
| G5 | Metrics / QoR | logs only, human-read | no canonical metrics, no per-stage extraction, no trend/compare | Canonical MetricSet + `lhsflow metrics` + DB + dashboard (§3.5, §11) |
| G6 | Tool/version abstraction | per-tool bespoke scripts | re-pinning Genus/Innovus = edit every script | Adapter plugin API + module pins (§5) |
| G7 | Config system | flat env-var overrides | no layering, schema, validation, inheritance | Layered YAML + Pydantic (§6) |
| G8 | Distributed exec | manual interactive `qsh` per run | no batch submit, fan-out, or license gating | Executor + License Broker (§7) |
| G9 | Reproducibility | maybe a module pin | no provenance bundle, no determinism check, env leakage | Provenance + `reproduce` (§9) |
| G10 | Signoff stages | stubs / partial | STA/IR/EM/DRC/LVS not wired | Adapters tempus/quantus/voltus/pegasus (§5.3, M2) |
| G11 | ECO | none | no timing/DRC ECO loop | ECO nodes + convergence (§4.3, §10.4) |
| G12 | Regression/benchmark | manual smoke tests | no automated multi-design QoR gating | Regression harness (§16 / M5) |
| G13 | Packaging/tapeout | none | no GDS merge/seal/fill/signoff-manifest | Tapeout stage, Pegasus (M5) |
| G14 | PDK abstraction | hardcoded paths/pins in scripts | tech facts scattered, not data | Technology model + tech.yml (§3.7) |

**Highest-leverage recommendations (priority order):**

1. **Land the canonical metrics + `lhsflow metrics` first (G5).** Even wrapping an existing per-tool Cadence flow to emit a `MetricSet` JSON and DB rows delivers per-stage QoR, trend, and compare on day one — high signal, low cost, and it de-risks the schema before the orchestrator is finished.
2. **Build the fingerprint/incremental engine early (G2/G3).** It is the spine from which resume, reproduce, and regression all fall out; retrofitting hashing later is painful.
3. **Keep a tool-neutral `release/` + `MANIFEST` handoff as the interoperability guarantee (G6/G3).** Build native Cadence DB checkpoints as an *optimization above* it, never a replacement, so resume degrades gracefully across Genus/Innovus release-family drift.
4. **Make every StageDef declare required `metrics:` keys (G5).** This enforces QoR coverage — a stage that fails to emit its QoR fails its check — rather than leaving metrics optional and patchy.
5. **Turn PDK facts into `tech.yml` data with `available`+`fallback` (G14)** so the flow runs today on the Cadence Generic PDK (`gpdk045`/`advgpdk`) and flips to `tsmc_n16ffc` by a data change, with no code change at PDK delivery.
6. **Wire QoR checks → exit codes (G12).** The moment `lhsflow` returns `2` on `WNS<0` or `DRC>0`, regression and PR gating become trivial.

### 16.1 Explicit non-goals for v1

- **Non-Cadence engines** (open-source OpenROAD/Yosys/KLayout, Synopsys DC/ICC2/PrimeTime/StarRC, Siemens Calibre) — out of scope by design. The adapter API does not preclude them, but the platform commits to the Cadence toolchain.
- Hierarchical/partitioned SoC assembly (block→top, budgeting, ILM/ETM) — **v2**.
- Analog/mixed-signal & custom layout integration (Virtuoso) — **v2** (adapter slot reserved, §5.3).
- Formal verification / LEC as a gating stage (Conformal) — **M6/v2** (adapter slot reserved).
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

## Appendix B — Stage catalog (canonical names ↔ StageKind ↔ Cadence engine)

| Stage | StageKind | Cadence tool | Representative command(s) | Key produces |
|---|---|---|---|---|
| `hls` | HLS | stratus | `cynth <cfg>` | Verilog RTL |
| `import` | IMPORT | (core) | — | normalized RTL filelist |
| `lint` | LINT | genus (HAL) / jaspergold | `check_design` / Superlint | lint report |
| `cdc`/`rdc` | CDC | jaspergold (CDC) | JasperGold CDC | cdc report |
| `synth` | SYNTH | genus | `syn_generic` / `syn_map` / `syn_opt` | mapped netlist |
| `floorplan` | FLOORPLAN | innovus | `init_design` / `create_floorplan` | floorplan DEF |
| `io_place` | IO_PLACE | innovus | `place_pin` / `edit_pin` | pin-placed DEF |
| `pdn` | PDN | innovus | `create_pg_grid` / `add_stripes` / `route_special` | PDN DEF |
| `tapcell` | TAPCELL | innovus | `add_well_tap` / `add_endcap` | tap/endcap DEF |
| `global_place` | GLOBAL_PLACE | innovus | `place_opt_design` | globally-placed DEF |
| `resize`/`opt` | OPT | innovus | `opt_design -pre_cts|-post_cts|-post_route` | optimized netlist |
| `detail_place` | DETAIL_PLACE | innovus | `refine_placement` | legalized DEF |
| `cts` | CTS | innovus | `ccopt_design` (CCOpt) | clock-tree netlist+DEF |
| `global_route` | GLOBAL_ROUTE | innovus | `route_design -global_detail` (NanoRoute) | global-route guides |
| `detail_route` | DETAIL_ROUTE | innovus | `route_design` (NanoRoute) | routed DEF+SPEF |
| `antenna_repair` | ANTENNA | innovus | NanoRoute antenna repair | antenna-fixed DB |
| `fill` | FILL | innovus / pegasus | `add_filler` / Pegasus fill | filled GDS |
| `extract` | EXTRACT | quantus | QRC extraction | SPEF |
| `sta_signoff` | STA | tempus | `read_timing` / `report_timing` | timing reports (MCMM) |
| `ir_drop` | IR | voltus | power-grid IR analysis | IR map |
| `em_analysis` | EM | voltus | EM analysis | EM report |
| `drc` | PV | pegasus | `pegasus -drc` | DRC report |
| `lvs` | PV | pegasus | `pegasus -lvs` | LVS report |
| `eco` | ECO | innovus | `eco_opt` / ECO route | ECO'd DB |
| `tapeout` | TAPEOUT | pegasus | GDS merge / seal / fill | final GDS + signoff manifest |

---

*End of PLAN.md. This document is the contract for the LonghornFlow implementation; each `core/`, `exec/`, `store/`, and `adapters/` module references the section number it implements.*
