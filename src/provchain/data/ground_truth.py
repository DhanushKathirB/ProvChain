"""Read-only ground-truth loader and node-table join (Phase 2, Rule 14).

Reads PIDSMaker Orthrus ground-truth CSV files and split/attack-window metadata
from ``data/ground_truth/<dataset>/``, converts local attack window timestamps to
UTC epoch nanoseconds using ``zoneinfo``, joins UUIDs to the dataset node tables,
and raises :class:`GroundTruthAmbiguityError` if any label cannot be mapped
unambiguously (Section 3 blocker rule).
"""

from __future__ import annotations

import ast
import csv
import datetime as dt
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import duckdb


class GroundTruthError(ValueError):
    """Raised when ground-truth metadata or CSV files are missing or malformed."""


class GroundTruthAmbiguityError(GroundTruthError):
    """Blocker: raised when ground-truth labels cannot map unambiguously to node tables."""


@dataclass(frozen=True)
class AttackWindow:
    """Time window of a single labelled attack, converted to UTC epoch nanoseconds."""

    attack_name: str
    local_filename: str
    start_local: str
    end_local: str
    timezone: str
    start_ns: int
    end_ns: int
    start_utc_iso: str
    end_utc_iso: str


@dataclass(frozen=True)
class GroundTruthEntry:
    """One read-only row parsed from an Orthrus ground-truth CSV."""

    attack_name: str
    node_uuid: str
    expected_type: str | None
    description: str
    csv_index_id: int | None


@dataclass(frozen=True)
class GroundTruthJoinReport:
    """Audit report of joining read-only ground-truth labels to node tables."""

    dataset: str
    pidsmaker_commit: str
    convention: str
    total_rows: int
    unique_uuids: int
    matched_count: int
    match_rate: float
    unmatched_uuids: tuple[str, ...]
    per_attack_counts: dict[str, dict[str, int]]
    ambiguity_issues: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "unmatched_uuids": list(self.unmatched_uuids),
            "ambiguity_issues": list(self.ambiguity_issues),
        }


@dataclass(frozen=True)
class GroundTruthDataset:
    """Read-only ground-truth mapping, split dates, and attack windows for one dataset."""

    dataset: str
    pidsmaker_commit: str
    convention: str
    timezone: str
    train_days: tuple[str, ...]
    val_days: tuple[str, ...]
    test_days: tuple[str, ...]
    unused_days: tuple[str, ...]
    attack_windows: tuple[AttackWindow, ...]
    malicious_nodes: frozenset[str]
    malicious_uuids: frozenset[str]
    per_attack_nodes: dict[str, frozenset[str]]
    join_report: GroundTruthJoinReport

    def is_malicious(self, node_id: str) -> bool:
        """Return True if canonical ``node_id`` (or UUID) belongs to the malicious set."""
        return node_id in self.malicious_nodes or node_id in self.malicious_uuids

    def split_for_day(self, day: str) -> str:
        """Return ``train``, ``val``, ``test``, ``unused``, or ``unknown`` for ``day``."""
        if day in self.train_days:
            return "train"
        if day in self.val_days:
            return "val"
        if day in self.test_days:
            return "test"
        if day in self.unused_days:
            return "unused"
        return "unknown"


def _local_to_utc_ns(local_str: str, timezone: str) -> tuple[int, str]:
    """Convert a naive local timestamp string ``YYYY-MM-DD HH:MM:SS`` to UTC epoch ns."""
    tz = ZoneInfo(timezone)
    naive = dt.datetime.strptime(local_str, "%Y-%m-%d %H:%M:%S")
    aware_utc = naive.replace(tzinfo=tz).astimezone(dt.UTC)
    epoch = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
    delta = aware_utc - epoch
    ns = (delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000
    return ns, aware_utc.isoformat()


def _parse_label_dict(raw: str) -> tuple[str | None, str]:
    """Parse Orthrus dict string such as ``{'subject': 'None nginx'}``."""
    text = raw.strip()
    if not text:
        return None, ""
    try:
        parsed = ast.literal_eval(text)
    except (SyntaxError, ValueError):
        return None, text
    if isinstance(parsed, dict) and parsed:
        key, val = next(iter(parsed.items()))
        return str(key), str(val)
    return None, text


def _read_gt_csv(path: Path, attack_name: str) -> list[GroundTruthEntry]:
    entries: list[GroundTruthEntry] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.reader(fh):
            if not row or not row[0].strip():
                continue
            node_uuid = row[0].strip()
            expected_type, desc = _parse_label_dict(row[1]) if len(row) > 1 else (None, "")
            csv_idx: int | None = None
            if len(row) > 2 and row[2].strip():
                try:
                    csv_idx = int(row[2].strip())
                except ValueError:
                    csv_idx = None
            entries.append(
                GroundTruthEntry(
                    attack_name=attack_name,
                    node_uuid=node_uuid,
                    expected_type=expected_type,
                    description=desc,
                    csv_index_id=csv_idx,
                )
            )
    return entries


def load_ground_truth_config(gt_dir: Path) -> dict[str, Any]:
    """Read ``<gt_dir>/config.json`` produced by ``scripts/fetch_ground_truth.py``."""
    cfg_path = gt_dir / "config.json"
    if not cfg_path.is_file():
        raise GroundTruthError(
            f"Ground-truth config not found: {cfg_path}. Run scripts/fetch_ground_truth.py first."
        )
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise GroundTruthError(f"Ground-truth config must be a JSON object: {cfg_path}")
    return raw


def _nodes_view_has_column(con: duckdb.DuckDBPyConnection, view_name: str, column: str) -> bool:
    desc = con.execute(f"DESCRIBE {view_name}").fetchall()
    return any(str(row[0]).lower() == column.lower() for row in desc)


def load_and_join_ground_truth(
    gt_dir: Path,
    con: duckdb.DuckDBPyConnection,
    *,
    nodes_view: str = "all_nodes",
    fail_on_ambiguity: bool = True,
) -> GroundTruthDataset:
    """Load read-only ground-truth CSVs and join them to the dataset node tables.

    Joins CSV ``node_uuid`` against ``all_nodes.node_uuid`` (falling back to
    ``node_id`` when ``node_uuid`` is absent) and returns canonical event ``node_id``
    values (``hash_id`` in ``pidsmaker/datasets``) alongside ``malicious_uuids``.

    Args:
        gt_dir: Directory ``data/ground_truth/<dataset>/`` containing ``config.json`` and CSVs.
        con: Open DuckDB connection with ``nodes_view`` registered.
        nodes_view: Combined nodes view (``node_id``, optional ``node_uuid``, ``index_id``,
            ``node_type``).
        fail_on_ambiguity: If True, raise :class:`GroundTruthAmbiguityError` on any
            duplicate-across-tables, type mismatch, or index_id disagreement.

    Returns:
        :class:`GroundTruthDataset` with match report, splits, and UTC attack windows.

    Raises:
        GroundTruthError: If files are missing or malformed.
        GroundTruthAmbiguityError: If ambiguous mappings are detected and
            ``fail_on_ambiguity=True``.

    Complexity:
        O(G log N) lookup of G ground-truth UUIDs against node tables of size N.
    """
    cfg = load_ground_truth_config(gt_dir)
    dataset = str(cfg["dataset"])
    commit = str(cfg["pidsmaker_commit"])
    convention = str(cfg.get("ground_truth_convention", "orthrus"))
    timezone = str(cfg.get("timezone") or "UTC")

    entries: list[GroundTruthEntry] = []
    for file_info in cfg.get("ground_truth_files", []):
        local_name = str(file_info["local_filename"])
        csv_path = gt_dir / local_name
        if not csv_path.is_file():
            raise GroundTruthError(f"Missing ground-truth CSV: {csv_path}")
        attack_name = Path(local_name).stem.removeprefix("node_")
        entries.extend(_read_gt_csv(csv_path, attack_name))

    attack_windows: list[AttackWindow] = []
    for win in cfg.get("attack_to_time_window", []):
        local_name = str(win["local_filename"])
        win_tz = str(win.get("timezone") or timezone)
        start_ns, start_iso = _local_to_utc_ns(str(win["start_local"]), win_tz)
        end_ns, end_iso = _local_to_utc_ns(str(win["end_local"]), win_tz)
        attack_windows.append(
            AttackWindow(
                attack_name=Path(local_name).stem.removeprefix("node_"),
                local_filename=local_name,
                start_local=str(win["start_local"]),
                end_local=str(win["end_local"]),
                timezone=win_tz,
                start_ns=start_ns,
                end_ns=end_ns,
                start_utc_iso=start_iso,
                end_utc_iso=end_iso,
            )
        )

    join_col = "node_uuid" if _nodes_view_has_column(con, nodes_view, "node_uuid") else "node_id"
    unique_uuids = sorted({e.node_uuid for e in entries})
    matches_by_uuid: dict[str, list[tuple[str, int | None, str]]] = {}
    if unique_uuids:
        placeholders = ", ".join("?" for _ in unique_uuids)
        rows = con.execute(
            f"SELECT node_id, {join_col} AS join_key, index_id, node_type FROM {nodes_view} "
            f"WHERE {join_col} IN ({placeholders})",
            unique_uuids,
        ).fetchall()
        for node_id, join_key, index_id, node_type in rows:
            uid = str(join_key)
            idx = int(index_id) if index_id is not None else None
            matches_by_uuid.setdefault(uid, []).append((str(node_id), idx, str(node_type)))

    ambiguity_issues: list[str] = []
    for uid, hits in sorted(matches_by_uuid.items()):
        if len(hits) > 1:
            ambiguity_issues.append(f"UUID {uid} matches multiple node-table rows: {hits}")

    matched_uuids: set[str] = set()
    matched_node_ids: set[str] = set()
    unmatched_uuids: list[str] = []
    per_attack_matched_ids: dict[str, set[str]] = {}
    per_attack_total_uuids: dict[str, set[str]] = {}
    per_attack_matched_uuids: dict[str, set[str]] = {}

    for entry in entries:
        per_attack_total_uuids.setdefault(entry.attack_name, set()).add(entry.node_uuid)
        entry_hits = matches_by_uuid.get(entry.node_uuid)
        if not entry_hits:
            unmatched_uuids.append(entry.node_uuid)
            continue
        matched_uuids.add(entry.node_uuid)
        per_attack_matched_uuids.setdefault(entry.attack_name, set()).add(entry.node_uuid)
        if len(entry_hits) == 1:
            canonical_id, db_idx, db_type = entry_hits[0]
            matched_node_ids.add(canonical_id)
            per_attack_matched_ids.setdefault(entry.attack_name, set()).add(canonical_id)
            if entry.expected_type is not None and entry.expected_type != db_type:
                ambiguity_issues.append(
                    f"Type mismatch for {entry.node_uuid} ({entry.attack_name}): "
                    f"csv={entry.expected_type} vs table={db_type}"
                )
            if (
                entry.csv_index_id is not None
                and db_idx is not None
                and entry.csv_index_id != db_idx
            ):
                ambiguity_issues.append(
                    f"index_id mismatch for {entry.node_uuid} ({entry.attack_name}): "
                    f"csv={entry.csv_index_id} vs table={db_idx}"
                )

    unique_unmatched = tuple(sorted(set(unmatched_uuids)))
    match_rate = (len(matched_uuids) / len(unique_uuids)) if unique_uuids else 0.0
    if unique_uuids and not matched_uuids:
        ambiguity_issues.append(
            f"Zero ground-truth UUIDs matched node tables for {dataset} "
            f"({len(unique_uuids)} total)."
        )

    per_attack_counts: dict[str, dict[str, int]] = {}
    per_attack_nodes: dict[str, frozenset[str]] = {}
    for attack_name, all_ids in sorted(per_attack_total_uuids.items()):
        hit_uuids = per_attack_matched_uuids.get(attack_name, set())
        per_attack_counts[attack_name] = {
            "total_uuids": len(all_ids),
            "matched_uuids": len(hit_uuids),
            "unmatched_uuids": len(all_ids - hit_uuids),
        }
        per_attack_nodes[attack_name] = frozenset(per_attack_matched_ids.get(attack_name, set()))

    if fail_on_ambiguity and ambiguity_issues:
        joined = "\n  - ".join(ambiguity_issues[:20])
        raise GroundTruthAmbiguityError(
            f"Ambiguous ground-truth mapping for {dataset} ({len(ambiguity_issues)} issue(s)):\n"
            f"  - {joined}"
        )

    report = GroundTruthJoinReport(
        dataset=dataset,
        pidsmaker_commit=commit,
        convention=convention,
        total_rows=len(entries),
        unique_uuids=len(unique_uuids),
        matched_count=len(matched_uuids),
        match_rate=match_rate,
        unmatched_uuids=unique_unmatched,
        per_attack_counts=per_attack_counts,
        ambiguity_issues=tuple(ambiguity_issues),
    )

    return GroundTruthDataset(
        dataset=dataset,
        pidsmaker_commit=commit,
        convention=convention,
        timezone=timezone,
        train_days=tuple(str(d) for d in cfg.get("train_dates", [])),
        val_days=tuple(str(d) for d in cfg.get("val_dates", [])),
        test_days=tuple(str(d) for d in cfg.get("test_dates", [])),
        unused_days=tuple(str(d) for d in cfg.get("unused_dates", [])),
        attack_windows=tuple(attack_windows),
        malicious_nodes=frozenset(matched_node_ids),
        malicious_uuids=frozenset(matched_uuids),
        per_attack_nodes=per_attack_nodes,
        join_report=report,
    )
