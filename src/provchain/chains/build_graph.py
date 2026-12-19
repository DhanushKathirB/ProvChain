"""Build daily directed ``igraph`` provenance graphs in information-flow order (Phase 3e).

Edge cost is ``c(e) = 1 + beta * (1 - S_norm(e))`` where ``S_norm(e)`` normalizes
event score ``S(e)`` onto ``[0, 1]`` within the day so connecting paths prefer
higher-anomaly edges.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import igraph as ig

from provchain.chains.hubs import HubList
from provchain.data.windows import CleanedEvent, NodeCatalog
from provchain.scoring.novelty import DayScoringResult


class _GraphLike(Protocol):
    """Minimal structural typing for untyped ``python-igraph`` ``Graph`` objects."""

    vs: Any
    es: Any

    def ecount(self) -> int: ...

    def incident(self, vertex: int, mode: str = "all") -> list[int]: ...

    def get_edgelist(self) -> list[tuple[int, int]]: ...


@dataclass(frozen=True)
class DayGraph:
    """Directed daily provenance graph wrapped with fast ID lookups."""

    day: str
    graph: _GraphLike
    node_id_to_vid: dict[str, int]
    alert_vids: frozenset[int]
    hub_vids: frozenset[int]
    max_event_score: float


def build_day_graph(
    day: str,
    events: Sequence[CleanedEvent],
    scoring: DayScoringResult,
    catalog: NodeCatalog,
    alert_nodes: frozenset[str],
    hubs: HubList | None,
    *,
    beta: float = 2.0,
) -> DayGraph:
    """Construct a directed ``igraph.Graph`` for one day's scored events.

    Args:
        day: UTC day string ``YYYY-MM-DD``.
        events: Cleaned unique events of the day.
        scoring: Deviation scores and reason records for the day.
        catalog: Node abstraction catalog.
        alert_nodes: Node IDs meeting or exceeding the calibrated alert threshold.
        hubs: Optional benign hub list (``None`` disables hub control for ablation).
        beta: Anomaly preference weight in edge cost ``1 + beta * (1 - S_norm)``.

    Returns:
        :class:`DayGraph` ready for time-respecting path search.

    Complexity:
        O(V + E) time and memory in day vertices V and edges E.
    """
    node_ids_set: set[str] = set(alert_nodes)
    for ev in events:
        node_ids_set.add(ev.src_node)
        node_ids_set.add(ev.dst_node)

    ordered_nids = sorted(node_ids_set)
    nid_to_vid = {nid: idx for idx, nid in enumerate(ordered_nids)}

    graph = ig.Graph(n=len(ordered_nids), directed=True)
    node_types: list[str] = []
    node_labels: list[str] = []
    display_names: list[str] = []
    node_scores: list[float] = []
    is_alert_flags: list[bool] = []
    is_hub_flags: list[bool] = []
    alert_vids: set[int] = set()
    hub_vids: set[int] = set()

    for idx, nid in enumerate(ordered_nids):
        info = catalog.get(nid)
        is_alert = nid in alert_nodes
        is_hub = hubs.is_hub(nid, info.label) if hubs is not None else False
        node_types.append(info.node_type)
        node_labels.append(info.label)
        display_names.append(info.display_name)
        node_scores.append(scoring.node_scores.get(nid, 0.0))
        is_alert_flags.append(is_alert)
        is_hub_flags.append(is_hub)
        if is_alert:
            alert_vids.add(idx)
        if is_hub:
            hub_vids.add(idx)

    graph.vs["node_id"] = ordered_nids
    graph.vs["node_type"] = node_types
    graph.vs["label"] = node_labels
    graph.vs["display_name"] = display_names
    graph.vs["score"] = node_scores
    graph.vs["is_alert"] = is_alert_flags
    graph.vs["is_hub"] = is_hub_flags

    max_score = max(scoring.edge_scores.values(), default=0.0)
    edge_pairs: list[tuple[int, int]] = []
    edge_ids: list[str] = []
    edge_ts: list[int] = []
    edge_ops: list[str] = []
    edge_scores: list[float] = []
    edge_costs: list[float] = []

    for ev in sorted(events, key=lambda e: (e.timestamp_rec, e.event_id)):
        s_val = scoring.edge_scores.get(ev.event_id, 0.0)
        s_norm = min(1.0, max(0.0, s_val / max_score)) if max_score > 0.0 else 0.0
        cost = 1.0 + beta * (1.0 - s_norm)
        edge_pairs.append((nid_to_vid[ev.src_node], nid_to_vid[ev.dst_node]))
        edge_ids.append(ev.event_id)
        edge_ts.append(ev.timestamp_rec)
        edge_ops.append(ev.operation)
        edge_scores.append(s_val)
        edge_costs.append(cost)

    if edge_pairs:
        graph.add_edges(edge_pairs)
        graph.es["event_id"] = edge_ids
        graph.es["timestamp_rec"] = edge_ts
        graph.es["operation"] = edge_ops
        graph.es["score"] = edge_scores
        graph.es["cost"] = edge_costs

    return DayGraph(
        day=day,
        graph=graph,
        node_id_to_vid=nid_to_vid,
        alert_vids=frozenset(alert_vids),
        hub_vids=frozenset(hub_vids),
        max_event_score=max_score,
    )
