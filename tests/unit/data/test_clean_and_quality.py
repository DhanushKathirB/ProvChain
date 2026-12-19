# TOY DATA — unit tests for cleaning rules and data-quality reporting.
"""Unit tests for clean.py and quality.py."""

from __future__ import annotations

import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from provchain.data.clean import compute_cleaning_stats, create_cleaned_events_view
from provchain.data.manifest import load_manifest
from provchain.data.quality import build_quality_report, write_quality_report
from provchain.data.schema import discover_schema
from provchain.data.views import open_duckdb, register_dataset_views


def _make_dirty_toy_dataset(root: Path) -> Path:
    ds_dir = root / "theia_e3"
    for sub in ("event_table", "file_node_table", "netflow_node_table", "subject_node_table"):
        (ds_dir / sub).mkdir(parents=True, exist_ok=True)

    events = [
        # Valid read
        {
            "src_node": "hf1",
            "src_index_id": "1",
            "operation": "EVENT_READ",
            "dst_node": "hp1",
            "dst_index_id": "10",
            "event_uuid": "U1",
            "timestamp_rec": 1000,
            "_id": 1,
        },
        # Exact duplicate of U1
        {
            "src_node": "hf1",
            "src_index_id": "1",
            "operation": "EVENT_READ",
            "dst_node": "hp1",
            "dst_index_id": "10",
            "event_uuid": "U2",
            "timestamp_rec": 1000,
            "_id": 2,
        },
        # Non-monotonic timestamp + self-loop
        {
            "src_node": "hp1",
            "src_index_id": "10",
            "operation": "EVENT_EXECUTE",
            "dst_node": "hp1",
            "dst_index_id": "10",
            "event_uuid": "U3",
            "timestamp_rec": 900,
            "_id": 3,
        },
        # Orphan destination node
        {
            "src_node": "hp1",
            "src_index_id": "10",
            "operation": "EVENT_WRITE",
            "dst_node": "missing_node",
            "dst_index_id": "999",
            "event_uuid": "U4",
            "timestamp_rec": 2000,
            "_id": 4,
        },
        # Dropped: null timestamp
        {
            "src_node": "hp1",
            "src_index_id": "10",
            "operation": "EVENT_WRITE",
            "dst_node": "hf1",
            "dst_index_id": "1",
            "event_uuid": "U5",
            "timestamp_rec": None,
            "_id": 5,
        },
        # Dropped: null endpoint
        {
            "src_node": None,
            "src_index_id": None,
            "operation": "EVENT_WRITE",
            "dst_node": "hf1",
            "dst_index_id": "1",
            "event_uuid": "U6",
            "timestamp_rec": 3000,
            "_id": 6,
        },
    ]
    pq.write_table(pa.Table.from_pylist(events), ds_dir / "event_table" / "part-2018-04-03.parquet")

    pq.write_table(
        pa.Table.from_pylist(
            [
                {"node_uuid": "f1", "hash_id": "hf1", "path": "/etc/hosts", "index_id": 1},
                {"node_uuid": "f2", "hash_id": "hf2", "path": "None", "index_id": 2},
            ]
        ),
        ds_dir / "file_node_table" / "part-00000.parquet",
    )
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "node_uuid": "p1",
                    "hash_id": "hp1",
                    "path": "/usr/bin/firefox",
                    "cmd": "firefox",
                    "index_id": 10,
                }
            ]
        ),
        ds_dir / "subject_node_table" / "part-00000.parquet",
    )
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "node_uuid": "n1",
                    "hash_id": "hn1",
                    "src_addr": "10.0.0.2",
                    "src_port": "5555",
                    "dst_addr": "None",
                    "dst_port": "None",
                    "index_id": 20,
                }
            ]
        ),
        ds_dir / "netflow_node_table" / "part-00000.parquet",
    )

    manifest = {
        "format_version": 1,
        "database": "theia_e3",
        "source": "toy",
        "tables": {
            "event_table": {
                "files": ["part-2018-04-03.parquet"],
                "order": "ORDER BY timestamp_rec, event_uuid",
                "num_rows": len(events),
                "columns": [
                    ["src_node", "varchar"],
                    ["src_index_id", "varchar"],
                    ["operation", "varchar"],
                    ["dst_node", "varchar"],
                    ["dst_index_id", "varchar"],
                    ["event_uuid", "varchar"],
                    ["timestamp_rec", "bigint"],
                    ["_id", "integer"],
                ],
            },
            "file_node_table": {
                "files": ["part-00000.parquet"],
                "order": "physical",
                "num_rows": 2,
                "columns": [
                    ["node_uuid", "varchar"],
                    ["hash_id", "varchar"],
                    ["path", "varchar"],
                    ["index_id", "bigint"],
                ],
            },
            "subject_node_table": {
                "files": ["part-00000.parquet"],
                "order": "physical",
                "num_rows": 1,
                "columns": [
                    ["node_uuid", "varchar"],
                    ["hash_id", "varchar"],
                    ["path", "varchar"],
                    ["cmd", "varchar"],
                    ["index_id", "bigint"],
                ],
            },
            "netflow_node_table": {
                "files": ["part-00000.parquet"],
                "order": "physical",
                "num_rows": 1,
                "columns": [
                    ["node_uuid", "varchar"],
                    ["hash_id", "varchar"],
                    ["src_addr", "varchar"],
                    ["src_port", "varchar"],
                    ["dst_addr", "varchar"],
                    ["dst_port", "varchar"],
                    ["index_id", "bigint"],
                ],
            },
        },
    }
    (ds_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return ds_dir


def test_cleaning_counts_every_rule_explicitly(tmp_path: Path) -> None:
    ds_dir = _make_dirty_toy_dataset(tmp_path)
    manifest = load_manifest(ds_dir)
    schema = discover_schema(manifest)
    con = open_duckdb(memory_limit="1GB")
    try:
        register_dataset_views(con, ds_dir, manifest, schema)
        stats = compute_cleaning_stats(con, days=["2018-04-03"])
        create_cleaned_events_view(con)
        rows = con.execute(
            "SELECT event_uuid, dup_count, is_self_loop, dst_is_orphan, dst_node_type "
            "FROM cleaned_events ORDER BY event_uuid"
        ).fetchall()
    finally:
        con.close()

    assert stats.total_raw_events == 6
    assert stats.dropped_null_timestamp == 1
    assert stats.dropped_null_endpoints == 1
    assert stats.dropped_total == 2
    assert stats.retained_raw_events == 4
    assert stats.cleaned_unique_events == 3
    assert stats.exact_duplicate_groups == 1
    assert stats.exact_duplicate_extra_rows == 1
    assert stats.non_monotonic_timestamps == 1
    assert stats.self_loops == 1
    assert stats.orphan_dst_events == 1
    assert stats.orphan_events == 1
    assert stats.unresolved_file_names == 1
    assert stats.unresolved_netflow_endpoints == 1
    assert rows == [
        ("U1", 2, False, False, "subject"),
        ("U3", 1, True, False, "subject"),
        ("U4", 1, False, True, "UNK:node"),
    ]


def test_quality_report_flags_high_unk_rates_and_exports(tmp_path: Path) -> None:
    ds_dir = _make_dirty_toy_dataset(tmp_path)
    con = open_duckdb(memory_limit="1GB")
    try:
        report = build_quality_report(con, ds_dir)
    finally:
        con.close()

    # 1/2 file nodes is None (50% > 20%), 1/1 netflow is None (100% > 20%), 0/1 subject is None.
    assert report.abstraction["file"]["unk_flagged"] is True
    assert report.abstraction["netflow"]["unk_flagged"] is True
    assert report.abstraction["subject"]["unk_flagged"] is False

    json_path, md_path = write_quality_report(report, tmp_path / "out")
    assert json_path.is_file()
    assert md_path.is_file()
    md_text = md_path.read_text(encoding="utf-8")
    assert "Data-Quality Report: `theia_e3`" in md_text
    assert "EVENT_READ" in md_text
