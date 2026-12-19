"""Parse, validate, and hash dataset ``manifest.json`` files (Phase 2).

Reads authoritative metadata from ``manifest.json``, computes a deterministic
SHA-256 manifest hash for run records, and verifies files, column schemas,
Parquet footer row counts, and event sort ordering without copying raw data.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import pyarrow.parquet as pq

REQUIRED_TABLES: tuple[str, ...] = (
    "event_table",
    "file_node_table",
    "netflow_node_table",
    "subject_node_table",
)


class ManifestError(ValueError):
    """Raised when a dataset manifest is missing, malformed, or fails validation."""


@dataclass(frozen=True)
class TableManifest:
    """Authoritative metadata for one table inside ``manifest.json``."""

    name: str
    files: tuple[str, ...]
    order: str
    tie_order: str | None
    num_rows: int
    columns: tuple[tuple[str, str], ...]

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(col_name for col_name, _ in self.columns)


@dataclass(frozen=True)
class DatasetManifest:
    """Parsed representation of a dataset ``manifest.json`` file."""

    format_version: int
    database: str
    source: str | None
    collation: str | None
    exported_at: str | None
    tables: dict[str, TableManifest]
    manifest_hash: str


@dataclass(frozen=True)
class TableValidationResult:
    """Validation outcome for a single dataset table."""

    table: str
    manifest_rows: int
    parquet_rows: int
    num_files: int
    columns_match: bool
    missing_columns: tuple[str, ...]
    extra_columns: tuple[str, ...]


@dataclass(frozen=True)
class OrderValidationResult:
    """Timestamp and tie-break ordering verification over ``event_table``."""

    declared_order: str
    declared_tie_order: str | None
    checked_files: int
    out_of_order_timestamps: int
    cross_file_timestamp_inversions: int
    out_of_order_tie_uuids: int


@dataclass(frozen=True)
class ManifestValidationReport:
    """Combined manifest-vs-Parquet validation summary."""

    dataset: str
    manifest_hash: str
    tables: dict[str, TableValidationResult]
    order: OrderValidationResult
    ok: bool


def compute_manifest_hash(raw_manifest: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 hash of a parsed manifest dictionary.

    Args:
        raw_manifest: Parsed JSON object from ``manifest.json``.

    Returns:
        64-character lowercase SHA-256 hex digest of canonical JSON.

    Complexity:
        O(S) time and space in the serialized manifest size S.
    """
    canonical = json.dumps(raw_manifest, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_manifest(dataset_dir: Path) -> DatasetManifest:
    """Parse and validate the structure of ``<dataset_dir>/manifest.json``.

    Args:
        dataset_dir: Directory containing ``manifest.json``.

    Returns:
        Validated :class:`DatasetManifest` with deterministic ``manifest_hash``.

    Raises:
        ManifestError: If the file is missing, invalid JSON, or missing required keys.

    Complexity:
        O(S) time and space in manifest file size S.
    """
    manifest_path = dataset_dir / "manifest.json"
    if not manifest_path.is_file():
        raise ManifestError(f"Manifest file not found: {manifest_path}")

    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"Failed to read manifest {manifest_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ManifestError(f"Manifest root must be a JSON object: {manifest_path}")

    for required_key in ("format_version", "database", "tables"):
        if required_key not in raw:
            raise ManifestError(f"Manifest missing required field {required_key!r}")

    tables_raw = raw["tables"]
    if not isinstance(tables_raw, dict):
        raise ManifestError("Manifest field 'tables' must be a JSON object")

    missing_tables = [name for name in REQUIRED_TABLES if name not in tables_raw]
    if missing_tables:
        raise ManifestError(f"Manifest missing required tables: {missing_tables}")

    tables: dict[str, TableManifest] = {}
    for name, meta in tables_raw.items():
        if not isinstance(meta, dict):
            raise ManifestError(f"Table metadata for {name!r} must be an object")
        files_raw = meta.get("files")
        cols_raw = meta.get("columns")
        if not isinstance(files_raw, list) or not files_raw:
            raise ManifestError(f"Table {name!r} must declare a non-empty 'files' list")
        if not isinstance(cols_raw, list) or not cols_raw:
            raise ManifestError(f"Table {name!r} must declare a non-empty 'columns' list")
        columns = tuple((str(c[0]), str(c[1])) for c in cols_raw)
        tables[str(name)] = TableManifest(
            name=str(name),
            files=tuple(str(f) for f in files_raw),
            order=str(meta.get("order", "physical")),
            tie_order=str(meta["tie_order"]) if meta.get("tie_order") is not None else None,
            num_rows=int(meta["num_rows"]),
            columns=columns,
        )

    return DatasetManifest(
        format_version=int(raw["format_version"]),
        database=str(raw["database"]),
        source=str(raw["source"]) if raw.get("source") is not None else None,
        collation=str(raw["collation"]) if raw.get("collation") is not None else None,
        exported_at=str(raw["exported_at"]) if raw.get("exported_at") is not None else None,
        tables=tables,
        manifest_hash=compute_manifest_hash(raw),
    )


def _check_event_order(
    con: duckdb.DuckDBPyConnection,
    dataset_dir: Path,
    event_table: TableManifest,
) -> OrderValidationResult:
    """Verify event sort ordering per file and across consecutive files via DuckDB."""
    out_of_order_ts = 0
    cross_file_inversions = 0
    out_of_order_tie_uuids = 0
    prev_file_max_ts: int | None = None

    requires_ts_order = "timestamp_rec" in event_table.order
    requires_uuid_tie = "event_uuid" in event_table.order
    upper_tie = event_table.tie_order == "uuid_upper"

    for filename in event_table.files:
        file_path = (dataset_dir / event_table.name / filename).as_posix()
        uuid_expr = "upper(event_uuid)" if upper_tie else "event_uuid"
        query = f"""
            WITH ordered AS (
                SELECT
                    timestamp_rec AS ts,
                    lag(timestamp_rec) OVER () AS prev_ts,
                    {uuid_expr} AS uid,
                    lag({uuid_expr}) OVER () AS prev_uid
                FROM read_parquet(?)
            )
            SELECT
                min(ts) AS min_ts,
                max(ts) AS max_ts,
                coalesce(sum(CASE WHEN prev_ts IS NOT NULL AND ts < prev_ts THEN 1 ELSE 0 END), 0),
                coalesce(sum(
                    CASE
                        WHEN prev_ts IS NOT NULL AND ts = prev_ts
                             AND prev_uid IS NOT NULL AND uid IS NOT NULL
                             AND uid < prev_uid
                        THEN 1 ELSE 0
                    END
                ), 0)
            FROM ordered
        """
        row = con.execute(query, [file_path]).fetchone()
        if row is None:
            continue
        min_ts, max_ts, file_ts_inv, file_uuid_inv = row
        if requires_ts_order:
            out_of_order_ts += int(file_ts_inv)
            if (
                prev_file_max_ts is not None
                and min_ts is not None
                and int(min_ts) < prev_file_max_ts
            ):
                cross_file_inversions += 1
        if requires_uuid_tie:
            out_of_order_tie_uuids += int(file_uuid_inv)
        if max_ts is not None:
            prev_file_max_ts = (
                int(max_ts) if prev_file_max_ts is None else max(prev_file_max_ts, int(max_ts))
            )

    return OrderValidationResult(
        declared_order=event_table.order,
        declared_tie_order=event_table.tie_order,
        checked_files=len(event_table.files),
        out_of_order_timestamps=out_of_order_ts,
        cross_file_timestamp_inversions=cross_file_inversions,
        out_of_order_tie_uuids=out_of_order_tie_uuids,
    )


def validate_manifest(
    dataset_dir: Path,
    con: duckdb.DuckDBPyConnection,
    *,
    check_order: bool = True,
) -> ManifestValidationReport:
    """Validate Parquet files on disk against ``manifest.json``.

    Checks file existence, exact column names, footer row counts, and optionally
    event timestamp/UUID sort order via DuckDB.

    Args:
        dataset_dir: Directory containing ``manifest.json`` and table folders.
        con: Open DuckDB connection configured with memory/temp limits.
        check_order: Whether to scan ``event_table`` files for order verification.

    Returns:
        :class:`ManifestValidationReport` summarizing all checks.

    Raises:
        ManifestError: If any declared Parquet file is missing or unreadable.

    Complexity:
        O(F) for metadata checks; O(E) streaming scan in DuckDB when ``check_order=True``.
    """
    manifest = load_manifest(dataset_dir)
    table_results: dict[str, TableValidationResult] = {}
    all_ok = True

    for table_name, table_meta in manifest.tables.items():
        actual_rows = 0
        expected_cols = set(table_meta.column_names)
        missing_cols_union: set[str] = set()
        extra_cols_union: set[str] = set()

        for filename in table_meta.files:
            parquet_path = dataset_dir / table_name / filename
            if not parquet_path.is_file():
                raise ManifestError(f"Declared Parquet file missing: {parquet_path}")
            parquet_file = pq.ParquetFile(parquet_path)
            actual_rows += parquet_file.metadata.num_rows
            actual_cols = set(parquet_file.schema_arrow.names)
            missing_cols_union.update(expected_cols - actual_cols)
            extra_cols_union.update(actual_cols - expected_cols)

        columns_match = not missing_cols_union and not extra_cols_union
        row_match = actual_rows == table_meta.num_rows
        if not columns_match or not row_match:
            all_ok = False

        table_results[table_name] = TableValidationResult(
            table=table_name,
            manifest_rows=table_meta.num_rows,
            parquet_rows=actual_rows,
            num_files=len(table_meta.files),
            columns_match=columns_match,
            missing_columns=tuple(sorted(missing_cols_union)),
            extra_columns=tuple(sorted(extra_cols_union)),
        )

    event_meta = manifest.tables["event_table"]
    if check_order:
        order_result = _check_event_order(con, dataset_dir, event_meta)
    else:
        order_result = OrderValidationResult(
            declared_order=event_meta.order,
            declared_tie_order=event_meta.tie_order,
            checked_files=0,
            out_of_order_timestamps=0,
            cross_file_timestamp_inversions=0,
            out_of_order_tie_uuids=0,
        )

    if order_result.out_of_order_timestamps > 0 or order_result.cross_file_timestamp_inversions > 0:
        all_ok = False

    return ManifestValidationReport(
        dataset=manifest.database,
        manifest_hash=manifest.manifest_hash,
        tables=table_results,
        order=order_result,
        ok=all_ok,
    )
