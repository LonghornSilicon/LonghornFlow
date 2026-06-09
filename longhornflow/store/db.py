"""Metadata database — schema + migrations (PLAN.md §8.2).

The DB is an *index* over on-disk manifests, fully rebuildable via `reindex` (M2+). M0 ships the
schema, a forward-only migration runner, and a thin connection wrapper. SQLite for dev; the same
DDL targets Postgres for team scale.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 1

# Forward-only migrations. Each entry is (version, list_of_statements). Append, never edit.
MIGRATIONS: list[tuple[int, list[str]]] = [
    (
        1,
        [
            """CREATE TABLE IF NOT EXISTS design (
                name TEXT PRIMARY KEY, top_module TEXT, technology TEXT, flow TEXT,
                created_utc TEXT, owners TEXT, tags TEXT)""",
            """CREATE TABLE IF NOT EXISTS technology (
                name TEXT PRIMARY KEY, node_nm INTEGER, foundry TEXT, pdk_root TEXT,
                available INTEGER, fallback TEXT, meta TEXT)""",
            """CREATE TABLE IF NOT EXISTS run (
                run_id TEXT PRIMARY KEY, design TEXT REFERENCES design(name),
                flow TEXT, config_hash TEXT, range_from TEXT, range_to TEXT, state TEXT,
                started_utc TEXT, ended_utc TEXT, git_sha TEXT, flow_sha TEXT, host TEXT,
                user TEXT, parent_run TEXT REFERENCES run(run_id), label TEXT)""",
            """CREATE TABLE IF NOT EXISTS stage_instance (
                id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT REFERENCES run(run_id),
                stage TEXT, kind TEXT, state TEXT, fingerprint TEXT, cached_from TEXT,
                rundir TEXT, started_utc TEXT, ended_utc TEXT, rc INTEGER, adapter TEXT,
                tool_version TEXT, host TEXT, threads INTEGER, seed INTEGER, wall_sec REAL,
                cpu_sec REAL, peak_rss_gb REAL, license_wait_sec REAL,
                UNIQUE(run_id, stage))""",
            """CREATE TABLE IF NOT EXISTS metric (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                stage_id INTEGER REFERENCES stage_instance(id),
                scenario TEXT, key TEXT, value REAL, value_str TEXT, unit TEXT,
                direction TEXT, source TEXT)""",
            "CREATE INDEX IF NOT EXISTS idx_metric_lookup ON metric(stage_id, scenario, key)",
            """CREATE TABLE IF NOT EXISTS artifact (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                stage_id INTEGER REFERENCES stage_instance(id),
                kind TEXT, path TEXT, sha256 TEXT, bytes INTEGER, role TEXT)""",
            "CREATE INDEX IF NOT EXISTS idx_artifact_hash ON artifact(sha256)",
            """CREATE TABLE IF NOT EXISTS checkpoint (
                id TEXT PRIMARY KEY, design TEXT, stage TEXT, run_id TEXT, fingerprint TEXT,
                db_format TEXT, primary_sha TEXT, tool_version TEXT,
                parent TEXT REFERENCES checkpoint(id), created_utc TEXT)""",
            """CREATE TABLE IF NOT EXISTS check_result (
                id INTEGER PRIMARY KEY AUTOINCREMENT, stage_id INTEGER, name TEXT,
                metric_key TEXT, op TEXT, threshold REAL, actual REAL, severity TEXT,
                passed INTEGER)""",
            """CREATE TABLE IF NOT EXISTS fingerprint_cache (
                fingerprint TEXT PRIMARY KEY, stage TEXT, design TEXT, run_id TEXT,
                checkpoint_id TEXT, created_utc TEXT)""",
        ],
    ),
]


class Database:
    """Thin SQLite wrapper that owns schema creation + migration."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._ensure_version_table()

    def _ensure_version_table(self) -> None:
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version INTEGER PRIMARY KEY, applied_utc TEXT DEFAULT CURRENT_TIMESTAMP)"
        )
        self.conn.commit()

    def current_version(self) -> int:
        row = self.conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
        return row["v"] or 0

    def migrate(self) -> int:
        """Apply all pending migrations. Returns the resulting schema version."""
        applied = self.current_version()
        for version, statements in MIGRATIONS:
            if version <= applied:
                continue
            for stmt in statements:
                self.conn.execute(stmt)
            self.conn.execute(
                "INSERT INTO schema_migrations(version) VALUES (?)", (version,)
            )
            self.conn.commit()
            applied = version
        return applied

    def tables(self) -> list[str]:
        rows = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        return [r["name"] for r in rows]

    def close(self) -> None:
        self.conn.close()


def open_db(path: Path) -> Database:
    """Open (creating if needed) and migrate the metadata DB to the latest schema."""
    db = Database(path)
    db.migrate()
    return db
