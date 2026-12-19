"""Dataset data-quality report generator (Section 7, Section 8.1, Phase 2).

Computes events per day, node counts by type, distinct ``operation`` values with
counts, cleaning rates (orphans, duplicates, self-loops, non-monotonic timestamps),
entity-abstraction vocabulary statistics and UNK rates (flagging >20% UNK),
degree distribution summary, edge-direction confirmation, and ground-truth join
coverage. Exports both JSON and Markdown.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import duckdb

from provchain.data.abstraction import (
    abstract_file,
    abstract_netflow,
    abstract_process,
    is_unk_label,
)
from provchain.data.clean import CleaningStats, compute_cleaning_stats
from provchain.data.ground_truth import GroundTruthDataset, load_and_join_ground_truth
from provchain.data.manifest import DatasetManifest, load_manifest
from provchain.data.schema import (
    DatasetSchemaConfig,
    EdgeDirectionCheck,
    OSFamily,
    discover_schema,
    verify_edge_direction,
)
from provchain.data.views import list_available_days, register_dataset_views

UNK_FLAG_THRESHOLD = 0.20


@dataclass(frozen=True)
class AbstractionClassStats:
    """Vocabulary size, UNK rate, flag, and top labels for one node class."""

    node_class: str
    total_nodes: int
    vocabulary_size: int
    unk_count: int
    unk_rate: float
    unk_flagged: bool
    top_labels: tuple[tuple[str, int], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "top_labels": [{"label": lbl, "count": cnt} for lbl, cnt in self.top_labels],
        }


@dataclass(frozen=True)
class DegreeDistributionSummary:
    """Summary quantiles of node total degree over cleaned unique events."""

    num_active_nodes: int
    min_degree: int
    p50_degree: float
    p90_degree: float
    p99_degree: float
    p999_degree: float
    max_degree: int
    mean_degree: float

    def to_dict(self) -> dict[str, int | float]:
        return asdict(self)


@dataclass(frozen=True)
class DataQualityReport:
    """Complete data-quality profile for one dataset."""

    dataset: str
    manifest_hash: str
    os_family: OSFamily
    available_days: tuple[str, ...]
    missing_split_days: dict[str, list[str]]
    events_per_day: tuple[dict[str, Any], ...]
    node_counts_by_type: dict[str, int]
    operations: tuple[dict[str, Any], ...]
    edge_direction_checks: tuple[dict[str, Any], ...]
    cleaning: dict[str, int]
    orphan_rate: float
    duplicate_rate: float
    degree_summary: dict[str, int | float]
    abstraction: dict[str, dict[str, Any]]
    ground_truth: dict[str, Any] | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset": self.dataset,
            "manifest_hash": self.manifest_hash,
            "os_family": self.os_family,
            "available_days": list(self.available_days),
            "missing_split_days": self.missing_split_days,
            "events_per_day": list(self.events_per_day),
            "node_counts_by_type": self.node_counts_by_type,
            "operations": list(self.operations),
            "edge_direction_checks": list(self.edge_direction_checks),
            "cleaning": self.cleaning,
            "orphan_rate": self.orphan_rate,
            "duplicate_rate": self.duplicate_rate,
            "degree_summary": self.degree_summary,
            "abstraction": self.abstraction,
            "ground_truth": self.ground_truth,
        }


def _profile_process_abstraction(
    con: duckdb.DuckDBPyConnection,
    os_family: OSFamily,
    *,
    top_n: int = 15,
) -> AbstractionClassStats:
    rows = con.execute(
        "SELECT path_name, cmdline, count(*)::BIGINT AS cnt "
        "FROM subject_nodes GROUP BY path_name, cmdline"
    ).fetchall()
    counts: Counter[str] = Counter()
    total = 0
    for path_name, cmdline, cnt in rows:
        n = int(cnt)
        total += n
        label = abstract_process(
            str(path_name) if path_name is not None else None,
            cmdline=str(cmdline) if cmdline is not None else None,
            os_family=os_family,
        )
        counts[label] += n
    unk_count = sum(v for k, v in counts.items() if is_unk_label(k))
    unk_rate = (unk_count / total) if total else 0.0
    return AbstractionClassStats(
        node_class="subject",
        total_nodes=total,
        vocabulary_size=len(counts),
        unk_count=unk_count,
        unk_rate=unk_rate,
        unk_flagged=unk_rate > UNK_FLAG_THRESHOLD,
        top_labels=tuple(counts.most_common(top_n)),
    )


def _profile_file_abstraction(
    con: duckdb.DuckDBPyConnection,
    os_family: OSFamily,
    *,
    top_n: int = 15,
) -> AbstractionClassStats:
    rows = con.execute(
        "SELECT path_name, count(*)::BIGINT AS cnt FROM file_nodes GROUP BY path_name"
    ).fetchall()
    counts: Counter[str] = Counter()
    total = 0
    for path_name, cnt in rows:
        n = int(cnt)
        total += n
        label = abstract_file(
            str(path_name) if path_name is not None else None, os_family=os_family
        )
        counts[label] += n
    unk_count = sum(v for k, v in counts.items() if is_unk_label(k))
    unk_rate = (unk_count / total) if total else 0.0
    return AbstractionClassStats(
        node_class="file",
        total_nodes=total,
        vocabulary_size=len(counts),
        unk_count=unk_count,
        unk_rate=unk_rate,
        unk_flagged=unk_rate > UNK_FLAG_THRESHOLD,
        top_labels=tuple(counts.most_common(top_n)),
    )


def _profile_netflow_abstraction(
    con: duckdb.DuckDBPyConnection,
    *,
    top_n: int = 15,
) -> AbstractionClassStats:
    rows = con.execute(
        "SELECT remote_ip, remote_port, count(*)::BIGINT AS cnt "
        "FROM netflow_nodes GROUP BY remote_ip, remote_port"
    ).fetchall()
    counts: Counter[str] = Counter()
    total = 0
    for remote_ip, remote_port, cnt in rows:
        n = int(cnt)
        total += n
        label = abstract_netflow(
            str(remote_ip) if remote_ip is not None else None,
            str(remote_port) if remote_port is not None else None,
        )
        counts[label] += n
    unk_count = sum(v for k, v in counts.items() if is_unk_label(k))
    unk_rate = (unk_count / total) if total else 0.0
    return AbstractionClassStats(
        node_class="netflow",
        total_nodes=total,
        vocabulary_size=len(counts),
        unk_count=unk_count,
        unk_rate=unk_rate,
        unk_flagged=unk_rate > UNK_FLAG_THRESHOLD,
        top_labels=tuple(counts.most_common(top_n)),
    )


def _compute_degree_summary(con: duckdb.DuckDBPyConnection) -> DegreeDistributionSummary:
    row = con.execute(
        """
        WITH valid AS (
            SELECT src_node, dst_node
            FROM raw_events
            WHERE timestamp_rec IS NOT NULL
              AND src_node IS NOT NULL AND trim(src_node) <> ''
              AND dst_node IS NOT NULL AND trim(dst_node) <> ''
        ),
        endpoints AS (
            SELECT src_node AS node_id FROM valid
            UNION ALL
            SELECT dst_node AS node_id FROM valid
        ),
        degrees AS (
            SELECT node_id, count(*)::BIGINT AS deg
            FROM endpoints
            GROUP BY node_id
        )
        SELECT
            count(*)::BIGINT,
            coalesce(min(deg), 0)::BIGINT,
            coalesce(quantile_cont(deg, 0.50), 0.0)::DOUBLE,
            coalesce(quantile_cont(deg, 0.90), 0.0)::DOUBLE,
            coalesce(quantile_cont(deg, 0.99), 0.0)::DOUBLE,
            coalesce(quantile_cont(deg, 0.999), 0.0)::DOUBLE,
            coalesce(max(deg), 0)::BIGINT,
            coalesce(avg(deg), 0.0)::DOUBLE
        FROM degrees
        """
    ).fetchone()
    if row is None:
        return DegreeDistributionSummary(0, 0, 0.0, 0.0, 0.0, 0.0, 0, 0.0)
    return DegreeDistributionSummary(
        num_active_nodes=int(row[0]),
        min_degree=int(row[1]),
        p50_degree=float(row[2]),
        p90_degree=float(row[3]),
        p99_degree=float(row[4]),
        p999_degree=float(row[5]),
        max_degree=int(row[6]),
        mean_degree=float(row[7]),
    )


def build_quality_report(
    con: duckdb.DuckDBPyConnection,
    dataset_dir: Path,
    *,
    gt_dir: Path | None = None,
    manifest: DatasetManifest | None = None,
    schema_cfg: DatasetSchemaConfig | None = None,
    days: list[str] | None = None,
    fail_on_gt_ambiguity: bool = True,
) -> DataQualityReport:
    """Compute a complete :class:`DataQualityReport` for a dataset using DuckDB.

    Args:
        con: Open writable DuckDB connection configured with memory/temp limits.
        dataset_dir: Path to downloaded dataset directory containing ``manifest.json``.
        gt_dir: Optional ground-truth directory ``data/ground_truth/<dataset>/``.
        manifest: Optional pre-parsed manifest.
        schema_cfg: Optional pre-discovered schema config.
        days: Optional day filter for partition pruning.
        fail_on_gt_ambiguity: Whether ambiguous ground-truth joins raise immediately.

    Returns:
        Populated :class:`DataQualityReport`.

    Complexity:
        O(E log E_day + N) out-of-core DuckDB scans plus O(U) abstraction over distinct strings.
    """
    resolved_manifest = manifest if manifest is not None else load_manifest(dataset_dir)
    resolved_schema = schema_cfg if schema_cfg is not None else discover_schema(resolved_manifest)
    available_days = list_available_days(resolved_manifest)
    selected_days = days if days is not None else available_days

    register_dataset_views(
        con,
        dataset_dir,
        resolved_manifest,
        resolved_schema,
        days=selected_days if selected_days else None,
    )

    gt_dataset: GroundTruthDataset | None = None
    missing_split_days: dict[str, list[str]] = {}
    if gt_dir is not None and (gt_dir / "config.json").is_file():
        gt_dataset = load_and_join_ground_truth(
            gt_dir,
            con,
            fail_on_ambiguity=fail_on_gt_ambiguity,
        )
        available_set = set(available_days)
        for role, split_days in (
            ("train", gt_dataset.train_days),
            ("val", gt_dataset.val_days),
            ("test", gt_dataset.test_days),
            ("unused", gt_dataset.unused_days),
        ):
            missing = sorted(d for d in split_days if d not in available_set)
            if missing:
                missing_split_days[role] = missing

    day_rows = con.execute(
        "SELECT event_day, count(*)::BIGINT AS cnt "
        "FROM raw_events GROUP BY event_day ORDER BY event_day"
    ).fetchall()
    events_per_day = tuple(
        {
            "day": str(day),
            "event_count": int(cnt),
            "split_role": gt_dataset.split_for_day(str(day)) if gt_dataset else "unknown",
        }
        for day, cnt in day_rows
    )

    node_rows = con.execute(
        "SELECT node_type, count(*)::BIGINT AS cnt "
        "FROM all_nodes GROUP BY node_type ORDER BY node_type"
    ).fetchall()
    node_counts = {str(nt): int(cnt) for nt, cnt in node_rows}
    node_counts["total"] = sum(node_counts.values())

    op_rows = con.execute(
        "SELECT coalesce(operation, 'UNK') AS op, count(*)::BIGINT AS cnt "
        "FROM raw_events GROUP BY op ORDER BY cnt DESC, op ASC"
    ).fetchall()
    operations = tuple({"operation": str(op), "count": int(cnt)} for op, cnt in op_rows)

    direction_checks: list[EdgeDirectionCheck] = verify_edge_direction(con)
    cleaning: CleaningStats = compute_cleaning_stats(
        con,
        days=selected_days if selected_days else None,
    )
    orphan_rate = (
        cleaning.orphan_events / cleaning.cleaned_unique_events
        if cleaning.cleaned_unique_events
        else 0.0
    )
    duplicate_rate = (
        cleaning.exact_duplicate_extra_rows / cleaning.retained_raw_events
        if cleaning.retained_raw_events
        else 0.0
    )
    degree_summary = _compute_degree_summary(con)

    abs_subj = _profile_process_abstraction(con, resolved_schema.os_family)
    abs_file = _profile_file_abstraction(con, resolved_schema.os_family)
    abs_net = _profile_netflow_abstraction(con)
    abstraction = {
        "subject": abs_subj.to_dict(),
        "file": abs_file.to_dict(),
        "netflow": abs_net.to_dict(),
    }

    return DataQualityReport(
        dataset=resolved_manifest.database,
        manifest_hash=resolved_manifest.manifest_hash,
        os_family=resolved_schema.os_family,
        available_days=tuple(available_days),
        missing_split_days=missing_split_days,
        events_per_day=events_per_day,
        node_counts_by_type=node_counts,
        operations=operations,
        edge_direction_checks=tuple(asdict(c) for c in direction_checks),
        cleaning=cleaning.to_dict(),
        orphan_rate=orphan_rate,
        duplicate_rate=duplicate_rate,
        degree_summary=degree_summary.to_dict(),
        abstraction=abstraction,
        ground_truth=gt_dataset.join_report.to_dict() if gt_dataset else None,
    )


def render_quality_markdown(report: DataQualityReport) -> str:
    """Render a :class:`DataQualityReport` as concise Markdown."""
    lines = [
        f"# Data-Quality Report: `{report.dataset}`",
        "",
        f"- **Manifest SHA-256**: `{report.manifest_hash}`",
        f"- **OS Family**: `{report.os_family}`",
        f"- **Available Days ({len(report.available_days)})**: "
        f"`{', '.join(report.available_days)}`",
        f"- **Orphan Rate (unique events)**: `{report.orphan_rate:.6%}`",
        f"- **Duplicate Rate (retained raw events)**: `{report.duplicate_rate:.6%}`",
        "",
    ]

    if report.missing_split_days:
        lines.append("## Missing Split Dates (Present in PIDSMaker Config, Absent in HF)")
        lines.append("")
        for role, missing in sorted(report.missing_split_days.items()):
            lines.append(f"- `{role}`: `{', '.join(missing)}`")
        lines.append("")

    lines.extend(
        [
            "## Events Per Day",
            "",
            "| Day | Split Role | Events |",
            "| --- | --- | ---: |",
        ]
    )
    for row in report.events_per_day:
        lines.append(f"| `{row['day']}` | `{row['split_role']}` | {row['event_count']:,} |")

    lines.extend(["", "## Node Counts by Type", "", "| Type | Count |", "| --- | ---: |"])
    for nt, cnt in sorted(report.node_counts_by_type.items()):
        lines.append(f"| `{nt}` | {cnt:,} |")

    lines.extend(["", "## Cleaning Counts", "", "| Metric | Count |", "| --- | ---: |"])
    for key, val in report.cleaning.items():
        lines.append(f"| `{key}` | {val:,} |")

    lines.extend(
        [
            "",
            "## Edge Direction Confirmation",
            "",
            "| Operation | Expected | Checked | Matching | Reversed | Other | Confirmed |",
            "| --- | --- | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    for chk in report.edge_direction_checks:
        lines.append(
            f"| `{chk['operation']}` | `{chk['expected_src_type']}->{chk['expected_dst_type']}` "
            f"| {chk['total_checked']:,} | {chk['matching_count']:,} "
            f"| {chk['reversed_count']:,} | {chk['other_count']:,} | `{chk['confirmed']}` |"
        )

    lines.extend(
        [
            "",
            "## Observed Operations",
            "",
            "| Operation | Count |",
            "| --- | ---: |",
        ]
    )
    for op in report.operations:
        lines.append(f"| `{op['operation']}` | {op['count']:,} |")

    lines.extend(
        [
            "",
            "## Entity Abstraction & UNK Rates (>20% Flagged)",
            "",
            "| Class | Total Nodes | Vocab Size | UNK Count | UNK Rate | Flagged (>20%) |",
            "| --- | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    for cls_name in ("subject", "file", "netflow"):
        stats = report.abstraction[cls_name]
        lines.append(
            f"| `{cls_name}` | {stats['total_nodes']:,} | {stats['vocabulary_size']:,} "
            f"| {stats['unk_count']:,} | {stats['unk_rate']:.2%} | `{stats['unk_flagged']}` |"
        )
        top_str = ", ".join(f"`{t['label']}` ({t['count']:,})" for t in stats["top_labels"][:10])
        lines.append(f"  - Top labels ({cls_name}): {top_str}")

    deg = report.degree_summary
    lines.extend(
        [
            "",
            "## Degree Distribution Summary (Raw Valid Events)",
            "",
            "| Active Nodes | Min | P50 | P90 | P99 | P99.9 | Max | Mean |",
            "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            f"| {deg['num_active_nodes']:,} | {deg['min_degree']:,} "
            f"| {deg['p50_degree']:.1f} | {deg['p90_degree']:.1f} | {deg['p99_degree']:.1f} "
            f"| {deg['p999_degree']:.1f} | {deg['max_degree']:,} | {deg['mean_degree']:.2f} |",
        ]
    )

    if report.ground_truth is not None:
        gt = report.ground_truth
        lines.extend(
            [
                "",
                "## Ground-Truth Join Coverage (Read-Only)",
                "",
                f"- **PIDSMaker Commit**: `{gt['pidsmaker_commit']}`",
                f"- **Convention**: `{gt['convention']}`",
                f"- **Unique UUIDs**: {gt['unique_uuids']:,} (rows: {gt['total_rows']:,})",
                f"- **Matched**: {gt['matched_count']:,} (`{gt['match_rate']:.2%}`)",
                f"- **Unmatched UUIDs ({len(gt['unmatched_uuids'])})**: "
                + (
                    ", ".join(f"`{u}`" for u in gt["unmatched_uuids"][:20])
                    if gt["unmatched_uuids"]
                    else "none"
                ),
            ]
        )
        lines.append("")
        lines.append("| Attack | Total UUIDs | Matched | Unmatched |")
        lines.append("| --- | ---: | ---: | ---: |")
        for name, counts in sorted(gt["per_attack_counts"].items()):
            lines.append(
                f"| `{name}` | {counts['total_uuids']:,} | {counts['matched_uuids']:,} "
                f"| {counts['unmatched_uuids']:,} |"
            )

    lines.append("")
    return "\n".join(lines)


def write_quality_report(report: DataQualityReport, output_dir: Path) -> tuple[Path, Path]:
    """Write ``report.json`` and ``report.md`` into ``output_dir``."""
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "report.json"
    md_path = output_dir / "report.md"
    json_path.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_quality_markdown(report), encoding="utf-8")
    return json_path, md_path
