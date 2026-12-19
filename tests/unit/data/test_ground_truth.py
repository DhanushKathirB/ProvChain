# TOY DATA — unit tests for read-only ground-truth loading and ambiguity blocker.
"""Unit tests for ground_truth.py."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from provchain.data.ground_truth import (
    GroundTruthAmbiguityError,
    load_and_join_ground_truth,
)
from provchain.data.views import open_duckdb


def _setup_gt_dir(tmp_path: Path, csv_text: str) -> Path:
    gt_dir = tmp_path / "gt"
    gt_dir.mkdir(parents=True, exist_ok=True)
    (gt_dir / "node_AttackA.csv").write_text(csv_text, encoding="utf-8")
    cfg = {
        "dataset": "cadets_e3",
        "pidsmaker_commit": "deadbeef",
        "ground_truth_convention": "orthrus",
        "timezone": "US/Eastern",
        "train_dates": ["2018-04-02"],
        "val_dates": ["2018-04-10"],
        "test_dates": ["2018-04-06"],
        "unused_dates": [],
        "ground_truth_files": [{"local_filename": "node_AttackA.csv"}],
        "attack_to_time_window": [
            {
                "local_filename": "node_AttackA.csv",
                "start_local": "2018-04-06 11:20:00",
                "end_local": "2018-04-06 12:09:00",
                "timezone": "US/Eastern",
            }
        ],
    }
    (gt_dir / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    return gt_dir


def test_ground_truth_join_and_timezone_conversion(tmp_path: Path) -> None:
    gt_dir = _setup_gt_dir(
        tmp_path,
        "u1,{'subject': 'None nginx'},10\n"
        "u2,{'file': '/tmp/x'},20\n"
        "u_missing,{'file': '/tmp/y'},30\n",
    )
    con = open_duckdb(memory_limit="1GB")
    try:
        con.execute(
            """
            CREATE VIEW all_nodes AS
            SELECT 'u1' AS node_id, 10::BIGINT AS index_id, 'subject' AS node_type
            UNION ALL
            SELECT 'u2' AS node_id, 20::BIGINT AS index_id, 'file' AS node_type
            """
        )
        gt = load_and_join_ground_truth(gt_dir, con)
    finally:
        con.close()

    assert gt.is_malicious("u1") is True
    assert gt.is_malicious("u2") is True
    assert gt.is_malicious("u_missing") is False
    assert gt.join_report.matched_count == 2
    assert gt.join_report.unmatched_uuids == ("u_missing",)
    assert pytest.approx(gt.join_report.match_rate) == 2 / 3
    assert gt.split_for_day("2018-04-06") == "test"
    # US/Eastern on 2018-04-06 is EDT (UTC-4), so 11:20 EDT == 15:20 UTC.
    assert gt.attack_windows[0].start_utc_iso == "2018-04-06T15:20:00+00:00"
    assert gt.attack_windows[0].end_utc_iso == "2018-04-06T16:09:00+00:00"


def test_ground_truth_raises_on_type_mismatch(tmp_path: Path) -> None:
    gt_dir = _setup_gt_dir(tmp_path, "u1,{'file': '/tmp/x'},10\n")
    con = open_duckdb(memory_limit="1GB")
    try:
        con.execute(
            "CREATE VIEW all_nodes AS "
            "SELECT 'u1' AS node_id, 10::BIGINT AS index_id, 'subject' AS node_type"
        )
        with pytest.raises(GroundTruthAmbiguityError, match="Type mismatch"):
            load_and_join_ground_truth(gt_dir, con)
    finally:
        con.close()


def test_ground_truth_raises_on_duplicate_uuid_across_tables(tmp_path: Path) -> None:
    gt_dir = _setup_gt_dir(tmp_path, "u1,{'subject': 'nginx'},10\n")
    con = open_duckdb(memory_limit="1GB")
    try:
        con.execute(
            """
            CREATE VIEW all_nodes AS
            SELECT 'u1' AS node_id, 10::BIGINT AS index_id, 'subject' AS node_type
            UNION ALL
            SELECT 'u1' AS node_id, 10::BIGINT AS index_id, 'file' AS node_type
            """
        )
        with pytest.raises(GroundTruthAmbiguityError, match="multiple node-table rows"):
            load_and_join_ground_truth(gt_dir, con)
    finally:
        con.close()


def test_ground_truth_raises_on_index_id_mismatch(tmp_path: Path) -> None:
    gt_dir = _setup_gt_dir(tmp_path, "u1,{'subject': 'nginx'},99\n")
    con = open_duckdb(memory_limit="1GB")
    try:
        con.execute(
            "CREATE VIEW all_nodes AS "
            "SELECT 'u1' AS node_id, 10::BIGINT AS index_id, 'subject' AS node_type"
        )
        with pytest.raises(GroundTruthAmbiguityError, match="index_id mismatch"):
            load_and_join_ground_truth(gt_dir, con)
    finally:
        con.close()
