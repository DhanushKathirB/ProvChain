# TOY DATA — unit tests for manifest validation and schema discovery.
"""Unit tests for manifest.py, schema.py, and views.py."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from provchain.data.manifest import (
    ManifestError,
    compute_manifest_hash,
    load_manifest,
    validate_manifest,
)
from provchain.data.schema import (
    SchemaError,
    discover_schema,
    load_schema_config,
    verify_edge_direction,
    write_schema_config,
)
from provchain.data.views import open_duckdb, register_dataset_views


def _build_toy_dataset(
    root: Path,
    *,
    events: list[dict[str, Any]] | None = None,
    manifest_event_rows: int | None = None,
    file_cols: list[tuple[str, str]] | None = None,
) -> Path:
    ds_dir = root / "cadets_e3"
    for sub in ("event_table", "file_node_table", "netflow_node_table", "subject_node_table"):
        (ds_dir / sub).mkdir(parents=True, exist_ok=True)

    event_rows = events or [
        {
            "src_node": "hf1",
            "src_index_id": "1",
            "operation": "EVENT_READ",
            "dst_node": "hp1",
            "dst_index_id": "10",
            "event_uuid": "A",
            "timestamp_rec": 1000,
            "_id": 1,
        },
        {
            "src_node": "hp1",
            "src_index_id": "10",
            "operation": "EVENT_WRITE",
            "dst_node": "hf2",
            "dst_index_id": "2",
            "event_uuid": "B",
            "timestamp_rec": 2000,
            "_id": 2,
        },
    ]
    pq.write_table(
        pa.Table.from_pylist(event_rows), ds_dir / "event_table" / "part-2018-04-02.parquet"
    )

    files_table = pa.Table.from_pylist(
        [
            {"node_uuid": "f1", "hash_id": "hf1", "path": "/etc/passwd", "index_id": 1},
            {"node_uuid": "f2", "hash_id": "hf2", "path": "/tmp/out.txt", "index_id": 2},
        ]
    )
    pq.write_table(files_table, ds_dir / "file_node_table" / "part-00000.parquet")

    subj_table = pa.Table.from_pylist(
        [
            {
                "node_uuid": "p1",
                "hash_id": "hp1",
                "path": "/usr/sbin/nginx",
                "cmd": "nginx",
                "index_id": 10,
            }
        ]
    )
    pq.write_table(subj_table, ds_dir / "subject_node_table" / "part-00000.parquet")

    net_table = pa.Table.from_pylist(
        [
            {
                "node_uuid": "n1",
                "hash_id": "hn1",
                "src_addr": "10.0.0.1",
                "src_port": "80",
                "dst_addr": "8.8.8.8",
                "dst_port": "443",
                "index_id": 20,
            }
        ]
    )
    pq.write_table(net_table, ds_dir / "netflow_node_table" / "part-00000.parquet")

    manifest = {
        "format_version": 1,
        "database": "cadets_e3",
        "source": "toy",
        "collation": "en_US.utf8",
        "exported_at": "2026-01-01T00:00:00+00:00",
        "tables": {
            "event_table": {
                "files": ["part-2018-04-02.parquet"],
                "order": "ORDER BY timestamp_rec, event_uuid",
                "tie_order": "uuid_upper",
                "num_rows": len(event_rows) if manifest_event_rows is None else manifest_event_rows,
                "columns": [
                    ["src_node", "character varying"],
                    ["src_index_id", "character varying"],
                    ["operation", "character varying"],
                    ["dst_node", "character varying"],
                    ["dst_index_id", "character varying"],
                    ["event_uuid", "character varying"],
                    ["timestamp_rec", "bigint"],
                    ["_id", "integer"],
                ],
            },
            "file_node_table": {
                "files": ["part-00000.parquet"],
                "order": "physical",
                "num_rows": 2,
                "columns": [
                    list(c)
                    for c in (
                        file_cols
                        or [
                            ("node_uuid", "character varying"),
                            ("hash_id", "character varying"),
                            ("path", "character varying"),
                            ("index_id", "bigint"),
                        ]
                    )
                ],
            },
            "subject_node_table": {
                "files": ["part-00000.parquet"],
                "order": "physical",
                "num_rows": 1,
                "columns": [
                    ["node_uuid", "character varying"],
                    ["hash_id", "character varying"],
                    ["path", "character varying"],
                    ["cmd", "character varying"],
                    ["index_id", "bigint"],
                ],
            },
            "netflow_node_table": {
                "files": ["part-00000.parquet"],
                "order": "physical",
                "num_rows": 1,
                "columns": [
                    ["node_uuid", "character varying"],
                    ["hash_id", "character varying"],
                    ["src_addr", "character varying"],
                    ["src_port", "character varying"],
                    ["dst_addr", "character varying"],
                    ["dst_port", "character varying"],
                    ["index_id", "bigint"],
                ],
            },
        },
    }
    (ds_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return ds_dir


def test_manifest_validate_ok_and_hash_stable(tmp_path: Path) -> None:
    ds_dir = _build_toy_dataset(tmp_path)
    raw = json.loads((ds_dir / "manifest.json").read_text(encoding="utf-8"))
    assert compute_manifest_hash(raw) == load_manifest(ds_dir).manifest_hash

    con = open_duckdb(memory_limit="1GB")
    try:
        report = validate_manifest(ds_dir, con)
    finally:
        con.close()

    assert report.ok is True
    assert report.tables["event_table"].parquet_rows == 2
    assert report.order.out_of_order_timestamps == 0


def test_manifest_detects_row_mismatch_and_order_violation(tmp_path: Path) -> None:
    events = [
        {
            "src_node": "f1",
            "src_index_id": "1",
            "operation": "EVENT_READ",
            "dst_node": "p1",
            "dst_index_id": "10",
            "event_uuid": "B",
            "timestamp_rec": 5000,
            "_id": 1,
        },
        {
            "src_node": "p1",
            "src_index_id": "10",
            "operation": "EVENT_WRITE",
            "dst_node": "f2",
            "dst_index_id": "2",
            "event_uuid": "A",
            "timestamp_rec": 1000,
            "_id": 2,
        },
    ]
    ds_dir = _build_toy_dataset(tmp_path, events=events, manifest_event_rows=99)
    con = open_duckdb(memory_limit="1GB")
    try:
        report = validate_manifest(ds_dir, con)
    finally:
        con.close()

    assert report.ok is False
    assert report.tables["event_table"].manifest_rows == 99
    assert report.tables["event_table"].parquet_rows == 2
    assert report.order.out_of_order_timestamps == 1


def test_manifest_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ManifestError, match="not found"):
        load_manifest(tmp_path / "missing")


def test_schema_discovery_roundtrip_and_direction_check(tmp_path: Path) -> None:
    ds_dir = _build_toy_dataset(tmp_path)
    manifest = load_manifest(ds_dir)
    schema_cfg = discover_schema(manifest)
    out_yaml = write_schema_config(schema_cfg, tmp_path / "cadets_e3.yaml")
    loaded = load_schema_config(out_yaml)

    assert loaded.os_family == "freebsd"
    assert loaded.node_tables["netflow_node_table"].columns["remote_ip"] == "dst_addr"
    assert loaded.node_tables["netflow_node_table"].columns["remote_port"] == "dst_port"

    con = open_duckdb(memory_limit="1GB")
    try:
        register_dataset_views(con, ds_dir, manifest, loaded)
        checks = verify_edge_direction(con)
    finally:
        con.close()

    assert [c.confirmed for c in checks] == [True, True]


def test_schema_missing_required_column_fails_loudly(tmp_path: Path) -> None:
    ds_dir = _build_toy_dataset(
        tmp_path,
        file_cols=[("wrong_id", "character varying"), ("path", "character varying")],
    )
    with pytest.raises(SchemaError, match="missing required canonical field"):
        discover_schema(load_manifest(ds_dir))


def test_edge_direction_mismatch_fails_loudly(tmp_path: Path) -> None:
    reversed_events = [
        {
            "src_node": "hp1",
            "src_index_id": "10",
            "operation": "EVENT_READ",
            "dst_node": "hf1",
            "dst_index_id": "1",
            "event_uuid": "A",
            "timestamp_rec": 1000,
            "_id": 1,
        }
    ]
    ds_dir = _build_toy_dataset(tmp_path, events=reversed_events)
    manifest = load_manifest(ds_dir)
    schema_cfg = discover_schema(manifest)
    con = open_duckdb(memory_limit="1GB")
    try:
        register_dataset_views(con, ds_dir, manifest, schema_cfg)
        with pytest.raises(SchemaError, match="Edge direction mismatch"):
            verify_edge_direction(con)
    finally:
        con.close()
