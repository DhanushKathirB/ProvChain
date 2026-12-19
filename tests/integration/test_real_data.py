"""Integration tests against real downloaded Tier 1 datasets (Phase 2).

Tests skip explicitly when raw data or ground-truth metadata are not present.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from provchain.data.ground_truth import load_and_join_ground_truth
from provchain.data.manifest import load_manifest, validate_manifest
from provchain.data.schema import discover_schema, verify_edge_direction
from provchain.data.views import open_duckdb, register_dataset_views

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.integration
@pytest.mark.parametrize("dataset", ["cadets_e3", "theia_e3"])
def test_real_dataset_manifest_schema_and_gt(dataset: str) -> None:
    ds_dir = REPO_ROOT / "data" / "raw" / dataset
    gt_dir = REPO_ROOT / "data" / "ground_truth" / dataset
    if not (ds_dir / "manifest.json").is_file():
        pytest.skip(f"Real dataset {dataset} not downloaded at {ds_dir}.")

    con = open_duckdb(memory_limit="4GB")
    try:
        val_report = validate_manifest(ds_dir, con, check_order=False)
        assert val_report.ok is True
        manifest = load_manifest(ds_dir)
        schema_cfg = discover_schema(manifest)
        register_dataset_views(con, ds_dir, manifest, schema_cfg)
        dir_checks = verify_edge_direction(con, sample_limit=50_000)
        assert all(c.confirmed for c in dir_checks)

        if (gt_dir / "config.json").is_file():
            gt = load_and_join_ground_truth(gt_dir, con, fail_on_ambiguity=True)
            assert gt.join_report.matched_count > 0
            assert not gt.join_report.ambiguity_issues
    finally:
        con.close()
