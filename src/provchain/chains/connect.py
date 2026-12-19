"""Bounded time-respecting minimum-cost alert connection search (Section 8.8, Phase 3e).

Runs Dijkstra-like bounded searches from every alert node in both forward
(information-flow) and backward (reverse-causal) directions:
  - maximum hops ``depth`` (default 5)
  - timestamps strictly non-decreasing along forward causal order
  - total path span ``<= max_span_s * 1e9`` (default 3,600 s)
  - hub vertices cannot be intermediate relays (may still be alert endpoints)
  - complexity guard: at most ``max_expanded_nodes`` (default 5,000) expansions per
    alert per direction; truncations are counted and logged.
"""

from __future__ import annotations

import heapq
import logging
from dataclasses import dataclass

from provchain.chains.build_graph import DayGraph
from provchain.config import ChainsConfig
from provchain.data.windows import NS_PER_SECOND

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConnectingPath:
    """A minimum-cost time-respecting path linking two alert nodes."""

    src_alert_id: str
    dst_alert_id: str
    direction_found: str  # "forward" | "backward"
    cost: float
    hops: int
    node_ids: tuple[str, ...]
    edge_ids: tuple[str, ...]


@dataclass(frozen=True)
class ConnectionResult:
    """All retained minimum-cost alert-connecting paths plus truncation diagnostics."""

    paths: tuple[ConnectingPath, ...]
    expansions_truncated: int
    total_states_expanded: int


def _is_dominated(
    settled: list[tuple[int, int]],
    hops: int,
    anchor_ts: int,
    *,
    forward: bool,
) -> bool:
    """Return True if an earlier lower-or-equal-cost settled state dominates ``(hops, anchor_ts)``.

    Because edge costs are strictly positive (``>= 1.0``), Dijkstra settles states in
    non-decreasing cost order. An earlier state dominates when it used at most as many
    hops AND retains at least as permissive a span anchor (later anchor going forward,
    earlier anchor going backward).
    """
    if forward:
        return any(p_hops <= hops and p_anchor >= anchor_ts for p_hops, p_anchor in settled)
    return any(p_hops <= hops and p_anchor <= anchor_ts for p_hops, p_anchor in settled)


def _search_direction(
    day_graph: DayGraph,
    start_vid: int,
    *,
    forward: bool,
    depth: int,
    max_span_ns: int,
    max_expanded_nodes: int,
    edge_endpoints: list[tuple[int, int]],
    ev_ts: list[int],
    ev_cost: list[float],
) -> tuple[dict[tuple[int, int], tuple[float, tuple[int, ...], tuple[int, ...]]], int, bool]:
    """Bounded time-respecting search returning best path per reached alert pair."""
    g = day_graph.graph
    hubs = day_graph.hub_vids
    alerts = day_graph.alert_vids

    # Heap item: (cost, hops, vertex, last_ts, anchor_ts, path_eids, path_vids)
    # anchor_ts is -1 before taking the first edge.
    heap: list[tuple[float, int, int, int, int, tuple[int, ...], tuple[int, ...]]] = [
        (0.0, 0, start_vid, -1, -1, (), (start_vid,))
    ]
    settled_by_state: dict[tuple[int, int], list[tuple[int, int]]] = {}
    best_alert_paths: dict[tuple[int, int], tuple[float, tuple[int, ...], tuple[int, ...]]] = {}
    expanded = 0
    truncated = False
    mode = "out" if forward else "in"

    while heap:
        cost, hops, u, last_ts, anchor_ts, path_eids, path_vids = heapq.heappop(heap)

        if expanded >= max_expanded_nodes:
            truncated = True
            break

        state_key = (u, last_ts)
        settled = settled_by_state.get(state_key)
        if settled is not None and _is_dominated(settled, hops, anchor_ts, forward=forward):
            continue
        if settled is None:
            settled_by_state[state_key] = [(hops, anchor_ts)]
        else:
            settled.append((hops, anchor_ts))

        # Record connection to another alert (hubs can be alert endpoints).
        if u != start_vid and u in alerts:
            pair = (start_vid, u) if forward else (u, start_vid)
            cur_best = best_alert_paths.get(pair)
            if cur_best is None or cost < cur_best[0]:
                if forward:
                    best_alert_paths[pair] = (cost, path_eids, path_vids)
                else:
                    # Reverse backward path so stored order respects non-decreasing timestamps.
                    best_alert_paths[pair] = (
                        cost,
                        tuple(reversed(path_eids)),
                        tuple(reversed(path_vids)),
                    )

        # Hubs may never serve as intermediate relay nodes.
        if u != start_vid and u in hubs:
            continue
        if hops >= depth:
            continue

        expanded += 1
        inc_edges = g.incident(u, mode=mode)
        for eidx in inc_edges:
            ts = ev_ts[eidx]
            if anchor_ts >= 0:
                if forward:
                    if ts < last_ts or (ts - anchor_ts) > max_span_ns:
                        continue
                else:
                    if ts > last_ts or (anchor_ts - ts) > max_span_ns:
                        continue
                new_anchor = anchor_ts
            else:
                new_anchor = ts

            src_v, dst_v = edge_endpoints[eidx]
            nxt = dst_v if forward else src_v
            if nxt in path_vids:
                continue
            nxt_settled = settled_by_state.get((nxt, ts))
            if nxt_settled is not None and _is_dominated(
                nxt_settled, hops + 1, new_anchor, forward=forward
            ):
                continue
            new_cost = cost + ev_cost[eidx]
            heapq.heappush(
                heap,
                (
                    new_cost,
                    hops + 1,
                    nxt,
                    ts,
                    new_anchor,
                    (*path_eids, int(eidx)),
                    (*path_vids, nxt),
                ),
            )

    return best_alert_paths, expanded, truncated


def connect_alerts(day_graph: DayGraph, cfg: ChainsConfig) -> ConnectionResult:
    """Connect alert nodes via bounded forward and backward time-respecting search.

    Args:
        day_graph: Daily directed provenance graph with costs and hub flags.
        cfg: Validated chains configuration section.

    Returns:
        :class:`ConnectionResult` containing minimum-cost paths per connected pair.

    Complexity:
        O(|A| * max_expanded_nodes * avg_deg) bounded strictly by ``max_expanded_nodes``.
    """
    if len(day_graph.alert_vids) < 2 or day_graph.graph.ecount() == 0:
        return ConnectionResult(paths=(), expansions_truncated=0, total_states_expanded=0)

    g = day_graph.graph
    v_node_ids = g.vs["node_id"]
    e_event_ids = g.es["event_id"]
    edge_endpoints = [(int(s), int(t)) for s, t in g.get_edgelist()]
    ev_ts = [int(t) for t in g.es["timestamp_rec"]]
    ev_cost = [float(c) for c in g.es["cost"]]
    max_span_ns = cfg.max_span_s * NS_PER_SECOND

    best_by_pair: dict[tuple[int, int], tuple[str, float, tuple[int, ...], tuple[int, ...]]] = {}
    total_expanded = 0
    truncations = 0

    for start_vid in sorted(day_graph.alert_vids):
        for forward, label in ((True, "forward"), (False, "backward")):
            found, exp_cnt, was_trunc = _search_direction(
                day_graph,
                start_vid,
                forward=forward,
                depth=cfg.depth,
                max_span_ns=max_span_ns,
                max_expanded_nodes=cfg.max_expanded_nodes,
                edge_endpoints=edge_endpoints,
                ev_ts=ev_ts,
                ev_cost=ev_cost,
            )
            total_expanded += exp_cnt
            if was_trunc:
                truncations += 1
            for pair, (cost, e_idxs, v_idxs) in found.items():
                existing = best_by_pair.get(pair)
                if existing is None or cost < existing[1]:
                    best_by_pair[pair] = (label, cost, e_idxs, v_idxs)

    if truncations > 0:
        logger.warning(
            "Chain search truncated on day=%s: %d alert-direction searches hit cap=%d",
            day_graph.day,
            truncations,
            cfg.max_expanded_nodes,
        )

    paths: list[ConnectingPath] = []
    for (src_vid, dst_vid), (label, cost, e_idxs, v_idxs) in sorted(best_by_pair.items()):
        paths.append(
            ConnectingPath(
                src_alert_id=str(v_node_ids[src_vid]),
                dst_alert_id=str(v_node_ids[dst_vid]),
                direction_found=label,
                cost=cost,
                hops=len(e_idxs),
                node_ids=tuple(str(v_node_ids[v]) for v in v_idxs),
                edge_ids=tuple(str(e_event_ids[e]) for e in e_idxs),
            )
        )

    return ConnectionResult(
        paths=tuple(paths),
        expansions_truncated=truncations,
        total_states_expanded=total_expanded,
    )
