"""DuckDB views over raw Parquet tables with canonical column names (Phase 2).

Reads Parquet files strictly in place (zero copies) with configured memory
limits, an on-disk spill temp directory, column projection, and per-day file
pruning.
"""

from __future__ import annotations

import re
from pathlib import Path

import duckdb

from provchain.data.manifest import DatasetManifest
from provchain.data.schema import DatasetSchemaConfig

_DAY_FILE_RE = re.compile(r"^part-(?P<day>\d{4}-\d{2}-\d{2})\.parquet$")


def _quote_ident(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _quote_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def open_duckdb(
    *,
    memory_limit: str = "8GB",
    temp_dir: Path | None = None,
    threads: int | None = None,
    database: Path | None = None,
    read_only: bool = False,
) -> duckdb.DuckDBPyConnection:
    """Open a configured DuckDB connection with explicit memory limit and spill directory.

    Args:
        memory_limit: DuckDB memory limit string (e.g., ``'8GB'``).
        temp_dir: Optional on-disk spill directory for out-of-core execution.
        threads: Optional DuckDB worker thread limit.
        database: Optional DuckDB file path; ``None`` opens an in-memory engine.
        read_only: Whether to open an existing database file read-only.

    Returns:
        Configured :class:`duckdb.DuckDBPyConnection`.

    Complexity:
        O(1) time and space.
    """
    target = ":memory:" if database is None else str(database)
    con = duckdb.connect(database=target, read_only=read_only)
    if not read_only:
        con.execute(f"SET memory_limit = {_quote_literal(memory_limit)}")
        if temp_dir is not None:
            temp_dir.mkdir(parents=True, exist_ok=True)
            con.execute(f"SET temp_directory = {_quote_literal(temp_dir.as_posix())}")
        if threads is not None:
            con.execute(f"SET threads = {int(threads)}")
    return con


def extract_day_from_filename(filename: str) -> str | None:
    """Extract ``YYYY-MM-DD`` from a daily partition filename if present."""
    match = _DAY_FILE_RE.match(filename)
    return match.group("day") if match is not None else None


def list_available_days(manifest: DatasetManifest) -> list[str]:
    """Return sorted UTC day strings present in ``event_table`` partition filenames."""
    days: list[str] = []
    for filename in manifest.tables["event_table"].files:
        day = extract_day_from_filename(filename)
        if day is not None:
            days.append(day)
    return sorted(set(days))


def _parquet_list_sql(paths: list[Path]) -> str:
    quoted = ", ".join(_quote_literal(path.as_posix()) for path in paths)
    return f"[{quoted}]"


def _select_projected(columns: dict[str, str], ordered_keys: tuple[str, ...]) -> str:
    parts: list[str] = []
    for canonical in ordered_keys:
        raw_col = columns.get(canonical)
        if raw_col is None:
            parts.append(f"NULL::VARCHAR AS {_quote_ident(canonical)}")
        else:
            parts.append(f"{_quote_ident(raw_col)} AS {_quote_ident(canonical)}")
    return ", ".join(parts)


def register_dataset_views(
    con: duckdb.DuckDBPyConnection,
    dataset_dir: Path,
    manifest: DatasetManifest,
    schema_cfg: DatasetSchemaConfig,
    *,
    days: list[str] | None = None,
) -> list[Path]:
    """Create canonical DuckDB views over a dataset's Parquet files in place.

    Views created:
      - ``raw_events`` (with ``event_day`` derived from partition filename or timestamp)
      - ``file_nodes``
      - ``subject_nodes``
      - ``netflow_nodes``
      - ``all_nodes`` (union of ``node_id``, ``index_id``, ``node_type``)

    Args:
        con: Open writable DuckDB connection.
        dataset_dir: Root path of the dataset containing Parquet folders.
        manifest: Parsed :class:`DatasetManifest`.
        schema_cfg: Discovered :class:`DatasetSchemaConfig`.
        days: Optional list of ``YYYY-MM-DD`` days for per-day file pruning.

    Returns:
        List of selected event Parquet file paths.

    Raises:
        FileNotFoundError: If no event files match the requested ``days`` filter.

    Complexity:
        O(F) to register SQL views (zero data copied).
    """
    event_meta = manifest.tables["event_table"]
    day_filter = set(days) if days is not None else None
    event_files: list[Path] = []
    for filename in event_meta.files:
        if day_filter is not None:
            file_day = extract_day_from_filename(filename)
            if file_day not in day_filter:
                continue
        event_files.append(dataset_dir / "event_table" / filename)

    if not event_files:
        raise FileNotFoundError(
            f"No event_table Parquet files found for dataset={manifest.database} days={days}"
        )

    event_cols = schema_cfg.event_table.columns
    src_col = _quote_ident(event_cols["src_node"])
    dst_col = _quote_ident(event_cols["dst_node"])
    op_col = _quote_ident(event_cols["operation"])
    uid_col = _quote_ident(event_cols["event_uuid"])
    ts_col = _quote_ident(event_cols["timestamp_rec"])
    src_idx = (
        _quote_ident(event_cols["src_index_id"])
        if "src_index_id" in event_cols
        else "NULL::VARCHAR"
    )
    dst_idx = (
        _quote_ident(event_cols["dst_index_id"])
        if "dst_index_id" in event_cols
        else "NULL::VARCHAR"
    )
    rec_id = _quote_ident(event_cols["record_id"]) if "record_id" in event_cols else "NULL::BIGINT"

    event_day_expr = (
        "coalesce("
        "nullif(regexp_extract(filename, 'part-([0-9]{4}-[0-9]{2}-[0-9]{2})\\.parquet', 1), ''), "
        f"strftime(make_timestamp_ns({ts_col}), '%Y-%m-%d')"
        ")"
    )
    con.execute(
        f"""
        CREATE OR REPLACE VIEW raw_events AS
        SELECT
            {src_col}::VARCHAR AS src_node,
            {src_idx}::VARCHAR AS src_index_id,
            {op_col}::VARCHAR AS operation,
            {dst_col}::VARCHAR AS dst_node,
            {dst_idx}::VARCHAR AS dst_index_id,
            {uid_col}::VARCHAR AS event_uuid,
            {ts_col}::BIGINT AS timestamp_rec,
            {rec_id}::BIGINT AS record_id,
            {event_day_expr} AS event_day
        FROM read_parquet({_parquet_list_sql(event_files)}, filename=true)
        """
    )

    node_specs: tuple[tuple[str, str, tuple[str, ...]], ...] = (
        (
            "file_node_table",
            "file_nodes",
            ("node_id", "node_uuid", "index_id", "hash_id", "path_name"),
        ),
        (
            "subject_node_table",
            "subject_nodes",
            ("node_id", "node_uuid", "index_id", "hash_id", "path_name", "cmdline"),
        ),
        (
            "netflow_node_table",
            "netflow_nodes",
            (
                "node_id",
                "node_uuid",
                "index_id",
                "hash_id",
                "remote_ip",
                "remote_port",
                "local_ip",
                "local_port",
            ),
        ),
    )

    for table_name, view_name, canonical_cols in node_specs:
        table_meta = manifest.tables[table_name]
        mapping = schema_cfg.node_tables[table_name]
        paths = [dataset_dir / table_name / fname for fname in table_meta.files]
        proj = _select_projected(mapping.columns, canonical_cols)
        node_type_lit = _quote_literal(mapping.node_type or table_name)
        con.execute(
            f"""
            CREATE OR REPLACE VIEW {view_name} AS
            SELECT {proj}, {node_type_lit}::VARCHAR AS node_type
            FROM read_parquet({_parquet_list_sql(paths)})
            """
        )

    # Preserve physical framework order in underlying node views; all_nodes is a lookup union.
    con.execute(
        """
        CREATE OR REPLACE VIEW all_nodes AS
        SELECT
            node_id::VARCHAR AS node_id,
            node_uuid::VARCHAR AS node_uuid,
            index_id::BIGINT AS index_id,
            node_type
        FROM file_nodes
        UNION ALL
        SELECT
            node_id::VARCHAR AS node_id,
            node_uuid::VARCHAR AS node_uuid,
            index_id::BIGINT AS index_id,
            node_type
        FROM subject_nodes
        UNION ALL
        SELECT
            node_id::VARCHAR AS node_id,
            node_uuid::VARCHAR AS node_uuid,
            index_id::BIGINT AS index_id,
            node_type
        FROM netflow_nodes
        """
    )
    return event_files
