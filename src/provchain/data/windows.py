"""Behaviour units and tumbling-window sequence construction (Section 8.2, Phase 3a).

Constructs per-process tumbling windows aligned to each process's first event in
a UTC day partition, derives parent process types from observed process-creation
events (never assuming a single OS-specific operation name), collapses consecutive
identical action tokens into run-length items (retaining raw event IDs for exact
motif coverage), and deduplicates sequences losslessly with respect to ``gap_s``.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import duckdb

from provchain.data.abstraction import abstract_file, abstract_netflow, abstract_process
from provchain.data.manifest import DatasetManifest
from provchain.data.schema import DatasetSchemaConfig, OSFamily
from provchain.data.views import register_dataset_views

Direction = Literal["in", "out"]
ActionToken = tuple[Direction, str, str]  # (direction, operation, peer_label)

# Process-creation operations observed across supported OS families.
# Matching is strictly limited to operations actually present in the dataset.
PROCESS_CREATION_OPS: frozenset[str] = frozenset(
    {"EVENT_FORK", "EVENT_CLONE", "EVENT_VFORK", "EVENT_CREATE_PROCESS"}
)

NS_PER_SECOND = 1_000_000_000


@dataclass(frozen=True)
class NodeInfo:
    """Resolved node metadata needed for windowing, scoring, and chaining."""

    node_id: str
    node_type: str
    label: str
    display_name: str


@dataclass(frozen=True)
class CleanedEvent:
    """One cleaned, deduplicated event directed in information-flow order."""

    event_id: str
    day: str
    src_node: str
    dst_node: str
    operation: str
    timestamp_rec: int
    dup_count: int = 1


@dataclass(frozen=True)
class CollapsedItem:
    """Run-collapsed consecutive identical action token inside a behaviour unit."""

    token: ActionToken
    ts_ns: int
    end_ts_ns: int
    repeat_count: int
    event_ids: tuple[str, ...]


@dataclass(frozen=True)
class BehaviourUnit:
    """A single ``(process_id, day, window_k)`` behaviour unit."""

    unit_id: str
    day: str
    process_id: str
    process_type: str
    parent_type: str | None
    window_k: int
    first_ts_ns: int
    last_ts_ns: int
    items: tuple[CollapsedItem, ...]
    total_raw_tokens: int
    event_ids: frozenset[str]


@dataclass(frozen=True)
class DeduplicatedSequence:
    """Multiplicity-weighted unique sequence preserving exact ``gap_s`` semantics."""

    process_type: str
    tokens: tuple[ActionToken, ...]
    rel_timestamps_ns: tuple[int, ...]
    multiplicity: int
    day_counts: dict[str, int]
    unit_timestamps_ns: tuple[tuple[str, int], ...]
    example_unit_ids: tuple[str, ...]


@dataclass(frozen=True)
class NodeCatalog:
    """In-memory abstract-label lookup built once from a dataset's node tables."""

    os_family: OSFamily
    nodes: dict[str, NodeInfo]

    def get(self, node_id: str) -> NodeInfo:
        """Return resolved node info, yielding an explicit ``UNK:node`` orphan entry."""
        info = self.nodes.get(node_id)
        if info is not None:
            return info
        return NodeInfo(
            node_id=node_id,
            node_type="UNK:node",
            label="UNK:node",
            display_name=node_id,
        )


def format_action_token(token: ActionToken) -> str:
    """Render an action token ``(d, op, peer_label)`` in human-readable form."""
    direction, op, peer = token
    arrow = "<-" if direction == "in" else "->"
    return f"{direction}:{op}{arrow}{peer}"


def build_node_catalog(
    con: duckdb.DuckDBPyConnection,
    os_family: OSFamily,
) -> NodeCatalog:
    """Load node tables from registered DuckDB views and abstract every node label.

    Args:
        con: DuckDB connection with ``file_nodes``, ``subject_nodes``, ``netflow_nodes``.
        os_family: Dataset OS family governing abstraction rules.

    Returns:
        :class:`NodeCatalog` mapping canonical ``node_id`` (``hash_id``) to :class:`NodeInfo`.

    Complexity:
        O(N) time and space in the total number of node rows N.
    """
    nodes: dict[str, NodeInfo] = {}

    for node_id, path_name, cmdline in con.execute(
        "SELECT node_id, path_name, cmdline FROM subject_nodes"
    ).fetchall():
        nid = str(node_id)
        raw_path = str(path_name) if path_name is not None else None
        raw_cmd = str(cmdline) if cmdline is not None else None
        label = abstract_process(raw_path, cmdline=raw_cmd, os_family=os_family)
        display = raw_path if (raw_path and raw_path.lower() != "none") else (raw_cmd or nid)
        nodes[nid] = NodeInfo(node_id=nid, node_type="subject", label=label, display_name=display)

    for node_id, path_name in con.execute("SELECT node_id, path_name FROM file_nodes").fetchall():
        nid = str(node_id)
        raw_path = str(path_name) if path_name is not None else None
        label = abstract_file(raw_path, os_family=os_family)
        display = raw_path if (raw_path and raw_path.lower() != "none") else "file:UNK"
        nodes[nid] = NodeInfo(node_id=nid, node_type="file", label=label, display_name=display)

    # Raw IPs remain display-only attributes and never enter abstract labels.
    for node_id, remote_ip, remote_port in con.execute(
        "SELECT node_id, remote_ip, remote_port FROM netflow_nodes"
    ).fetchall():
        nid = str(node_id)
        rip = str(remote_ip) if remote_ip is not None else None
        rport = str(remote_port) if remote_port is not None else None
        label = abstract_netflow(rip, rport)
        display = f"{rip or 'UNK'}:{rport or 'UNK'}"
        nodes[nid] = NodeInfo(node_id=nid, node_type="netflow", label=label, display_name=display)

    return NodeCatalog(os_family=os_family, nodes=nodes)


def derive_parent_types(
    events: Sequence[CleanedEvent],
    catalog: NodeCatalog,
    existing_parents: dict[str, str] | None = None,
) -> dict[str, str]:
    """Derive ``child_process_id -> parent_process_label`` from observed creation events.

    Args:
        events: Cleaned events ordered by ``(timestamp_rec, event_uuid)``.
        catalog: Node abstraction catalog.
        existing_parents: Optional parent map carried across earlier days.

    Returns:
        Updated mapping from child ``node_id`` to parent abstract process label.

    Complexity:
        O(E) time in the number of events E.
    """
    parents = dict(existing_parents) if existing_parents else {}
    for ev in events:
        if ev.operation not in PROCESS_CREATION_OPS:
            continue
        if ev.src_node == ev.dst_node:
            continue
        src_info = catalog.get(ev.src_node)
        dst_info = catalog.get(ev.dst_node)
        if src_info.node_type == "subject" and dst_info.node_type == "subject":
            parents.setdefault(ev.dst_node, src_info.label)
    return parents


def build_behaviour_units(
    events: Iterable[CleanedEvent],
    catalog: NodeCatalog,
    *,
    day: str,
    width_s: int,
    parent_types: dict[str, str] | None = None,
) -> list[BehaviourUnit]:
    """Build run-collapsed tumbling-window behaviour units for one UTC day.

    Events are sorted deterministically by ``(timestamp_rec, event_id, direction)``.
    For process-to-process events (and self-loops), both endpoints receive their
    respective ``out`` (src) and ``in`` (dst) action tokens, preserving ``d in {in, out}``.

    Args:
        events: Cleaned events for a single UTC day partition.
        catalog: Node abstraction catalog.
        day: UTC day label ``YYYY-MM-DD``.
        width_s: Tumbling window width ``W`` in seconds (strictly positive).
        parent_types: Optional map from process ID to parent abstract process label.

    Returns:
        Deterministically ordered list of :class:`BehaviourUnit`.

    Raises:
        ValueError: If ``width_s <= 0``.

    Complexity:
        O(E log E) time and O(E) space for E incident process-event pairs.
    """
    if width_s <= 0:
        raise ValueError(f"window width_s must be positive, got {width_s}")
    width_ns = width_s * NS_PER_SECOND
    parents = parent_types or {}

    # Accumulate (timestamp_rec, event_id, direction, op, peer_label) per process instance.
    per_proc: dict[str, list[tuple[int, str, Direction, str, str]]] = defaultdict(list)
    for ev in events:
        src_info = catalog.get(ev.src_node)
        dst_info = catalog.get(ev.dst_node)
        if src_info.node_type == "subject":
            per_proc[ev.src_node].append(
                (ev.timestamp_rec, ev.event_id, "out", ev.operation, dst_info.label)
            )
        if dst_info.node_type == "subject":
            per_proc[ev.dst_node].append(
                (ev.timestamp_rec, ev.event_id, "in", ev.operation, src_info.label)
            )

    units: list[BehaviourUnit] = []
    for proc_id in sorted(per_proc):
        proc_events = sorted(per_proc[proc_id])
        proc_info = catalog.get(proc_id)
        anchor_ts = proc_events[0][0]
        parent_label = parents.get(proc_id)

        buckets: dict[int, list[tuple[int, str, Direction, str, str]]] = defaultdict(list)
        for rec in proc_events:
            window_k = (rec[0] - anchor_ts) // width_ns
            buckets[window_k].append(rec)

        for window_k in sorted(buckets):
            bucket = buckets[window_k]
            items: list[CollapsedItem] = []
            unit_eids: set[str] = set()
            run_token: ActionToken | None = None
            run_start_ts = 0
            run_end_ts = 0
            run_eids: list[str] = []

            for ts_ns, eid, direction, op, peer_label in bucket:
                tok: ActionToken = (direction, op, peer_label)
                unit_eids.add(eid)
                if run_token is None:
                    run_token = tok
                    run_start_ts = ts_ns
                    run_end_ts = ts_ns
                    run_eids = [eid]
                elif tok == run_token:
                    run_end_ts = ts_ns
                    run_eids.append(eid)
                else:
                    items.append(
                        CollapsedItem(
                            token=run_token,
                            ts_ns=run_start_ts,
                            end_ts_ns=run_end_ts,
                            repeat_count=len(run_eids),
                            event_ids=tuple(run_eids),
                        )
                    )
                    run_token = tok
                    run_start_ts = ts_ns
                    run_end_ts = ts_ns
                    run_eids = [eid]

            if run_token is not None:
                items.append(
                    CollapsedItem(
                        token=run_token,
                        ts_ns=run_start_ts,
                        end_ts_ns=run_end_ts,
                        repeat_count=len(run_eids),
                        event_ids=tuple(run_eids),
                    )
                )

            units.append(
                BehaviourUnit(
                    unit_id=f"{day}:{proc_id}:{window_k}",
                    day=day,
                    process_id=proc_id,
                    process_type=proc_info.label,
                    parent_type=parent_label,
                    window_k=window_k,
                    first_ts_ns=bucket[0][0],
                    last_ts_ns=bucket[-1][0],
                    items=tuple(items),
                    total_raw_tokens=len(bucket),
                    event_ids=frozenset(unit_eids),
                )
            )
    return units


def deduplicate_sequences(
    units: Sequence[BehaviourUnit],
    *,
    gap_s: int,
    max_examples: int = 5,
) -> dict[str, list[DeduplicatedSequence]]:
    """Deduplicate identical ``(process_type, sequence, clamped_deltas)`` pairs.

    Clamping each consecutive inter-token delta to ``gap_s * 1e9 + 1`` preserves
    exact subsequence time-gap semantics because all deltas are non-negative.

    Args:
        units: Behaviour units (from benign training days during mining).
        gap_s: Maximum allowed inter-token gap ``g`` in seconds.
        max_examples: Maximum deterministic example unit IDs retained per pattern key.

    Returns:
        Mapping ``process_type -> sorted list of DeduplicatedSequence``.

    Complexity:
        O(U * L) time and space where U is unit count and L is average collapsed length.
    """
    if gap_s <= 0:
        raise ValueError(f"gap_s must be positive, got {gap_s}")
    cap_delta = gap_s * NS_PER_SECOND + 1

    grouped: dict[
        tuple[str, tuple[ActionToken, ...], tuple[int, ...]],
        tuple[int, dict[str, int], list[tuple[str, int]], list[str]],
    ] = {}

    for unit in sorted(units, key=lambda u: (u.process_type, u.day, u.unit_id)):
        if not unit.items:
            continue
        tokens = tuple(item.token for item in unit.items)
        deltas = tuple(
            min(unit.items[i].ts_ns - unit.items[i - 1].ts_ns, cap_delta)
            for i in range(1, len(unit.items))
        )
        key = (unit.process_type, tokens, deltas)
        if key not in grouped:
            grouped[key] = (0, {}, [], [])
        mult, day_counts, unit_ts, examples = grouped[key]
        day_counts[unit.day] = day_counts.get(unit.day, 0) + 1
        unit_ts.append((unit.day, unit.first_ts_ns))
        if len(examples) < max_examples:
            examples.append(unit.unit_id)
        grouped[key] = (mult + 1, day_counts, unit_ts, examples)

    by_type: dict[str, list[DeduplicatedSequence]] = defaultdict(list)
    for (ptype, tokens, deltas), (mult, day_counts, unit_ts, examples) in sorted(grouped.items()):
        rel_ts: list[int] = [0]
        acc = 0
        for d in deltas:
            acc += d
            rel_ts.append(acc)
        by_type[ptype].append(
            DeduplicatedSequence(
                process_type=ptype,
                tokens=tokens,
                rel_timestamps_ns=tuple(rel_ts),
                multiplicity=mult,
                day_counts=dict(sorted(day_counts.items())),
                unit_timestamps_ns=tuple(sorted(unit_ts)),
                example_unit_ids=tuple(examples),
            )
        )
    return dict(sorted(by_type.items()))


def load_day_cleaned_events(
    con: duckdb.DuckDBPyConnection,
    dataset_dir: Path,
    manifest: DatasetManifest,
    schema_cfg: DatasetSchemaConfig,
    day: str,
) -> tuple[list[CleanedEvent], dict[str, int]]:
    """Load and deduplicate one single day partition via DuckDB file pruning.

    Registers only ``part-<day>.parquet`` so unrelated day files are never scanned.
    Drops only rows with null timestamps or null/blank endpoints, returning exact counts.

    Args:
        con: Open writable DuckDB connection.
        dataset_dir: Raw dataset root containing ``manifest.json``.
        manifest: Parsed :class:`DatasetManifest`.
        schema_cfg: Discovered :class:`DatasetSchemaConfig`.
        day: Single UTC day string ``YYYY-MM-DD``.

    Returns:
        Tuple of ``(ordered CleanedEvent list, cleaning counts dict)``.

    Complexity:
        O(E_day log E_day) time and O(E_day) memory for one day partition.
    """
    register_dataset_views(con, dataset_dir, manifest, schema_cfg, days=[day])

    counts_row = con.execute(
        """
        SELECT
            count(*)::BIGINT,
            coalesce(sum(CASE WHEN timestamp_rec IS NULL THEN 1 ELSE 0 END), 0)::BIGINT,
            coalesce(sum(CASE WHEN timestamp_rec IS NOT NULL AND (
                src_node IS NULL OR trim(src_node) = ''
                OR dst_node IS NULL OR trim(dst_node) = ''
            ) THEN 1 ELSE 0 END), 0)::BIGINT
        FROM raw_events
        """
    ).fetchone()
    raw_total = int(counts_row[0]) if counts_row else 0
    dropped_ts = int(counts_row[1]) if counts_row else 0
    dropped_ep = int(counts_row[2]) if counts_row else 0

    rows = con.execute(
        """
        WITH valid AS (
            SELECT
                src_node,
                dst_node,
                coalesce(operation, 'UNK') AS operation,
                timestamp_rec,
                event_uuid
            FROM raw_events
            WHERE timestamp_rec IS NOT NULL
              AND src_node IS NOT NULL AND trim(src_node) <> ''
              AND dst_node IS NOT NULL AND trim(dst_node) <> ''
        )
        SELECT
            min(event_uuid) AS event_id,
            src_node,
            dst_node,
            operation,
            timestamp_rec,
            count(*)::BIGINT AS dup_count
        FROM valid
        GROUP BY src_node, dst_node, operation, timestamp_rec
        ORDER BY timestamp_rec ASC, event_id ASC
        """
    ).fetchall()

    events = [
        CleanedEvent(
            event_id=str(eid),
            day=day,
            src_node=str(src),
            dst_node=str(dst),
            operation=str(op),
            timestamp_rec=int(ts),
            dup_count=int(dup_cnt),
        )
        for eid, src, dst, op, ts, dup_cnt in rows
    ]
    dup_extra = sum(ev.dup_count - 1 for ev in events if ev.dup_count > 1)
    self_loops = sum(1 for ev in events if ev.src_node == ev.dst_node)
    stats = {
        "raw_events": raw_total,
        "dropped_null_timestamp": dropped_ts,
        "dropped_null_endpoints": dropped_ep,
        "cleaned_unique_events": len(events),
        "exact_duplicate_extra_rows": dup_extra,
        "self_loops": self_loops,
    }
    return events, stats
