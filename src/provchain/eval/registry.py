"""DuckDB results registry at ``artifacts/registry.duckdb`` (Section 9.6, Phases 3g/4).

Single-writer table schema:
    runs(run_id, dataset, method, config_hash, git_commit, data_manifest_hash,
         seed, status, started_at, finished_at, metrics_json, artifacts_path)

Readers (e.g. FastAPI) open explicit read-only connections; writes happen through
:func:`record_run` / :func:`update_run_status` in a short-lived writable connection.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import duckdb

RunStatus = Literal["OK", "FAILED", "NOT_RUN"]

DEFAULT_REGISTRY_PATH = Path("artifacts/registry.duckdb")

_CREATE_RUNS_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id VARCHAR PRIMARY KEY,
    dataset VARCHAR NOT NULL,
    method VARCHAR NOT NULL,
    config_hash VARCHAR NOT NULL,
    git_commit VARCHAR NOT NULL,
    data_manifest_hash VARCHAR NOT NULL,
    seed INTEGER NOT NULL,
    status VARCHAR NOT NULL CHECK (status IN ('OK', 'FAILED', 'NOT_RUN')),
    started_at VARCHAR NOT NULL,
    finished_at VARCHAR,
    metrics_json VARCHAR NOT NULL,
    artifacts_path VARCHAR NOT NULL
)
"""


@dataclass(frozen=True)
class RunRecord:
    """One row in the Section 9.6 ``runs`` results registry."""

    run_id: str
    dataset: str
    method: str
    config_hash: str
    git_commit: str
    data_manifest_hash: str
    seed: int
    status: RunStatus
    started_at: str
    finished_at: str | None
    metrics: dict[str, Any]
    artifacts_path: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "dataset": self.dataset,
            "method": self.method,
            "config_hash": self.config_hash,
            "git_commit": self.git_commit,
            "data_manifest_hash": self.data_manifest_hash,
            "seed": self.seed,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "metrics": self.metrics,
            "artifacts_path": self.artifacts_path,
        }


def init_registry(registry_path: Path = DEFAULT_REGISTRY_PATH) -> None:
    """Create the DuckDB registry file and ``runs`` table if absent."""
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(registry_path), read_only=False)
    try:
        con.execute(_CREATE_RUNS_SQL)
    finally:
        con.close()


def record_run(record: RunRecord, registry_path: Path = DEFAULT_REGISTRY_PATH) -> None:
    """Insert or replace one run row in the results registry."""
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(registry_path), read_only=False)
    try:
        con.execute(_CREATE_RUNS_SQL)
        con.execute(
            """
            INSERT OR REPLACE INTO runs (
                run_id, dataset, method, config_hash, git_commit,
                data_manifest_hash, seed, status, started_at, finished_at,
                metrics_json, artifacts_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                record.run_id,
                record.dataset,
                record.method,
                record.config_hash,
                record.git_commit,
                record.data_manifest_hash,
                record.seed,
                record.status,
                record.started_at,
                record.finished_at,
                json.dumps(record.metrics, sort_keys=True),
                record.artifacts_path,
            ],
        )
    finally:
        con.close()


def _row_to_record(row: tuple[Any, ...]) -> RunRecord:
    return RunRecord(
        run_id=str(row[0]),
        dataset=str(row[1]),
        method=str(row[2]),
        config_hash=str(row[3]),
        git_commit=str(row[4]),
        data_manifest_hash=str(row[5]),
        seed=int(row[6]),
        status=str(row[7]),  # type: ignore[arg-type]
        started_at=str(row[8]),
        finished_at=str(row[9]) if row[9] is not None else None,
        metrics=json.loads(str(row[10])),
        artifacts_path=str(row[11]),
    )


def list_runs(
    registry_path: Path = DEFAULT_REGISTRY_PATH,
    *,
    dataset: str | None = None,
    status: RunStatus | None = None,
) -> list[RunRecord]:
    """Read runs using a read-only DuckDB connection (returns ``[]`` if registry missing)."""
    if not registry_path.is_file():
        return []
    con = duckdb.connect(str(registry_path), read_only=True)
    try:
        clauses: list[str] = []
        params: list[Any] = []
        if dataset is not None:
            clauses.append("dataset = ?")
            params.append(dataset)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = con.execute(
            f"""
            SELECT run_id, dataset, method, config_hash, git_commit,
                   data_manifest_hash, seed, status, started_at, finished_at,
                   metrics_json, artifacts_path
            FROM runs
            {where_sql}
            ORDER BY started_at DESC, run_id ASC
            """,
            params,
        ).fetchall()
        return [_row_to_record(r) for r in rows]
    finally:
        con.close()


def get_run(
    run_id: str,
    registry_path: Path = DEFAULT_REGISTRY_PATH,
) -> RunRecord | None:
    """Fetch a single run record using a read-only DuckDB connection."""
    if not registry_path.is_file():
        return None
    con = duckdb.connect(str(registry_path), read_only=True)
    try:
        row = con.execute(
            """
            SELECT run_id, dataset, method, config_hash, git_commit,
                   data_manifest_hash, seed, status, started_at, finished_at,
                   metrics_json, artifacts_path
            FROM runs
            WHERE run_id = ?
            """,
            [run_id],
        ).fetchone()
        return _row_to_record(row) if row is not None else None
    finally:
        con.close()


def delete_run(
    run_id: str,
    registry_path: Path = DEFAULT_REGISTRY_PATH,
) -> bool:
    """Remove a run row from the results registry; return True if a row existed."""
    if not registry_path.is_file():
        return False
    con = duckdb.connect(str(registry_path), read_only=False)
    try:
        existing = con.execute("SELECT 1 FROM runs WHERE run_id = ?", [run_id]).fetchone()
        if existing is None:
            return False
        con.execute("DELETE FROM runs WHERE run_id = ?", [run_id])
        return True
    finally:
        con.close()
