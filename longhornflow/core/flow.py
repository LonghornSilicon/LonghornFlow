"""Flow compiler & DAG (PLAN.md §2, §4).

Turns a `ResolvedConfig`'s flow definition into a validated `FlowGraph`, computes the target
stage set for a `--from/--to/--stage` range, and topologically orders it into execution waves.
Validation is fail-fast at compile time (cycles, dangling `needs`, missing producers) — before
any tool launches.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from longhornflow.core.config import ResolvedConfig
from longhornflow.core.models import Edge, EdgeKind, Flow, StageDef


class FlowError(Exception):
    """Raised on a structurally invalid flow (fail-fast at compile time)."""


@dataclass
class Stage:
    """A compiled DAG node (a StageDef plus resolved adapter/edges)."""

    defn: StageDef
    adapter: str
    needs: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.defn.name


@dataclass
class FlowGraph:
    name: str
    stages: dict[str, Stage]
    edges: list[Edge]

    # ── construction ──────────────────────────────────────────────────────
    @classmethod
    def from_flow(cls, flow: Flow, adapter_override: str | None = None) -> FlowGraph:
        stages: dict[str, Stage] = {}
        for sd in flow.stages:
            adapter = adapter_override or sd.adapter
            stages[sd.name] = Stage(defn=sd, adapter=adapter, needs=list(sd.needs))
        edges = list(flow.edges)
        if not edges:  # infer HARD edges from `needs`
            for s in stages.values():
                for need in s.needs:
                    edges.append(Edge(src=need, dst=s.name, kind=EdgeKind.HARD))
        return cls(name=flow.name, stages=stages, edges=edges)

    # ── ordering ──────────────────────────────────────────────────────────
    def _predecessors(self, name: str) -> list[str]:
        return [e.src for e in edges_to(self.edges, name) if e.kind == EdgeKind.HARD]

    def topo_order(self, subset: set[str] | None = None) -> list[str]:
        """Kahn topological sort over `subset` (or the whole graph)."""
        names = set(self.stages) if subset is None else set(subset)
        indeg = {n: 0 for n in names}
        adj: dict[str, list[str]] = {n: [] for n in names}
        for e in self.edges:
            if e.kind != EdgeKind.HARD or e.src not in names or e.dst not in names:
                continue
            indeg[e.dst] += 1
            adj[e.src].append(e.dst)
        queue = deque(sorted(n for n in names if indeg[n] == 0))
        order: list[str] = []
        while queue:
            n = queue.popleft()
            order.append(n)
            for m in sorted(adj[n]):
                indeg[m] -= 1
                if indeg[m] == 0:
                    queue.append(m)
        if len(order) != len(names):
            cyc = sorted(names - set(order))
            raise FlowError(f"cycle detected among stages: {', '.join(cyc)}")
        return order

    def waves(self, subset: set[str] | None = None) -> list[list[str]]:
        """Group a topological order into parallel waves (independent stages run together)."""
        names = set(self.stages) if subset is None else set(subset)
        self.topo_order(names)  # raises on cycle
        depth: dict[str, int] = {}
        for n in self.topo_order(names):
            preds = [p for p in self._predecessors(n) if p in names]
            depth[n] = 1 + max((depth[p] for p in preds), default=-1)
        out: list[list[str]] = []
        for n in sorted(names, key=lambda x: (depth[x], x)):
            while len(out) <= depth[n]:
                out.append([])
            out[depth[n]].append(n)
        return [sorted(w) for w in out if w]

    # ── range selection (--from / --to / --stage) ─────────────────────────
    def ancestors(self, name: str) -> set[str]:
        seen: set[str] = set()
        stack = list(self._predecessors(name))
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.add(n)
            stack.extend(self._predecessors(n))
        return seen

    def descendants(self, name: str) -> set[str]:
        children = {e.dst: None for e in self.edges if e.kind == EdgeKind.HARD}
        adj: dict[str, list[str]] = {n: [] for n in self.stages}
        for e in self.edges:
            if e.kind == EdgeKind.HARD:
                adj.setdefault(e.src, []).append(e.dst)
        seen: set[str] = set()
        stack = list(adj.get(name, []))
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.add(n)
            stack.extend(adj.get(n, []))
        return seen

    def select_range(
        self, from_: str | None, to: str | None, only: str | None
    ) -> set[str]:
        """Compute the target stage set for a run request (PLAN.md §10.2)."""
        if only:
            self._require(only)
            return {only}
        if from_:
            self._require(from_)
        if to:
            self._require(to)
        if from_ and to:
            # stages on a path from `from_` to `to`: descendants(from_)∪{from_} ∩ ancestors(to)∪{to}
            lo = self.descendants(from_) | {from_}
            hi = self.ancestors(to) | {to}
            sel = lo & hi
            if not sel:
                raise FlowError(f"no path from '{from_}' to '{to}'")
            return sel
        if from_:
            return self.descendants(from_) | {from_}
        if to:
            return self.ancestors(to) | {to}
        return set(self.stages)  # whole flow

    def _require(self, name: str) -> None:
        if name not in self.stages:
            raise FlowError(
                f"unknown stage '{name}' (have: {', '.join(sorted(self.stages))})"
            )


def edges_to(edges: list[Edge], dst: str) -> list[Edge]:
    return [e for e in edges if e.dst == dst]


# ─────────────────────────────────────────────────────────────────────────────
# Compiler + validation
# ─────────────────────────────────────────────────────────────────────────────


class FlowCompiler:
    def compile(self, cfg: ResolvedConfig, adapter_override: str | None = None) -> FlowGraph:
        graph = FlowGraph.from_flow(cfg.flow, adapter_override)
        self.validate(graph)
        return graph

    def validate(self, graph: FlowGraph) -> None:
        names = set(graph.stages)
        # 1. every `needs` references a real stage
        for s in graph.stages.values():
            for need in s.needs:
                if need not in names:
                    raise FlowError(
                        f"stage '{s.name}' needs undefined stage '{need}'"
                    )
            if not s.adapter:
                raise FlowError(f"stage '{s.name}' has no adapter")
        # 2. acyclic (raises FlowError on cycle)
        graph.topo_order()
        # 3. every consumed artifact has a producer somewhere upstream (advisory: warn-as-error
        #    only when no stage produces it at all)
        produced = {a for s in graph.stages.values() for a in s.defn.produces}
        for s in graph.stages.values():
            for art in s.defn.consumes:
                if art not in produced and not _is_external(art):
                    raise FlowError(
                        f"stage '{s.name}' consumes {art.value!r} but no stage produces it"
                    )


def _is_external(artifact) -> bool:
    """Artifacts supplied from outside the flow (RTL, constraints) need no producer."""
    from longhornflow.core.models import ArtifactKind

    return artifact in {ArtifactKind.RTL_FILELIST, ArtifactKind.SDC, ArtifactKind.UPF, ArtifactKind.LEF}
