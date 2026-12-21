"""End-to-end pure-core pipeline runner for ProvChain (Phases 3g, 4, 6).

Executes Stages 1-8 with strict scientific hygiene:
  - Train days only: behaviour units, Tier A/B motif mining, rarity model, hub list.
  - Validation days only: false-positive budget threshold calibration (falling back
    to 2-fold chronological cross-validation over training units when no validation day
    exists, explicitly recorded as ``source="train_time_folds"``).
  - Test days: scoring, alert generation, causal chain assembly, reversible graph
    summarisation, deterministic narratives, and exports. Ground-truth label CSVs are
    **never** read here (evaluation against labels lives exclusively in Phase 7).

All outputs are written deterministically under ``artifacts/<dataset>/<run_id>/`` and
recorded in ``artifacts/registry.duckdb``.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.metadata
import json
import logging
import resource
import subprocess
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from provchain.chains.assemble import assemble_chains
from provchain.chains.build_graph import build_day_graph
from provchain.chains.hubs import HubList, build_hub_list
from provchain.config import ProvChainConfig, config_hash
from provchain.data.manifest import DatasetManifest, load_manifest
from provchain.data.schema import DatasetSchemaConfig, discover_schema
from provchain.data.views import open_duckdb, register_dataset_views
from provchain.data.windows import (
    BehaviourUnit,
    CleanedEvent,
    NodeCatalog,
    build_behaviour_units,
    build_node_catalog,
    derive_parent_types,
    load_day_cleaned_events,
)
from provchain.eval.registry import DEFAULT_REGISTRY_PATH, RunRecord, record_run
from provchain.mining.catalogue import (
    CatalogueEntry,
    build_motif_catalogue,
    export_motif_catalogue,
)
from provchain.mining.prefixspan import (
    SequenceMotif,
    find_tier_a_covered_events,
    mine_tier_a_motifs,
)
from provchain.mining.temporal_motifs import (
    TemporalMotif,
    find_tier_b_covered_events,
    mine_tier_b_motifs,
)
from provchain.scoring.calibrate import CalibrationResult, calibrate_all_budgets
from provchain.scoring.novelty import DayScoringResult, score_day
from provchain.scoring.rarity import fit_rarity_model
from provchain.summary.compress import expand_summary, summarise_chain
from provchain.summary.explain import build_chain_narrative
from provchain.summary.export import export_chain_summary

logger = logging.getLogger(__name__)

_TRACKED_PACKAGES = (
    "provchain",
    "duckdb",
    "pyarrow",
    "numpy",
    "pandas",
    "python-igraph",
    "scikit-learn",
    "pydantic",
)


@dataclass(frozen=True)
class SplitPlan:
    """Resolved train, validation, and test UTC day lists for one run."""

    train_days: tuple[str, ...]
    val_days: tuple[str, ...]
    test_days: tuple[str, ...]
    missing_split_days: tuple[str, ...]


@dataclass(frozen=True)
class PipelineRunOutput:
    """Summary returned after a successful pipeline run."""

    run_id: str
    dataset: str
    artifacts_dir: Path
    registry_path: Path
    config_hash: str
    data_manifest_hash: str
    motif_catalogue_sha256: str
    alerts_json_sha256: str
    total_motifs: int
    total_alerts: int
    total_chains: int
    reason_completeness: float
    metrics: dict[str, Any]


def _get_git_commit() -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except OSError:
        pass
    return "unknown"


def _get_package_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    for pkg in _TRACKED_PACKAGES:
        try:
            versions[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            versions[pkg] = "not-installed"
    return versions


def _peak_rss_mb() -> float:
    # On Linux, ru_maxrss is reported in KiB.
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def _available_event_days(manifest: DatasetManifest) -> list[str]:
    days: list[str] = []
    for rel_path in manifest.tables["event_table"].files:
        name = Path(rel_path).name
        if name.startswith("part-") and name.endswith(".parquet"):
            days.append(name[len("part-") : -len(".parquet")])
    return sorted(set(days))


def resolve_split_plan(
    manifest: DatasetManifest,
    gt_dir: Path,
    *,
    limit_days: int | None = None,
    explicit_train_days: Sequence[str] | None = None,
    explicit_val_days: Sequence[str] | None = None,
    explicit_test_days: Sequence[str] | None = None,
) -> SplitPlan:
    """Resolve train/val/test day lists from PIDSMaker ``config.json`` or explicit overrides.

    Only reads ``config.json`` date lists; ground-truth label CSVs are never opened.
    """
    available = set(_available_event_days(manifest))

    if explicit_train_days is not None:
        train_raw = list(explicit_train_days)
        val_raw = list(explicit_val_days or ())
        test_raw = list(explicit_test_days or explicit_train_days)
    else:
        cfg_path = gt_dir / "config.json"
        if not cfg_path.is_file():
            msg = (
                f"Split config not found at {cfg_path}. Run `provchain data download` first "
                "or pass explicit train/val/test days."
            )
            raise FileNotFoundError(msg)
        meta = json.loads(cfg_path.read_text(encoding="utf-8"))
        train_raw = [str(d) for d in meta.get("train_dates", [])]
        val_raw = [str(d) for d in meta.get("val_dates", [])]
        test_raw = [str(d) for d in meta.get("test_dates", [])]

    all_declared = sorted(set(train_raw) | set(val_raw) | set(test_raw))
    missing = tuple(d for d in all_declared if d not in available)
    if missing:
        logger.warning("Declared split days absent from raw parquet files: %s", list(missing))

    train_days = [d for d in train_raw if d in available]
    val_days = [d for d in val_raw if d in available]
    test_days = [d for d in test_raw if d in available]

    if limit_days is not None:
        if limit_days < 1:
            raise ValueError(f"limit_days must be >= 1, got {limit_days}")
        train_days = train_days[:limit_days]
        val_days = val_days[:1]
        test_days = test_days[:1]

    if not train_days:
        raise ValueError("No training days available after intersecting split config with data.")
    if not test_days:
        raise ValueError("No test days available after intersecting split config with data.")

    return SplitPlan(
        train_days=tuple(train_days),
        val_days=tuple(val_days),
        test_days=tuple(test_days),
        missing_split_days=missing,
    )


def _merge_covered_events(
    tier_a_cov: Mapping[str, tuple[str, ...]],
    tier_b_cov: Mapping[str, tuple[str, ...]],
) -> dict[str, tuple[str, ...]]:
    merged: dict[str, set[str]] = defaultdict(set)
    for eid, mids in tier_a_cov.items():
        merged[eid].update(mids)
    for eid, mids in tier_b_cov.items():
        merged[eid].update(mids)
    return {eid: tuple(sorted(mids)) for eid, mids in merged.items()}


def _compute_day_coverage(
    day_events: Sequence[CleanedEvent],
    day_units: Sequence[BehaviourUnit],
    catalog: NodeCatalog,
    tier_a_by_type: Mapping[str, list[SequenceMotif]],
    tier_b_by_type: dict[str, list[TemporalMotif]],
    cfg: ProvChainConfig,
) -> tuple[dict[str, tuple[str, ...]], int]:
    """Compute union of Tier A and Tier B motif-covered event IDs for one day."""
    tier_a_cov: dict[str, set[str]] = defaultdict(set)
    for unit in day_units:
        motifs_a = tier_a_by_type.get(unit.process_type)
        if not motifs_a:
            continue
        cov = find_tier_a_covered_events(unit, motifs_a, gap_s=cfg.motifs.gap_s)
        for eid, mids in cov.items():
            tier_a_cov[eid].update(mids)

    tier_b_cov, tier_b_trunc = find_tier_b_covered_events(
        day_events,
        day_units,
        tier_b_by_type,
        catalog,
        span_s=cfg.motifs.span_s,
        fanout_cap=cfg.motifs.fanout_cap,
    )
    a_frozen = {eid: tuple(sorted(mids)) for eid, mids in tier_a_cov.items()}
    return _merge_covered_events(a_frozen, tier_b_cov), tier_b_trunc


def _calibrate_from_train_folds(
    train_units: Sequence[BehaviourUnit],
    train_events_by_day: Mapping[str, Sequence[CleanedEvent]],
    catalog: NodeCatalog,
    cfg: ProvChainConfig,
) -> CalibrationResult:
    """2-fold chronological CV fallback over training units when no validation day exists."""
    logger.warning(
        "No benign validation day available; calibrating thresholds via 2-fold "
        "chronological CV over training units (source='train_time_folds')."
    )
    ordered_units = sorted(train_units, key=lambda u: (u.day, u.first_ts_ns, u.unit_id))
    mid = len(ordered_units) // 2
    folds: list[tuple[str, list[BehaviourUnit], list[BehaviourUnit]]] = []
    if mid >= 1 and len(ordered_units) - mid >= 1:
        folds.append(("fold_0", ordered_units[mid:], ordered_units[:mid]))
        folds.append(("fold_1", ordered_units[:mid], ordered_units[mid:]))
    else:
        folds.append(("fold_0", list(ordered_units), list(ordered_units)))

    node_scores_by_fold: dict[str, Sequence[float]] = {}
    edge_scores_by_fold: dict[str, Sequence[float]] = {}
    for fold_name, fit_u, eval_u in folds:
        fold_rarity = fit_rarity_model(fit_u, cfg.scoring)
        eval_eids = {eid for u in eval_u for eid in u.event_ids}
        eval_events = [
            ev
            for day_evs in train_events_by_day.values()
            for ev in day_evs
            if ev.event_id in eval_eids
        ]
        fold_a = mine_tier_a_motifs(fit_u, cfg.motifs)
        cov_a: dict[str, set[str]] = defaultdict(set)
        for u in eval_u:
            motifs = fold_a.motifs_by_type.get(u.process_type)
            if motifs:
                for eid, mids in find_tier_a_covered_events(
                    u, motifs, gap_s=cfg.motifs.gap_s
                ).items():
                    cov_a[eid].update(mids)
        cov_map = {eid: tuple(sorted(mids)) for eid, mids in cov_a.items()}
        scored = score_day(
            fold_name,
            eval_events,
            eval_u,
            catalog,
            fold_rarity,
            cov_map,
            cfg.scoring,
        )
        node_scores_by_fold[fold_name] = list(scored.node_scores.values())
        edge_scores_by_fold[fold_name] = list(scored.edge_scores.values())

    return calibrate_all_budgets(
        node_scores_by_fold,
        edge_scores_by_fold,
        cfg.calibration.budgets,
        default_budget=cfg.calibration.default_budget,
        source="train_time_folds",
    )


def _write_node_scores_parquet(
    rows: list[dict[str, Any]],
    path: Path,
) -> None:
    schema = pa.schema(
        [
            ("day", pa.string()),
            ("node_id", pa.string()),
            ("node_type", pa.string()),
            ("label", pa.string()),
            ("display_name", pa.string()),
            ("score", pa.float64()),
            ("is_alert", pa.bool_()),
            ("reason_code", pa.string()),
        ]
    )
    table = pa.Table.from_pylist(rows, schema=schema)
    pq.write_table(table, path)


def _write_edge_scores_parquet(
    rows: list[dict[str, Any]],
    path: Path,
) -> None:
    schema = pa.schema(
        [
            ("day", pa.string()),
            ("event_id", pa.string()),
            ("src_node", pa.string()),
            ("dst_node", pa.string()),
            ("operation", pa.string()),
            ("timestamp_rec", pa.int64()),
            ("rarity", pa.float64()),
            ("novelty", pa.int32()),
            ("penalty", pa.float64()),
            ("score", pa.float64()),
            ("reason_code", pa.string()),
            ("backoff_source", pa.string()),
            ("covering_motif_ids", pa.string()),
        ]
    )
    table = pa.Table.from_pylist(rows, schema=schema)
    pq.write_table(table, path)


def _write_alerts_artifacts(
    alert_rows: list[dict[str, Any]],
    output_dir: Path,
) -> str:
    """Write deterministic ``alerts.json``, ``alerts.csv``, and ``alerts.parquet``."""
    ordered = sorted(alert_rows, key=lambda r: (str(r["day"]), str(r["node_id"])))
    json_bytes = (json.dumps(ordered, indent=2, sort_keys=True) + "\n").encode("utf-8")
    (output_dir / "alerts.json").write_bytes(json_bytes)
    alerts_sha = hashlib.sha256(json_bytes).hexdigest()

    fieldnames = [
        "day",
        "node_id",
        "node_type",
        "label",
        "display_name",
        "score",
        "reason_code",
        "best_event_id",
        "rarity",
        "novelty",
        "penalty",
        "backoff_source",
        "covering_motif_ids",
        "token_rendered",
    ]
    with (output_dir / "alerts.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in ordered:
            flat = dict(row)
            flat["covering_motif_ids"] = ";".join(row["covering_motif_ids"])
            flat["score"] = f"{float(row['score']):.8f}"
            flat["rarity"] = f"{float(row['rarity']):.8f}"
            flat["penalty"] = f"{float(row['penalty']):.8f}"
            writer.writerow(flat)

    schema = pa.schema(
        [
            ("day", pa.string()),
            ("node_id", pa.string()),
            ("node_type", pa.string()),
            ("label", pa.string()),
            ("display_name", pa.string()),
            ("score", pa.float64()),
            ("reason_code", pa.string()),
            ("best_event_id", pa.string()),
            ("rarity", pa.float64()),
            ("novelty", pa.int32()),
            ("penalty", pa.float64()),
            ("backoff_source", pa.string()),
            ("covering_motif_ids", pa.string()),
            ("token_rendered", pa.string()),
        ]
    )
    pq_rows = [
        {
            **r,
            "covering_motif_ids": ";".join(r["covering_motif_ids"]),
        }
        for r in ordered
    ]
    pq.write_table(pa.Table.from_pylist(pq_rows, schema=schema), output_dir / "alerts.parquet")
    return alerts_sha


def _build_hub_stats(hubs: HubList) -> dict[str, Any]:
    proc_labels = sorted(lbl for lbl in hubs.hub_labels if lbl.startswith("proc:"))
    file_labels = sorted(lbl for lbl in hubs.hub_labels if lbl.startswith("file:"))
    net_labels = sorted(lbl for lbl in hubs.hub_labels if lbl.startswith("net:"))
    return {
        "hub_label_count": len(hubs.hub_labels),
        "hub_proc_labels": proc_labels,
        "hub_file_labels_count": len(file_labels),
        "hub_net_labels": net_labels,
        "hub_labels_sample": sorted(hubs.hub_labels)[:25],
        "hub_node_id_count": len(hubs.hub_node_ids),
        "degree_threshold": hubs.degree_threshold,
        "total_training_units": hubs.total_training_units,
    }


def _collect_day_alerts_and_scores(
    day: str,
    scoring: DayScoringResult,
    catalog: NodeCatalog,
    threshold: float,
) -> tuple[frozenset[str], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    best_event_for_node: dict[str, tuple[float, str]] = {}
    edge_rows: list[dict[str, Any]] = []
    for eid in sorted(scoring.event_scores):
        rec = scoring.event_scores[eid]
        edge_rows.append(
            {
                "day": day,
                "event_id": eid,
                "src_node": rec.src_node,
                "dst_node": rec.dst_node,
                "operation": rec.operation,
                "timestamp_rec": rec.timestamp_rec,
                "rarity": rec.rarity,
                "novelty": rec.novelty,
                "penalty": rec.penalty,
                "score": rec.score,
                "reason_code": rec.reason_code,
                "backoff_source": rec.backoff_source,
                "covering_motif_ids": ";".join(rec.covering_motif_ids),
            }
        )
        for nid in (rec.src_node, rec.dst_node):
            prev = best_event_for_node.get(nid)
            if prev is None or rec.score > prev[0] or (rec.score == prev[0] and eid < prev[1]):
                best_event_for_node[nid] = (rec.score, eid)

    alert_ids: set[str] = set()
    alert_rows: list[dict[str, Any]] = []
    node_rows: list[dict[str, Any]] = []
    for nid in sorted(scoring.node_scores):
        sc = scoring.node_scores[nid]
        info = catalog.get(nid)
        is_alert = sc >= threshold
        node_rows.append(
            {
                "day": day,
                "node_id": nid,
                "node_type": info.node_type,
                "label": info.label,
                "display_name": info.display_name,
                "score": sc,
                "is_alert": is_alert,
                "reason_code": scoring.node_primary_reason.get(nid, "unknown"),
            }
        )
        if not is_alert:
            continue
        alert_ids.add(nid)
        best_eid = best_event_for_node[nid][1] if nid in best_event_for_node else ""
        alert_rec = scoring.event_scores.get(best_eid)
        if alert_rec is None or not alert_rec.is_reason_complete():
            raise RuntimeError(
                f"H3 invariant violated: alert node {nid} on {day} lacks complete reason record"
            )
        alert_rows.append(
            {
                "day": day,
                "node_id": nid,
                "node_type": info.node_type,
                "label": info.label,
                "display_name": info.display_name,
                "score": sc,
                "reason_code": alert_rec.reason_code,
                "best_event_id": alert_rec.event_id,
                "rarity": alert_rec.rarity,
                "novelty": alert_rec.novelty,
                "penalty": alert_rec.penalty,
                "backoff_source": alert_rec.backoff_source,
                "covering_motif_ids": list(alert_rec.covering_motif_ids),
                "token_rendered": alert_rec.token_rendered,
            }
        )
    return frozenset(alert_ids), alert_rows, node_rows, edge_rows


def _execute_pipeline(
    *,
    dataset: str,
    dataset_dir: Path,
    gt_dir: Path,
    cfg: ProvChainConfig,
    run_id: str,
    run_dir: Path,
    limit_days: int | None,
    explicit_train_days: Sequence[str] | None,
    explicit_val_days: Sequence[str] | None,
    explicit_test_days: Sequence[str] | None,
) -> tuple[PipelineRunOutput, dict[str, Any]]:
    t_total_start = time.perf_counter()
    stage_timings: dict[str, float] = {}

    tmp_dir = run_dir / ".duckdb_tmp"
    con = open_duckdb(
        memory_limit=cfg.runtime.duckdb_memory_limit,
        temp_dir=tmp_dir,
        threads=cfg.runtime.workers,
    )
    try:
        # Stage 1: manifest, schema discovery, node catalog.
        t0 = time.perf_counter()
        manifest = load_manifest(dataset_dir)
        manifest_sha = manifest.manifest_hash
        schema_cfg: DatasetSchemaConfig = discover_schema(manifest)
        register_dataset_views(con, dataset_dir, manifest, schema_cfg)
        catalog = build_node_catalog(con, schema_cfg.os_family)
        split = resolve_split_plan(
            manifest,
            gt_dir,
            limit_days=limit_days,
            explicit_train_days=explicit_train_days,
            explicit_val_days=explicit_val_days,
            explicit_test_days=explicit_test_days,
        )
        stage_timings["ingest_and_catalog"] = time.perf_counter() - t0
        logger.info(
            "Splits resolved for %s: train=%s val=%s test=%s",
            dataset,
            list(split.train_days),
            list(split.val_days),
            list(split.test_days),
        )

        # Stage 2-4: load training days one at a time, clean, derive parents, build units.
        t0 = time.perf_counter()
        cleaning_counts: dict[str, dict[str, int]] = {}
        parent_types: dict[str, str] = {}
        train_events_by_day: dict[str, Sequence[CleanedEvent]] = {}
        train_units: list[BehaviourUnit] = []
        total_events_processed = 0

        for day in split.train_days:
            evs, stats = load_day_cleaned_events(con, dataset_dir, manifest, schema_cfg, day)
            cleaning_counts[day] = stats
            total_events_processed += stats["raw_events"]
            parent_types = derive_parent_types(evs, catalog, existing_parents=parent_types)
            units = build_behaviour_units(
                evs, catalog, day=day, width_s=cfg.window.width_s, parent_types=parent_types
            )
            train_events_by_day[day] = evs
            train_units.extend(units)
            logger.info(
                "Loaded train day=%s unique=%d raw=%d units=%d",
                day,
                len(evs),
                stats["raw_events"],
                len(units),
            )
        stage_timings["load_train_and_windows"] = time.perf_counter() - t0

        # Stage 5: mine Tier A + Tier B motifs strictly on benign training days.
        t0 = time.perf_counter()
        tier_a = mine_tier_a_motifs(train_units, cfg.motifs)
        stage_timings["mine_tier_a"] = time.perf_counter() - t0

        t0 = time.perf_counter()
        tier_b = mine_tier_b_motifs(
            train_events_by_day,
            train_units,
            catalog,
            cfg.motifs,
            workers=cfg.runtime.workers,
        )
        stage_timings["mine_tier_b"] = time.perf_counter() - t0

        catalogue_entries: list[CatalogueEntry] = build_motif_catalogue(
            [m for group in tier_a.motifs_by_type.values() for m in group],
            [m for group in tier_b.motifs_by_type.values() for m in group],
        )
        cat_export = export_motif_catalogue(catalogue_entries, run_dir / "motif_catalogue")

        # Fit rarity model and benign hub list strictly on training days.
        t0 = time.perf_counter()
        rarity_model = fit_rarity_model(train_units, cfg.scoring)
        all_train_events = [ev for evs in train_events_by_day.values() for ev in evs]
        hubs = build_hub_list(train_units, all_train_events, cfg.chains)
        stage_timings["fit_rarity_and_hubs"] = time.perf_counter() - t0

        # Release training event lists once hub list & Tier B mining are done to keep RSS bounded.
        val_fanout_trunc = 0
        t0 = time.perf_counter()
        if split.val_days:
            val_node_scores: dict[str, Sequence[float]] = {}
            val_edge_scores: dict[str, Sequence[float]] = {}
            for day in split.val_days:
                evs, stats = load_day_cleaned_events(con, dataset_dir, manifest, schema_cfg, day)
                cleaning_counts[day] = stats
                total_events_processed += stats["raw_events"]
                val_parents = derive_parent_types(evs, catalog, existing_parents=parent_types)
                val_units = build_behaviour_units(
                    evs, catalog, day=day, width_s=cfg.window.width_s, parent_types=val_parents
                )
                cov_map, f_trunc = _compute_day_coverage(
                    evs, val_units, catalog, tier_a.motifs_by_type, tier_b.motifs_by_type, cfg
                )
                val_fanout_trunc += f_trunc
                scored_val = score_day(
                    day, evs, val_units, catalog, rarity_model, cov_map, cfg.scoring
                )
                val_node_scores[day] = list(scored_val.node_scores.values())
                val_edge_scores[day] = list(scored_val.edge_scores.values())
            calibration = calibrate_all_budgets(
                val_node_scores,
                val_edge_scores,
                cfg.calibration.budgets,
                default_budget=cfg.calibration.default_budget,
                source="val_days",
            )
        else:
            calibration = _calibrate_from_train_folds(
                train_units, train_events_by_day, catalog, cfg
            )
        stage_timings["calibration"] = time.perf_counter() - t0
        (run_dir / "calibration.json").write_text(
            json.dumps(calibration.to_dict(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        # Free training events before scoring test days.
        train_events_by_day.clear()
        all_train_events.clear()

        # Stage 6-8: score test days, assemble chains, summarise, explain, export.
        default_node_thr = calibration.node_thresholds[cfg.calibration.default_budget].threshold
        all_alert_rows: list[dict[str, Any]] = []
        all_node_rows: list[dict[str, Any]] = []
        all_edge_rows: list[dict[str, Any]] = []
        chain_index: list[dict[str, Any]] = []
        total_chains = 0
        total_orphans = 0
        total_chain_exp_trunc = 0
        total_chain_topk_trunc = 0
        test_fanout_trunc = 0
        completeness_values: list[float] = []
        day_summaries: dict[str, dict[str, Any]] = {}

        t_score_total = 0.0
        t_chain_total = 0.0
        t_summary_total = 0.0

        for day in split.test_days:
            evs, stats = load_day_cleaned_events(con, dataset_dir, manifest, schema_cfg, day)
            cleaning_counts[day] = stats
            total_events_processed += stats["raw_events"]
            test_parents = derive_parent_types(evs, catalog, existing_parents=parent_types)
            test_units = build_behaviour_units(
                evs, catalog, day=day, width_s=cfg.window.width_s, parent_types=test_parents
            )

            ts0 = time.perf_counter()
            cov_map, f_trunc = _compute_day_coverage(
                evs, test_units, catalog, tier_a.motifs_by_type, tier_b.motifs_by_type, cfg
            )
            test_fanout_trunc += f_trunc
            scoring = score_day(day, evs, test_units, catalog, rarity_model, cov_map, cfg.scoring)
            completeness_values.append(scoring.reason_completeness)
            alert_ids, d_alerts, d_nodes, d_edges = _collect_day_alerts_and_scores(
                day, scoring, catalog, default_node_thr
            )
            all_alert_rows.extend(d_alerts)
            all_node_rows.extend(d_nodes)
            all_edge_rows.extend(d_edges)
            t_score_total += time.perf_counter() - ts0

            tc0 = time.perf_counter()
            day_graph = build_day_graph(
                day, evs, scoring, catalog, alert_ids, hubs, beta=cfg.chains.beta
            )
            assembled = assemble_chains(day_graph, cfg.chains)
            total_chains += len(assembled.chains)
            total_orphans += len(assembled.orphan_alert_ids)
            total_chain_exp_trunc += assembled.expansions_truncated
            total_chain_topk_trunc += assembled.chains_truncated_by_topk
            t_chain_total += time.perf_counter() - tc0

            tsm0 = time.perf_counter()
            for chain in assembled.chains:
                summary = summarise_chain(chain, evs, scoring, catalog, hubs, enabled=True)
                expanded = expand_summary(summary)
                if expanded.individual_alert_ids != frozenset(chain.alert_node_ids):
                    raise RuntimeError(
                        f"Lossless alert retention invariant failed on {chain.chain_id}"
                    )
                narrative = build_chain_narrative(summary, evs, scoring, catalog, catalogue_entries)
                exported = export_chain_summary(summary, scoring, narrative, run_dir / "chains")
                chain_index.append(
                    {
                        "chain_id": chain.chain_id,
                        "day": day,
                        "rank": chain.rank,
                        "score": chain.score,
                        "alert_count": len(chain.alert_node_ids),
                        "metrics": summary.metrics.to_dict(),
                        "files": exported,
                    }
                )
            t_summary_total += time.perf_counter() - tsm0

            day_summaries[day] = {
                "raw_events": stats["raw_events"],
                "cleaned_unique_events": len(evs),
                "units": len(test_units),
                "alerts": len(alert_ids),
                "chains_kept": len(assembled.chains),
                "orphan_alerts": len(assembled.orphan_alert_ids),
                "expansions_truncated": assembled.expansions_truncated,
                "chains_truncated_by_topk": assembled.chains_truncated_by_topk,
                "reason_completeness": scoring.reason_completeness,
            }
            logger.info(
                "Test day=%s alerts=%d chains=%d orphans=%d reason_completeness=%.4f",
                day,
                len(alert_ids),
                len(assembled.chains),
                len(assembled.orphan_alert_ids),
                scoring.reason_completeness,
            )

        stage_timings["score_test_days"] = t_score_total
        stage_timings["assemble_chains"] = t_chain_total
        stage_timings["summarise_and_export"] = t_summary_total

        alerts_sha = _write_alerts_artifacts(all_alert_rows, run_dir)
        _write_node_scores_parquet(all_node_rows, run_dir / "node_scores.parquet")
        _write_edge_scores_parquet(all_edge_rows, run_dir / "edge_scores.parquet")
        (run_dir / "chains" / "chains_index.json").parent.mkdir(parents=True, exist_ok=True)
        (run_dir / "chains" / "chains_index.json").write_text(
            json.dumps(chain_index, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        wall_total = time.perf_counter() - t_total_start
        eps = total_events_processed / wall_total if wall_total > 0.0 else 0.0
        min_completeness = min(completeness_values) if completeness_values else 1.0
        cfg_sha = config_hash(cfg)

        metrics: dict[str, Any] = {
            "train_days": list(split.train_days),
            "val_days": list(split.val_days),
            "test_days": list(split.test_days),
            "missing_split_days": list(split.missing_split_days),
            "limit_days": limit_days,
            "calibration_source": calibration.source,
            "default_budget": cfg.calibration.default_budget,
            "default_node_threshold": default_node_thr,
            "tier_a_motifs": tier_a.total_motifs,
            "tier_b_motifs": tier_b.total_motifs,
            "total_motifs": len(catalogue_entries),
            "total_alerts": len(all_alert_rows),
            "total_chains": total_chains,
            "total_orphan_alerts": total_orphans,
            "reason_completeness": min_completeness,
            "motif_catalogue_sha256": cat_export["json_sha256"],
            "alerts_json_sha256": alerts_sha,
            "stability_rules": {
                "tier_a": tier_a.stability_rule_used,
                "tier_b": tier_b.stability_rule_used,
            },
            "truncations": {
                "tier_a_patterns_truncated": tier_a.total_patterns_truncated,
                "tier_a_patterns_by_type": tier_a.patterns_truncated_by_type,
                "tier_b_fanout_truncations_mining": tier_b.fanout_truncations,
                "tier_b_fanout_by_type": tier_b.fanout_truncations_by_type,
                "tier_b_patterns_truncated": tier_b.total_patterns_truncated,
                "tier_b_patterns_by_type": tier_b.patterns_truncated_by_type,
                "tier_b_fanout_truncations_val_matching": val_fanout_trunc,
                "tier_b_fanout_truncations_test_matching": test_fanout_trunc,
                "chain_expansions_truncated": total_chain_exp_trunc,
                "chain_topk_truncated": total_chain_topk_trunc,
            },
            "hub_stats": _build_hub_stats(hubs),
            "total_raw_events_processed": total_events_processed,
            "wall_time_s": wall_total,
            "events_per_sec": eps,
            "peak_rss_mb": _peak_rss_mb(),
            "stage_timings_s": stage_timings,
            "day_summaries": day_summaries,
        }

        run_meta = {
            "run_id": run_id,
            "dataset": dataset,
            "method": "provchain",
            "config_hash": cfg_sha,
            "git_commit": _get_git_commit(),
            "data_manifest_hash": manifest_sha,
            "seed": cfg.runtime.seed,
            "workers": cfg.runtime.workers,
            "package_versions": _get_package_versions(),
            "cleaning_counts_by_day": cleaning_counts,
            "config": cfg.model_dump(mode="json"),
            "metrics": metrics,
        }
        (run_dir / "run_meta.json").write_text(
            json.dumps(run_meta, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        output = PipelineRunOutput(
            run_id=run_id,
            dataset=dataset,
            artifacts_dir=run_dir,
            registry_path=DEFAULT_REGISTRY_PATH,
            config_hash=cfg_sha,
            data_manifest_hash=manifest_sha,
            motif_catalogue_sha256=cat_export["json_sha256"],
            alerts_json_sha256=alerts_sha,
            total_motifs=len(catalogue_entries),
            total_alerts=len(all_alert_rows),
            total_chains=total_chains,
            reason_completeness=min_completeness,
            metrics=metrics,
        )
        return output, run_meta
    finally:
        con.close()


def run_pipeline(
    dataset: str,
    cfg: ProvChainConfig,
    *,
    dataset_dir: Path,
    gt_dir: Path,
    artifacts_dir: Path = Path("artifacts"),
    registry_path: Path = DEFAULT_REGISTRY_PATH,
    run_id: str | None = None,
    limit_days: int | None = None,
    explicit_train_days: Sequence[str] | None = None,
    explicit_val_days: Sequence[str] | None = None,
    explicit_test_days: Sequence[str] | None = None,
    record_to_registry: bool = True,
) -> PipelineRunOutput:
    """Execute ProvChain mining, scoring, chaining, and summarisation and record the run."""
    started_dt = datetime.now(tz=UTC)
    started_at = started_dt.isoformat()
    cfg_sha = config_hash(cfg)
    effective_run_id = run_id or f"{dataset}-{cfg_sha[:8]}-{started_dt.strftime('%Y%m%dT%H%M%SZ')}"
    run_dir = artifacts_dir / dataset / effective_run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    git_commit = _get_git_commit()
    manifest_sha = "unknown"

    try:
        manifest_sha = load_manifest(dataset_dir).manifest_hash
        output, _ = _execute_pipeline(
            dataset=dataset,
            dataset_dir=dataset_dir,
            gt_dir=gt_dir,
            cfg=cfg,
            run_id=effective_run_id,
            run_dir=run_dir,
            limit_days=limit_days,
            explicit_train_days=explicit_train_days,
            explicit_val_days=explicit_val_days,
            explicit_test_days=explicit_test_days,
        )
    except Exception as exc:
        if record_to_registry:
            record_run(
                RunRecord(
                    run_id=effective_run_id,
                    dataset=dataset,
                    method="provchain",
                    config_hash=cfg_sha,
                    git_commit=git_commit,
                    data_manifest_hash=manifest_sha,
                    seed=cfg.runtime.seed,
                    status="FAILED",
                    started_at=started_at,
                    finished_at=datetime.now(tz=UTC).isoformat(),
                    metrics={"error": f"{type(exc).__name__}: {exc}"},
                    artifacts_path=run_dir.as_posix(),
                ),
                registry_path=registry_path,
            )
        raise

    finished_at = datetime.now(tz=UTC).isoformat()
    if record_to_registry:
        record_run(
            RunRecord(
                run_id=effective_run_id,
                dataset=dataset,
                method="provchain",
                config_hash=cfg_sha,
                git_commit=git_commit,
                data_manifest_hash=manifest_sha,
                seed=cfg.runtime.seed,
                status="OK",
                started_at=started_at,
                finished_at=finished_at,
                metrics=output.metrics,
                artifacts_path=run_dir.as_posix(),
            ),
            registry_path=registry_path,
        )

    return PipelineRunOutput(
        run_id=output.run_id,
        dataset=output.dataset,
        artifacts_dir=output.artifacts_dir,
        registry_path=registry_path,
        config_hash=output.config_hash,
        data_manifest_hash=output.data_manifest_hash,
        motif_catalogue_sha256=output.motif_catalogue_sha256,
        alerts_json_sha256=output.alerts_json_sha256,
        total_motifs=output.total_motifs,
        total_alerts=output.total_alerts,
        total_chains=output.total_chains,
        reason_completeness=output.reason_completeness,
        metrics=output.metrics,
    )
