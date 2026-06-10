"""Data models (PLAN.md §3).

All models are Pydantic v2: validation + JSON/YAML round-trip + schema export. Identity fields
are stable; everything else is recomputed. On disk they serialize to YAML; in the DB they map to
tables (PLAN.md §8).
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

# ─────────────────────────────────────────────────────────────────────────────
# Enums
# ─────────────────────────────────────────────────────────────────────────────


class StageKind(str, Enum):
    """The canonical physical-design components (PLAN.md §0.2, Appendix B)."""

    IMPORT = "import"
    LINT = "lint"
    CDC = "cdc"
    SYNTH = "synth"
    FLOORPLAN = "floorplan"
    IO_PLACE = "io_place"
    PDN = "pdn"
    TAPCELL = "tapcell"
    GLOBAL_PLACE = "global_place"
    OPT = "opt"
    DETAIL_PLACE = "detail_place"
    CTS = "cts"
    GLOBAL_ROUTE = "global_route"
    DETAIL_ROUTE = "detail_route"
    ANTENNA = "antenna"
    FILL = "fill"
    EXTRACT = "extract"
    STA = "sta"
    IR = "ir"
    EM = "em"
    PV = "pv"
    ECO = "eco"
    TAPEOUT = "tapeout"


class ToolFamily(str, Enum):
    HLS = "hls"
    SYNTH = "synth"
    PNR = "pnr"
    STA = "sta"
    SIM = "sim"
    PV = "pv"
    EXTRACT = "extract"
    POWER = "power"
    LINT = "lint"
    META = "meta"


class ArtifactKind(str, Enum):
    RTL_FILELIST = "rtl_filelist"
    MAPPED_NETLIST = "mapped_netlist"
    FLOORPLAN_DEF = "floorplan_def"
    PDN_DEF = "pdn_def"
    PLACED_DEF = "placed_def"
    PLACED_NETLIST = "placed_netlist"
    CTS_DEF = "cts_def"
    ROUTED_DEF = "routed_def"
    ROUTED_NETLIST = "routed_netlist"
    SPEF = "spef"
    SDC = "sdc"
    GDS = "gds"
    LEF = "lef"
    UPF = "upf"
    DRC_REPORT = "drc_report"
    LVS_REPORT = "lvs_report"
    TIMING_REPORT = "timing_report"
    IR_MAP = "ir_map"


class DbFormat(str, Enum):
    GENUS_DB = "genus_db"
    INNOVUS_DB = "innovus_db"
    DEF_ONLY = "def_only"


class RunState(str, Enum):
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    PARTIAL = "partial"
    ABORTED = "aborted"


class StageState(str, Enum):
    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    RETRYING = "retrying"
    PASSED = "passed"
    CACHED = "cached"
    FAILED = "failed"
    ABORTED = "aborted"
    SKIPPED = "skipped"
    BLOCKED = "blocked"


class Direction(str, Enum):
    HIGHER_BETTER = "higher_better"
    LOWER_BETTER = "lower_better"
    INFORMATIONAL = "informational"


class MetricScope(str, Enum):
    STAGE = "stage"
    SCENARIO = "scenario"
    DESIGN = "design"


class AnalysisType(str, Enum):
    SETUP = "setup"
    HOLD = "hold"
    POWER = "power"
    EM = "em"
    IR = "ir"


class EdgeKind(str, Enum):
    HARD = "hard"
    SOFT = "soft"


class Severity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


# ─────────────────────────────────────────────────────────────────────────────
# Canonical metric keys (PLAN.md §3.5, §11.2). Plain-string keys with a constants
# catalog — practical for the many keys while keeping a single source of truth.
# ─────────────────────────────────────────────────────────────────────────────


class MK:
    """Canonical metric-key catalog."""

    # timing
    TIMING_WNS = "timing.wns"
    TIMING_TNS = "timing.tns"
    TIMING_WHS = "timing.whs"
    TIMING_THS = "timing.ths"
    TIMING_FAILING_ENDPOINTS = "timing.failing_endpoints"
    TIMING_FMAX = "timing.fmax"
    # area / util
    AREA_CELL = "area.cell"
    AREA_TOTAL = "area.total"
    AREA_UTIL = "area.util"
    AREA_INSTANCES = "area.instances"
    AREA_MACRO = "area.macro"
    # power
    POWER_TOTAL = "power.total"
    POWER_DYNAMIC = "power.dynamic"
    POWER_LEAKAGE = "power.leakage"
    POWER_SWITCHING = "power.switching"
    # placement
    PLACE_HPWL = "place.hpwl"
    PLACE_DENSITY = "place.density"
    PLACE_DISPLACEMENT = "place.displacement"
    PLACE_LEGALIZED = "place.legalized"
    # clock
    CTS_SKEW = "cts.skew"
    CTS_LATENCY = "cts.latency"
    CTS_BUFFERS = "cts.buffers"
    CTS_CLOCK_POWER = "cts.clock_power"
    # route / congestion
    ROUTE_OVERFLOW_H = "route.overflow_h"
    ROUTE_OVERFLOW_V = "route.overflow_v"
    ROUTE_GLOBAL_OVERCON = "route.global_overcon"
    ROUTE_DRC_COUNT = "route.drc_count"
    ROUTE_WIRELENGTH = "route.wirelength"
    ROUTE_VIAS = "route.vias"
    # physical verify
    DRC_VIOLATIONS = "drc.violations"
    LVS_CLEAN = "lvs.clean"
    ANTENNA_VIOLATIONS = "antenna.violations"
    DENSITY_MIN = "density.min"
    DENSITY_MAX = "density.max"
    # signoff
    IR_STATIC_WORST = "ir.static_worst"
    IR_DYNAMIC_WORST = "ir.dynamic_worst"
    EM_VIOLATIONS = "em.violations"
    STA_MCMM_WNS = "sta.mcmm_wns"
    # flow health
    FLOW_WALL_SEC = "flow.wall_sec"
    FLOW_CPU_SEC = "flow.cpu_sec"
    FLOW_PEAK_RSS_GB = "flow.peak_rss_gb"
    FLOW_LICENSE_WAIT_SEC = "flow.license_wait_sec"


# ─────────────────────────────────────────────────────────────────────────────
# Constraints & MCMM (PLAN.md §3.6)
# ─────────────────────────────────────────────────────────────────────────────


class SdcRef(BaseModel):
    file: str
    mode: str = "func"


class UpfRef(BaseModel):
    file: str


class IoConstraintRef(BaseModel):
    file: str


class TimingException(BaseModel):
    kind: str  # false_path | multicycle | max_delay | ...
    spec: dict[str, Any] = Field(default_factory=dict)


class ConstraintSet(BaseModel):
    sdc: list[SdcRef] = Field(default_factory=list)
    upf: UpfRef | None = None
    io: IoConstraintRef | None = None
    exceptions: list[TimingException] = Field(default_factory=list)


class Corner(BaseModel):
    """PVT + RC corner."""

    name: str
    process: str = "tt"
    voltage: float = 1.0
    temp: float = 25.0
    rc_corner: str = "typical"
    libs: list[str] = Field(default_factory=list)
    qrc_tech: str | None = None


class Mode(BaseModel):
    name: str
    sdc: SdcRef | None = None
    active_clocks: list[str] = Field(default_factory=list)


class Scenario(BaseModel):
    """An MCMM view: corner × mode + analysis type."""

    name: str
    corner: str
    mode: str
    analysis: AnalysisType = AnalysisType.SETUP
    weight: float = 1.0


# ─────────────────────────────────────────────────────────────────────────────
# Technology (PLAN.md §3.7)
# ─────────────────────────────────────────────────────────────────────────────


class TechUnits(BaseModel):
    time: str = "ns"
    capacitance: str = "pF"
    resistance: str = "kOhm"
    distance_microns: int = 1000


class Technology(BaseModel):
    name: str
    node_nm: int
    foundry: str = "generic"
    pdk_root: str = ""
    tech_lef: str = ""
    lefs: list[str] = Field(default_factory=list)
    liberty: dict[str, str] = Field(default_factory=dict)  # corner-name → lib path
    qrc: dict[str, str] = Field(default_factory=dict)
    drc_rules: str = ""
    lvs_rules: str = ""
    map_file: str = ""
    layer_map: str = ""
    fill_rules: str | None = None
    track_def: str = ""
    units: TechUnits = Field(default_factory=TechUnits)
    corners: list[Corner] = Field(default_factory=list)
    available: bool = False  # resolved by preflight (path readable / NDA-gated)
    fallback: str | None = None


# ─────────────────────────────────────────────────────────────────────────────
# Flow / stage definition (PLAN.md §3.2, §4.2)
# ─────────────────────────────────────────────────────────────────────────────


class Gate(BaseModel):
    kind: str  # require_pdk | require_license | require_tool
    arg: str | None = None


class QoRCheck(BaseModel):
    metric: str
    op: str  # ">=" "<=" "==" "<" ">" "!="
    value: float | bool
    severity: Severity = Severity.ERROR
    name: str | None = None


class FailurePolicy(BaseModel):
    on_fail: str = "abort"  # abort | continue
    retry_max: int = 0
    retry_backoff_s: int = 0

    @property
    def abort(self) -> bool:
        return self.on_fail == "abort"


class ScenarioSelector(BaseModel):
    """Selects which MCMM views a stage analyzes."""

    select: str | None = None  # named selector, e.g. "setup_corners"
    names: list[str] = Field(default_factory=list)


class Edge(BaseModel):
    src: str
    dst: str
    artifact: ArtifactKind | None = None
    kind: EdgeKind = EdgeKind.HARD
    optional: bool = False


class StageDef(BaseModel):
    model_config = ConfigDict(use_enum_values=False)

    name: str
    kind: StageKind
    adapter: str = "innovus"
    recipe: str | None = None
    needs: list[str] = Field(default_factory=list)
    consumes: list[ArtifactKind] = Field(default_factory=list)
    produces: list[ArtifactKind] = Field(default_factory=list)
    resource_class: str = "place.big"
    scenarios: ScenarioSelector = Field(default_factory=ScenarioSelector)
    gates: list[Gate] = Field(default_factory=list)
    checks: list[QoRCheck] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)  # required canonical QoR keys
    policy: FailurePolicy = Field(default_factory=FailurePolicy)
    optional: bool = False
    params: dict[str, Any] = Field(default_factory=dict)  # stage-scoped recipe params


class Flow(BaseModel):
    name: str
    stages: list[StageDef] = Field(default_factory=list)
    edges: list[Edge] = Field(default_factory=list)
    abstract: bool = False

    @model_validator(mode="before")
    @classmethod
    def _stages_mapping_to_list(cls, data: Any) -> Any:
        """Accept `stages` as a mapping {name: {...}} (the authoring form) and convert to a list,
        injecting the key as `name`. Deep-merge of inherited flows happens on the mapping form."""
        if isinstance(data, dict):
            stages = data.get("stages")
            if isinstance(stages, dict):
                as_list = []
                for name, body in stages.items():
                    body = dict(body or {})
                    body.setdefault("name", name)
                    as_list.append(body)
                data = {**data, "stages": as_list}
        return data

    def stage(self, name: str) -> StageDef | None:
        for s in self.stages:
            if s.name == name:
                return s
        return None

    @property
    def stage_names(self) -> list[str]:
        return [s.name for s in self.stages]


# ─────────────────────────────────────────────────────────────────────────────
# Design (PLAN.md §3.1)
# ─────────────────────────────────────────────────────────────────────────────


class SourceSpec(BaseModel):
    file: str | None = None
    glob: str | None = None
    filelist: str | None = None
    lang: str = "systemverilog"
    defines: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _one_of(self) -> SourceSpec:
        if not any([self.file, self.glob, self.filelist]):
            raise ValueError("SourceSpec needs one of: file, glob, filelist")
        return self


class Design(BaseModel):
    name: str
    top_module: str
    rtl_sources: list[SourceSpec] = Field(default_factory=list)
    constraints: ConstraintSet = Field(default_factory=ConstraintSet)
    technology: str
    flow: str
    default_scenarios: list[str] = Field(default_factory=list)
    params: dict[str, Any] = Field(default_factory=dict)
    owners: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


# ─────────────────────────────────────────────────────────────────────────────
# Metrics (PLAN.md §3.5)
# ─────────────────────────────────────────────────────────────────────────────


class Metric(BaseModel):
    key: str
    value: float | int | str | bool
    unit: str = ""
    direction: Direction = Direction.INFORMATIONAL
    source: str = ""


class MetricSet(BaseModel):
    scope: MetricScope = MetricScope.STAGE
    scenario: str | None = None
    values: dict[str, Metric] = Field(default_factory=dict)

    def get(self, key: str) -> Metric | None:
        return self.values.get(key)


# ─────────────────────────────────────────────────────────────────────────────
# Run / stage instance / checkpoint (PLAN.md §3.3, §3.4, §3.8)
# ─────────────────────────────────────────────────────────────────────────────


class ToolInvocation(BaseModel):
    adapter: str
    tool_version: str = ""
    host: str = ""
    threads: int = 1
    seed: int = 0


class ArtifactRef(BaseModel):
    kind: ArtifactKind | str
    path: str
    sha256: str = ""
    bytes: int = 0
    role: str = "native"  # native | exchange | release


class CheckResult(BaseModel):
    name: str
    metric_key: str
    op: str
    threshold: float | bool
    actual: float | bool | None = None
    severity: Severity = Severity.ERROR
    passed: bool = False


class CheckpointRef(BaseModel):
    id: str
    db_format: DbFormat = DbFormat.DEF_ONLY
    tool_version: str = ""


class StageInstance(BaseModel):
    stage: str
    run_id: str
    state: StageState = StageState.PENDING
    fingerprint: str = ""
    cached_from: str | None = None
    rundir: str = ""
    started_utc: datetime | None = None
    ended_utc: datetime | None = None
    rc: int | None = None
    tool: ToolInvocation | None = None
    metrics: MetricSet = Field(default_factory=MetricSet)
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    checkpoint: CheckpointRef | None = None
    checks: list[CheckResult] = Field(default_factory=list)
    log_refs: list[str] = Field(default_factory=list)


class StageRange(BaseModel):
    from_: str | None = None
    to: str | None = None
    only: str | None = None  # single-stage (--stage)


class Run(BaseModel):
    run_id: str
    design: str
    flow: str
    config_hash: str = ""
    range: StageRange = Field(default_factory=StageRange)
    state: RunState = RunState.RUNNING
    started_utc: datetime | None = None
    ended_utc: datetime | None = None
    git_sha: str = ""
    flow_sha: str = ""
    host: str = ""
    user: str = ""
    stages: list[StageInstance] = Field(default_factory=list)
    parent_run: str | None = None
    label: str | None = None


class Checkpoint(BaseModel):
    id: str
    design: str
    stage: str
    run_id: str
    fingerprint: str = ""
    db_format: DbFormat = DbFormat.DEF_ONLY
    primary: ArtifactRef | None = None
    exchange: list[ArtifactRef] = Field(default_factory=list)
    tool_version: str = ""
    parent: str | None = None
    created_utc: datetime | None = None
