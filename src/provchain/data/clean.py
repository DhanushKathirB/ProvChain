"""Explicitly counted cleaning and normalisation rules over events and nodes (Phase 2).

Rules (Section 7, Rule 6):
  - Only events with null timestamps or null endpoints may be dropped, and every
    count is recorded and logged (never dropped silently).
  - Exact duplicate events ``(src_node, dst_node, operation, timestamp_rec)`` collapse
    into one event with ``dup_count >= 1``.
  - Self-loops (``src_node == dst_node``) are flagged with ``is_self_loop = TRUE``.
  - Events whose endpoints are absent from node tables are flagged as orphans and kept
    with type label ``UNK:<side>`` (resolved later to ``UNK:unknown`` / ``UNK:<type>``).
  - Non-monotonic timestamps in raw order are counted and logged.
  - Unresolved node names (SQL NULL, empty, ``None``, ``NA``, ``null``) are counted.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from typing import Any

import duckdb

logger = logging.getLogger(__name__)

NULL_TEXT_SQL = "('none', 'na', 'null', '', '<unknown>', 'unknown')"


@dataclass(frozen=True)
class CleaningStats:
    """Explicit counts produced by applying cleaning rules."""

    total_raw_events: int
    dropped_null_timestamp: int
    dropped_null_endpoints: int
    dropped_total: int
    retained_raw_events: int
    cleaned_unique_events: int
    exact_duplicate_groups: int
    exact_duplicate_extra_rows: int
    non_monotonic_timestamps: int
    self_loops: int
    orphan_src_events: int
    orphan_dst_events: int
    orphan_events: int
    unresolved_process_names: int
    unresolved_file_names: int
    unresolved_netflow_endpoints: int

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


def is_null_text_expr(column_sql: str) -> str:
    """Return a SQL boolean expression matching SQL NULL or framework null tokens."""
    return f"({column_sql} IS NULL OR lower(trim({column_sql})) IN {NULL_TEXT_SQL})"


def create_cleaned_events_view(
    con: duckdb.DuckDBPyConnection,
    *,
    raw_events_view: str = "raw_events",
    nodes_view: str = "all_nodes",
    output_view: str = "cleaned_events",
) -> None:
    """Register the canonical deduplicated, flagged ``cleaned_events`` DuckDB view.

    Drops only rows with null ``timestamp_rec``, ``src_node``, or ``dst_node``.
    Collapses exact duplicate ``(event_day, src_node, dst_node, operation, timestamp_rec)``
    rows using deterministic ``min(event_uuid)`` tie-breaking and preserves ``dup_count``.

    Args:
        con: Open writable DuckDB connection.
        raw_events_view: Source canonical events view.
        nodes_view: Combined nodes view (``node_id``, ``node_type``).
        output_view: Target view name.

    Complexity:
        O(1) to define the SQL view; O(E log E) when materialized per day.
    """
    con.execute(
        f"""
        CREATE OR REPLACE VIEW {output_view} AS
        WITH filtered AS (
            SELECT
                src_node,
                dst_node,
                coalesce(operation, 'UNK') AS operation,
                timestamp_rec,
                event_uuid,
                event_day
            FROM {raw_events_view}
            WHERE timestamp_rec IS NOT NULL
              AND src_node IS NOT NULL
              AND dst_node IS NOT NULL
              AND trim(src_node) <> ''
              AND trim(dst_node) <> ''
        ),
        dedup AS (
            SELECT
                event_day,
                src_node,
                dst_node,
                operation,
                timestamp_rec,
                min(event_uuid) AS event_uuid,
                count(*)::BIGINT AS dup_count
            FROM filtered
            GROUP BY event_day, src_node, dst_node, operation, timestamp_rec
        )
        SELECT
            d.event_day,
            d.src_node,
            d.dst_node,
            d.operation,
            d.timestamp_rec,
            d.event_uuid,
            d.dup_count,
            (d.src_node = d.dst_node) AS is_self_loop,
            (s.node_id IS NULL) AS src_is_orphan,
            (t.node_id IS NULL) AS dst_is_orphan,
            coalesce(s.node_type, 'UNK:node') AS src_node_type,
            coalesce(t.node_type, 'UNK:node') AS dst_node_type
        FROM dedup d
        LEFT JOIN {nodes_view} s ON d.src_node = s.node_id
        LEFT JOIN {nodes_view} t ON d.dst_node = t.node_id
        """
    )


def compute_cleaning_stats(
    con: duckdb.DuckDBPyConnection,
    *,
    days: list[str] | None = None,
    raw_events_view: str = "raw_events",
    nodes_view: str = "all_nodes",
    subject_view: str = "subject_nodes",
    file_view: str = "file_nodes",
    netflow_view: str = "netflow_nodes",
) -> CleaningStats:
    """Compute exact cleaning counts across raw events and node tables day by day.

    Iterates one day at a time when ``days`` is supplied so peak DuckDB memory stays
    bounded on large datasets (Section 8.12).

    Args:
        con: Open DuckDB connection with dataset views registered.
        days: Optional list of ``YYYY-MM-DD`` days to process sequentially.
        raw_events_view: Name of raw canonical events view.
        nodes_view: Combined nodes view.
        subject_view: Subject node table view.
        file_view: File node table view.
        netflow_view: Netflow node table view.

    Returns:
        :class:`CleaningStats` with zero silent drops.

    Complexity:
        O(E log E_day + N) time where E_day is the largest single-day event partition.
    """
    target_days: list[str | None]
    if days is not None:
        target_days = list(days)
    else:
        day_rows = con.execute(
            f"SELECT DISTINCT event_day FROM {raw_events_view} ORDER BY event_day"
        ).fetchall()
        target_days = [str(r[0]) for r in day_rows if r[0] is not None] or [None]

    total_raw = 0
    dropped_null_ts = 0
    dropped_null_ep = 0
    retained_raw = 0
    cleaned_unique = 0
    dup_groups = 0
    dup_extra = 0
    non_monotonic = 0
    self_loops = 0
    orphan_src = 0
    orphan_dst = 0
    orphan_any = 0

    for day in target_days:
        where_clause = "WHERE event_day = ?" if day is not None else ""
        params: list[Any] = [day] if day is not None else []

        raw_row = con.execute(
            f"""
            WITH day_raw AS (
                SELECT
                    src_node,
                    dst_node,
                    operation,
                    timestamp_rec,
                    lag(timestamp_rec) OVER () AS prev_ts
                FROM {raw_events_view}
                {where_clause}
            )
            SELECT
                count(*)::BIGINT,
                coalesce(sum(CASE WHEN timestamp_rec IS NULL THEN 1 ELSE 0 END), 0)::BIGINT,
                coalesce(sum(CASE WHEN timestamp_rec IS NOT NULL AND (
                    src_node IS NULL OR trim(src_node) = ''
                    OR dst_node IS NULL OR trim(dst_node) = ''
                ) THEN 1 ELSE 0 END), 0)::BIGINT,
                coalesce(sum(CASE WHEN prev_ts IS NOT NULL AND timestamp_rec IS NOT NULL
                    AND timestamp_rec < prev_ts THEN 1 ELSE 0 END), 0)::BIGINT
            FROM day_raw
            """,
            params,
        ).fetchone()
        if raw_row is not None:
            total_raw += int(raw_row[0])
            dropped_null_ts += int(raw_row[1])
            dropped_null_ep += int(raw_row[2])
            non_monotonic += int(raw_row[3])

        dedup_row = con.execute(
            f"""
            WITH valid AS (
                SELECT
                    src_node,
                    dst_node,
                    coalesce(operation, 'UNK') AS operation,
                    timestamp_rec
                FROM {raw_events_view}
                {where_clause + " AND" if where_clause else "WHERE"}
                    timestamp_rec IS NOT NULL
                    AND src_node IS NOT NULL AND trim(src_node) <> ''
                    AND dst_node IS NOT NULL AND trim(dst_node) <> ''
            ),
            dedup AS (
                SELECT
                    src_node,
                    dst_node,
                    operation,
                    timestamp_rec,
                    count(*)::BIGINT AS dup_count
                FROM valid
                GROUP BY src_node, dst_node, operation, timestamp_rec
            ),
            flagged AS (
                SELECT
                    d.dup_count,
                    (d.src_node = d.dst_node) AS is_self_loop,
                    (s.node_id IS NULL) AS src_orphan,
                    (t.node_id IS NULL) AS dst_orphan
                FROM dedup d
                LEFT JOIN {nodes_view} s ON d.src_node = s.node_id
                LEFT JOIN {nodes_view} t ON d.dst_node = t.node_id
            )
            SELECT
                coalesce(sum(dup_count), 0)::BIGINT,
                count(*)::BIGINT,
                coalesce(sum(CASE WHEN dup_count > 1 THEN 1 ELSE 0 END), 0)::BIGINT,
                coalesce(sum(CASE WHEN dup_count > 1 THEN dup_count - 1 ELSE 0 END), 0)::BIGINT,
                coalesce(sum(CASE WHEN is_self_loop THEN 1 ELSE 0 END), 0)::BIGINT,
                coalesce(sum(CASE WHEN src_orphan THEN 1 ELSE 0 END), 0)::BIGINT,
                coalesce(sum(CASE WHEN dst_orphan THEN 1 ELSE 0 END), 0)::BIGINT,
                coalesce(sum(CASE WHEN src_orphan OR dst_orphan THEN 1 ELSE 0 END), 0)::BIGINT
            FROM flagged
            """,
            params,
        ).fetchone()
        if dedup_row is not None:
            retained_raw += int(dedup_row[0])
            cleaned_unique += int(dedup_row[1])
            dup_groups += int(dedup_row[2])
            dup_extra += int(dedup_row[3])
            self_loops += int(dedup_row[4])
            orphan_src += int(dedup_row[5])
            orphan_dst += int(dedup_row[6])
            orphan_any += int(dedup_row[7])

    null_path_expr = is_null_text_expr("path_name")
    subj_unk_row = con.execute(
        f"SELECT coalesce(sum(CASE WHEN {null_path_expr} THEN 1 ELSE 0 END), 0)::BIGINT "
        f"FROM {subject_view}"
    ).fetchone()
    file_unk_row = con.execute(
        f"SELECT coalesce(sum(CASE WHEN {null_path_expr} THEN 1 ELSE 0 END), 0)::BIGINT "
        f"FROM {file_view}"
    ).fetchone()
    net_unk_row = con.execute(
        f"SELECT coalesce(sum(CASE WHEN {is_null_text_expr('remote_ip')} "
        f"AND {is_null_text_expr('remote_port')} THEN 1 ELSE 0 END), 0)::BIGINT "
        f"FROM {netflow_view}"
    ).fetchone()

    stats = CleaningStats(
        total_raw_events=total_raw,
        dropped_null_timestamp=dropped_null_ts,
        dropped_null_endpoints=dropped_null_ep,
        dropped_total=dropped_null_ts + dropped_null_ep,
        retained_raw_events=retained_raw,
        cleaned_unique_events=cleaned_unique,
        exact_duplicate_groups=dup_groups,
        exact_duplicate_extra_rows=dup_extra,
        non_monotonic_timestamps=non_monotonic,
        self_loops=self_loops,
        orphan_src_events=orphan_src,
        orphan_dst_events=orphan_dst,
        orphan_events=orphan_any,
        unresolved_process_names=int(subj_unk_row[0]) if subj_unk_row else 0,
        unresolved_file_names=int(file_unk_row[0]) if file_unk_row else 0,
        unresolved_netflow_endpoints=int(net_unk_row[0]) if net_unk_row else 0,
    )
    logger.info(
        "cleaning stats: raw=%d dropped_ts=%d dropped_ep=%d dup_extra=%d "
        "non_monotonic=%d self_loops=%d orphans=%d",
        stats.total_raw_events,
        stats.dropped_null_timestamp,
        stats.dropped_null_endpoints,
        stats.exact_duplicate_extra_rows,
        stats.non_monotonic_timestamps,
        stats.self_loops,
        stats.orphan_events,
    )
    return stats
