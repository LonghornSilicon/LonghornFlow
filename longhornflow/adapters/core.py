"""Core (native) adapter — stages that run in-process with no tool subprocess.

`import` collects the design's RTL sources into a canonical filelist artifact. It is the flow's
external boundary: everything downstream consumes artifacts, never raw design files.
"""

from __future__ import annotations

from pathlib import Path

from longhornflow.core.models import DbFormat, ToolFamily
from longhornflow.adapters.base import AdapterError, StageContext, ToolAdapter


class CoreAdapter(ToolAdapter):
    name = "core"
    tool_family = ToolFamily.META
    binary = ""
    default_pin = "lhsflow-native"
    db_format = DbFormat.DEF_ONLY
    native = True
    specs = []

    def command(self, ctx: StageContext, script: Path) -> list[str]:
        raise AdapterError("core adapter runs natively; it has no command")

    @staticmethod
    def resolve_sources(design_dir: Path, rtl_sources: list) -> list[Path]:
        """Resolve a design's SourceSpecs (file/glob/filelist) to concrete RTL paths."""
        files: list[Path] = []
        for src in rtl_sources:
            if src.file:
                files.append((design_dir / src.file).resolve())
            elif src.glob:
                files.extend(sorted(design_dir.glob(src.glob)))
            elif src.filelist:
                fl = (design_dir / src.filelist).resolve()
                files.extend(
                    (fl.parent / line.strip()).resolve()
                    for line in fl.read_text().splitlines()
                    if line.strip() and not line.startswith(("#", "//"))
                )
        return files

    def run_native(self, ctx: StageContext, design_dir: Path, rtl_sources: list) -> int:
        """Execute the stage in-process. Currently implements `import` (kind=import)."""
        if ctx.kind != "import":
            raise AdapterError(f"core adapter cannot run stage kind '{ctx.kind}'")
        files = self.resolve_sources(design_dir, rtl_sources)
        missing = [f for f in files if not f.is_file()]
        if not files or missing:
            detail = f"missing: {', '.join(map(str, missing))}" if missing else "no sources"
            raise AdapterError(f"import: RTL source resolution failed ({detail})")
        # The filelist embeds the combined source-content hash, so the *artifact* changes when
        # any RTL file changes — downstream fingerprints invalidate through content, not paths.
        from longhornflow.core.provenance import file_sha256, hash_obj

        combined = hash_obj([file_sha256(f) for f in files])
        ctx.out_dir.mkdir(parents=True, exist_ok=True)
        out = ctx.out_dir / f"{ctx.design}.f"
        out.write_text(
            f"// lhsflow source-set {combined}\n" + "".join(f"{f}\n" for f in files)
        )
        ctx.reports_dir.mkdir(parents=True, exist_ok=True)
        (ctx.reports_dir / "import.rpt").write_text(
            f"RTL files imported : {len(files)}\n"
        )
        return 0
