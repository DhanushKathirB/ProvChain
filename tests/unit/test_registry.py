"""Unit tests for the DuckDB results registry (Section 9.6, Phase 3g)."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from provchain.eval.registry import (
    RunRecord,
    delete_run,
    get_run,
    init_registry,
    list_runs,
    record_run,
)


def _sample_record(
    run_id: str,
    *,
    dataset: str = "cadets_e3",
    status: str = "OK",
    started_at: str = "2026-12-19T09:00:00+00:00",
) -> RunRecord:
    return RunRecord(
        run_id=run_id,
        dataset=dataset,
        method="provchain",
        config_hash="a" * 64,
        git_commit="b" * 40,
        data_manifest_hash="c" * 64,
        seed=0,
        status=status,  # type: ignore[arg-type]
        started_at=started_at,
        finished_at="2026-12-19T09:01:00+00:00" if status != "NOT_RUN" else None,
        metrics={"total_motifs": 12, "reason_completeness": 1.0},
        artifacts_path=f"artifacts/{dataset}/{run_id}",
    )


def test_registry_crud_and_filters(tmp_path: Path) -> None:
    reg = tmp_path / "registry.duckdb"
    assert list_runs(reg) == []
    assert get_run("missing", reg) is None

    init_registry(reg)
    record_run(_sample_record("r1", status="OK", started_at="2026-12-19T09:00:00+00:00"), reg)
    record_run(_sample_record("r2", status="NOT_RUN", started_at="2026-12-19T09:05:00+00:00"), reg)
    record_run(
        _sample_record(
            "r3",
            dataset="theia_e3",
            status="FAILED",
            started_at="2026-12-19T09:10:00+00:00",
        ),
        reg,
    )

    all_rows = list_runs(reg)
    assert [r.run_id for r in all_rows] == ["r3", "r2", "r1"]
    assert [r.run_id for r in list_runs(reg, dataset="cadets_e3")] == ["r2", "r1"]
    assert [r.run_id for r in list_runs(reg, status="FAILED")] == ["r3"]

    fetched = get_run("r1", reg)
    assert fetched is not None
    assert fetched.metrics == {"total_motifs": 12, "reason_completeness": 1.0}

    assert delete_run("r2", reg) is True
    assert delete_run("r2", reg) is False
    assert get_run("r2", reg) is None


def test_registry_rejects_invalid_status(tmp_path: Path) -> None:
    reg = tmp_path / "registry.duckdb"
    init_registry(reg)
    with pytest.raises(duckdb.ConstraintException):
        record_run(_sample_record("bad", status="PENDING"), reg)
