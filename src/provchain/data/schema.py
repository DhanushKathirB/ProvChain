"""Discover node-table and event-table schemas from manifests (Phase 2).

Maps dataset-specific Parquet column names to canonical ProvChain fields
without hardcoding unverified names, fails loudly on missing required fields,
verifies information-flow edge direction from observed events, and writes
``configs/datasets/<name>.yaml``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

import duckdb
import yaml

from provchain.data.manifest import DatasetManifest

OSFamily = Literal["freebsd", "linux", "android", "windows"]

# Ordered alias candidates for discovering canonical fields from manifests.
_EVENT_ALIASES: dict[str, tuple[str, ...]] = {
    "src_node": ("src_node", "src_uuid", "source_node"),
    "dst_node": ("dst_node", "dst_uuid", "target_node"),
    "src_index_id": ("src_index_id",),
    "dst_index_id": ("dst_index_id",),
    "operation": ("operation", "op", "edge_type", "event_type"),
    "event_uuid": ("event_uuid", "uuid", "event_id"),
    "timestamp_rec": ("timestamp_rec", "timestamp", "ts"),
    "record_id": ("_id", "id"),
}

_REQUIRED_EVENT_FIELDS: tuple[str, ...] = (
    "src_node",
    "dst_node",
    "operation",
    "event_uuid",
    "timestamp_rec",
)

_NODE_ALIASES: dict[str, dict[str, tuple[str, ...]]] = {
    "file_node_table": {
        "node_id": ("hash_id", "node_uuid", "node_id"),
        "node_uuid": ("node_uuid",),
        "index_id": ("index_id",),
        "hash_id": ("hash_id",),
        "path_name": ("path", "name", "file_path"),
    },
    "subject_node_table": {
        "node_id": ("hash_id", "node_uuid", "node_id"),
        "node_uuid": ("node_uuid",),
        "index_id": ("index_id",),
        "hash_id": ("hash_id",),
        "path_name": ("path", "name", "exe", "image_path"),
        "cmdline": ("cmd", "cmdline", "command_line"),
    },
    "netflow_node_table": {
        "node_id": ("hash_id", "node_uuid", "node_id"),
        "node_uuid": ("node_uuid",),
        "index_id": ("index_id",),
        "hash_id": ("hash_id",),
        "remote_ip": ("dst_addr", "remote_ip", "remote_addr"),
        "remote_port": ("dst_port", "remote_port"),
        "local_ip": ("src_addr", "local_ip", "local_addr"),
        "local_port": ("src_port", "local_port"),
    },
}

_REQUIRED_NODE_FIELDS: dict[str, tuple[str, ...]] = {
    "file_node_table": ("node_id",),
    "subject_node_table": ("node_id",),
    "netflow_node_table": ("node_id",),
}

_DEFAULT_OS_FAMILY: dict[str, OSFamily] = {
    "cadets_e3": "freebsd",
    "cadets_e5": "freebsd",
    "theia_e3": "linux",
    "theia_e5": "linux",
    "trace_e3": "linux",
    "trace_e5": "linux",
    "clearscope_e3": "android",
    "clearscope_e5": "android",
    "fivedirections_e3": "windows",
    "fivedirections_e5": "windows",
    "optc_051": "windows",
    "optc_201": "windows",
    "optc_501": "windows",
    "optc_h051": "windows",
    "optc_h201": "windows",
    "optc_h501": "windows",
    "atlasv2_edr": "windows",
}

NODE_TYPE_BY_TABLE: dict[str, str] = {
    "file_node_table": "file",
    "subject_node_table": "subject",
    "netflow_node_table": "netflow",
}


class SchemaError(ValueError):
    """Raised when required canonical fields cannot be mapped or edge direction mismatches."""


@dataclass(frozen=True)
class TableSchemaMapping:
    """Canonical-to-raw column mapping discovered for one Parquet table."""

    table: str
    node_type: str | None
    columns: dict[str, str]
    extra_columns: tuple[str, ...]
    raw_types: dict[str, str]


@dataclass(frozen=True)
class EdgeDirectionCheck:
    """Empirical check confirming information-flow edge direction."""

    operation: str
    expected_src_type: str
    expected_dst_type: str
    total_checked: int
    matching_count: int
    reversed_count: int
    other_count: int
    confirmed: bool


@dataclass(frozen=True)
class DatasetSchemaConfig:
    """Complete discovered schema mapping written to ``configs/datasets/<name>.yaml``."""

    dataset: str
    manifest_hash: str
    os_family: OSFamily
    edge_direction: str
    event_table: TableSchemaMapping
    node_tables: dict[str, TableSchemaMapping]


def infer_os_family(dataset: str, explicit: OSFamily | None = None) -> OSFamily:
    """Resolve the OS family for a dataset's entity abstraction rules."""
    if explicit is not None:
        return explicit
    key = dataset.lower()
    if key in _DEFAULT_OS_FAMILY:
        return _DEFAULT_OS_FAMILY[key]
    raise SchemaError(
        f"Cannot infer OS family for unknown dataset {dataset!r}; pass os_family explicitly."
    )


def _map_columns(
    table_name: str,
    raw_columns: tuple[tuple[str, str], ...],
    aliases: dict[str, tuple[str, ...]],
    required: tuple[str, ...],
    node_type: str | None,
) -> TableSchemaMapping:
    raw_names = [name for name, _ in raw_columns]
    raw_lookup = {name.lower(): name for name in raw_names}
    raw_types = {name: col_type for name, col_type in raw_columns}

    mapped: dict[str, str] = {}
    used_raw: set[str] = set()
    for canonical, candidates in aliases.items():
        for candidate in candidates:
            actual = raw_lookup.get(candidate.lower())
            if actual is not None:
                mapped[canonical] = actual
                used_raw.add(actual)
                break

    missing = [field for field in required if field not in mapped]
    if missing:
        raise SchemaError(
            f"Table {table_name!r} is missing required canonical field(s): {missing}. "
            f"Discovered columns: {raw_names}"
        )

    extras = tuple(name for name in raw_names if name not in used_raw)
    return TableSchemaMapping(
        table=table_name,
        node_type=node_type,
        columns=mapped,
        extra_columns=extras,
        raw_types=raw_types,
    )


def discover_schema(
    manifest: DatasetManifest,
    *,
    os_family: OSFamily | None = None,
) -> DatasetSchemaConfig:
    """Discover canonical column mappings directly from a parsed manifest.

    Args:
        manifest: Parsed :class:`DatasetManifest`.
        os_family: Optional explicit OS family override.

    Returns:
        :class:`DatasetSchemaConfig` mapping raw columns to canonical names.

    Raises:
        SchemaError: If required canonical fields cannot be discovered.

    Complexity:
        O(C) time and space in the total number of columns C across all tables.
    """
    resolved_os = infer_os_family(manifest.database, explicit=os_family)
    event_meta = manifest.tables["event_table"]
    event_mapping = _map_columns(
        table_name="event_table",
        raw_columns=event_meta.columns,
        aliases=_EVENT_ALIASES,
        required=_REQUIRED_EVENT_FIELDS,
        node_type=None,
    )

    node_mappings: dict[str, TableSchemaMapping] = {}
    for table_name, aliases in _NODE_ALIASES.items():
        if table_name not in manifest.tables:
            raise SchemaError(f"Manifest missing required node table {table_name!r}")
        node_meta = manifest.tables[table_name]
        node_mappings[table_name] = _map_columns(
            table_name=table_name,
            raw_columns=node_meta.columns,
            aliases=aliases,
            required=_REQUIRED_NODE_FIELDS[table_name],
            node_type=NODE_TYPE_BY_TABLE[table_name],
        )

    return DatasetSchemaConfig(
        dataset=manifest.database,
        manifest_hash=manifest.manifest_hash,
        os_family=resolved_os,
        edge_direction="information_flow",
        event_table=event_mapping,
        node_tables=node_mappings,
    )


def verify_edge_direction(
    con: duckdb.DuckDBPyConnection,
    *,
    events_view: str = "raw_events",
    nodes_view: str = "all_nodes",
    sample_limit: int = 200_000,
) -> list[EdgeDirectionCheck]:
    """Verify information-flow edge direction on real ``EVENT_READ`` / ``EVENT_WRITE`` events.

    Args:
        con: DuckDB connection with ``events_view`` and ``nodes_view`` registered.
        events_view: Canonical events view name.
        nodes_view: Combined nodes view with ``node_id`` and ``node_type``.
        sample_limit: Maximum rows per operation sampled for direction confirmation.

    Returns:
        List of :class:`EdgeDirectionCheck` outcomes for observed read/write operations.

    Raises:
        SchemaError: If an observed read/write operation flows opposite to expected direction.

    Complexity:
        O(min(E, sample_limit)) join probes against indexed node-type lookup.
    """
    expectations = (
        ("EVENT_READ", "file", "subject"),
        ("EVENT_WRITE", "subject", "file"),
    )
    results: list[EdgeDirectionCheck] = []
    for op, expected_src, expected_dst in expectations:
        row = con.execute(
            f"""
            WITH sampled AS (
                SELECT src_node, dst_node
                FROM {events_view}
                WHERE operation = ?
                LIMIT ?
            ),
            typed AS (
                SELECT
                    s.node_type AS src_type,
                    d.node_type AS dst_type
                FROM sampled e
                LEFT JOIN {nodes_view} s ON e.src_node = s.node_id
                LEFT JOIN {nodes_view} d ON e.dst_node = d.node_id
            )
            SELECT
                count(*)::BIGINT,
                coalesce(sum(CASE WHEN src_type = ? AND dst_type = ? THEN 1 ELSE 0 END), 0)::BIGINT,
                coalesce(sum(CASE WHEN src_type = ? AND dst_type = ? THEN 1 ELSE 0 END), 0)::BIGINT
            FROM typed
            """,
            [op, sample_limit, expected_src, expected_dst, expected_dst, expected_src],
        ).fetchone()
        if row is None or int(row[0]) == 0:
            continue
        total, matching, reversed_cnt = int(row[0]), int(row[1]), int(row[2])
        other = total - matching - reversed_cnt
        confirmed = matching > reversed_cnt
        check = EdgeDirectionCheck(
            operation=op,
            expected_src_type=expected_src,
            expected_dst_type=expected_dst,
            total_checked=total,
            matching_count=matching,
            reversed_count=reversed_cnt,
            other_count=other,
            confirmed=confirmed,
        )
        results.append(check)
        if not confirmed:
            raise SchemaError(
                f"Edge direction mismatch for {op}: expected {expected_src}->{expected_dst}, "
                f"observed matching={matching}, reversed={reversed_cnt}, other={other}."
            )
    return results


def write_schema_config(schema_cfg: DatasetSchemaConfig, output_path: Path) -> Path:
    """Serialize discovered schema configuration to ``configs/datasets/<name>.yaml``."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "dataset": schema_cfg.dataset,
        "manifest_hash": schema_cfg.manifest_hash,
        "os_family": schema_cfg.os_family,
        "edge_direction": schema_cfg.edge_direction,
        "event_table": {
            **asdict(schema_cfg.event_table),
            "extra_columns": list(schema_cfg.event_table.extra_columns),
        },
        "node_tables": {
            name: {
                **asdict(mapping),
                "extra_columns": list(mapping.extra_columns),
            }
            for name, mapping in sorted(schema_cfg.node_tables.items())
        },
    }
    output_path.write_text(
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=False),
        encoding="utf-8",
    )
    return output_path


def load_schema_config(path: Path) -> DatasetSchemaConfig:
    """Load a previously discovered ``configs/datasets/<name>.yaml`` mapping."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise SchemaError(f"Dataset schema config must be a YAML mapping: {path}")

    def _parse_mapping(data: dict[str, Any]) -> TableSchemaMapping:
        return TableSchemaMapping(
            table=str(data["table"]),
            node_type=str(data["node_type"]) if data.get("node_type") is not None else None,
            columns={str(k): str(v) for k, v in dict(data["columns"]).items()},
            extra_columns=tuple(str(c) for c in data.get("extra_columns", [])),
            raw_types={str(k): str(v) for k, v in dict(data.get("raw_types", {})).items()},
        )

    os_family = infer_os_family(str(raw["dataset"]), explicit=raw.get("os_family"))
    node_tables = {str(k): _parse_mapping(dict(v)) for k, v in dict(raw["node_tables"]).items()}
    return DatasetSchemaConfig(
        dataset=str(raw["dataset"]),
        manifest_hash=str(raw["manifest_hash"]),
        os_family=os_family,
        edge_direction=str(raw["edge_direction"]),
        event_table=_parse_mapping(dict(raw["event_table"])),
        node_tables=node_tables,
    )
