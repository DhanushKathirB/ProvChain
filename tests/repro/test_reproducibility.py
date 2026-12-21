"""Reproducibility tests on the real 20k CADETS_E3 fixture slice (Section 9.5, Phase 3g)."""

from __future__ import annotations

from pathlib import Path

import pytest

from provchain.config import load_config
from provchain.eval.registry import get_run
from provchain.pipeline import run_pipeline

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "cadets_e3_slice"
DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "configs" / "default.yaml"


@pytest.mark.repro
def test_identical_config_and_worker_counts_produce_identical_hashes(tmp_path: Path) -> None:
    if not (FIXTURE_DIR / "manifest.json").is_file():
        pytest.skip(f"Real CADETS_E3 fixture missing at {FIXTURE_DIR}")

    cfg_w1 = load_config(DEFAULT_CONFIG).model_copy(
        update={
            "runtime": load_config(DEFAULT_CONFIG).runtime.model_copy(
                update={"workers": 1, "duckdb_memory_limit": "2GB"}
            )
        }
    )
    cfg_w2 = cfg_w1.model_copy(update={"runtime": cfg_w1.runtime.model_copy(update={"workers": 2})})

    art_dir = tmp_path / "artifacts"
    reg_path = art_dir / "registry.duckdb"

    out1 = run_pipeline(
        "cadets_e3_slice",
        cfg_w1,
        dataset_dir=FIXTURE_DIR,
        gt_dir=tmp_path / "no_gt",
        artifacts_dir=art_dir,
        registry_path=reg_path,
        run_id="run-a",
        explicit_train_days=["2018-04-06"],
        explicit_val_days=[],
        explicit_test_days=["2018-04-06"],
    )
    out2 = run_pipeline(
        "cadets_e3_slice",
        cfg_w1,
        dataset_dir=FIXTURE_DIR,
        gt_dir=tmp_path / "no_gt",
        artifacts_dir=art_dir,
        registry_path=reg_path,
        run_id="run-b",
        explicit_train_days=["2018-04-06"],
        explicit_val_days=[],
        explicit_test_days=["2018-04-06"],
    )
    out_w2 = run_pipeline(
        "cadets_e3_slice",
        cfg_w2,
        dataset_dir=FIXTURE_DIR,
        gt_dir=tmp_path / "no_gt",
        artifacts_dir=art_dir,
        registry_path=reg_path,
        run_id="run-w2",
        explicit_train_days=["2018-04-06"],
        explicit_val_days=[],
        explicit_test_days=["2018-04-06"],
    )

    assert out1.total_motifs > 0
    assert out1.reason_completeness == 1.0
    assert out1.metrics["calibration_source"] == "train_time_folds"
    assert out1.metrics["stability_rules"]["tier_a"] == "single_day_time_folds"
    assert "truncations" in out1.metrics

    # Byte-identical catalogue and alert tables across repeated runs.
    cat_a = (out1.artifacts_dir / "motif_catalogue" / "motif_catalogue.json").read_bytes()
    cat_b = (out2.artifacts_dir / "motif_catalogue" / "motif_catalogue.json").read_bytes()
    cat_w2 = (out_w2.artifacts_dir / "motif_catalogue" / "motif_catalogue.json").read_bytes()
    assert cat_a == cat_b == cat_w2
    assert (
        out1.motif_catalogue_sha256 == out2.motif_catalogue_sha256 == out_w2.motif_catalogue_sha256
    )

    al_a = (out1.artifacts_dir / "alerts.json").read_bytes()
    al_b = (out2.artifacts_dir / "alerts.json").read_bytes()
    al_w2 = (out_w2.artifacts_dir / "alerts.json").read_bytes()
    assert al_a == al_b == al_w2
    assert out1.alerts_json_sha256 == out2.alerts_json_sha256 == out_w2.alerts_json_sha256

    rec = get_run("run-a", reg_path)
    assert rec is not None
    assert rec.status == "OK"
    assert rec.config_hash == out1.config_hash
    assert rec.data_manifest_hash == out1.data_manifest_hash
