"""Assemble connected alerts into ranked causal chains and orphan records (Phase 3e).

Chains are weakly connected components of the union of alert nodes and minimum-cost
connecting paths. Components with fewer than ``min_alerts`` (default 2) alert nodes
are recorded as orphans and excluded from kept chains by default; ranked chains are
capped at ``top_k`` (default 20).
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass

import igraph as ig

from provchain.chains.build_graph import DayGraph
from provchain.chains.connect import ConnectionResult, connect_alerts
from provchain.config import ChainsConfig

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CausalChain:
    """One ranked multi-alert causal chain for a single day."""

    chain_id: str
    day: str
    rank: int
    score: float
    alert_node_ids: tuple[str, ...]
    node_ids: tuple[str, ...]
    edge_ids: tuple[str, ...]
    connecting_path_count: int


@dataclass(frozen=True)
class ChainAssemblyResult:
    """Kept chains, orphan alerts, and truncation statistics for one day."""

    day: str
    chains: tuple[CausalChain, ...]
    orphan_alert_ids: tuple[str, ...]
    total_components_before_topk: int
    chains_truncated_by_topk: int
    expansions_truncated: int
    total_states_expanded: int


def _make_chain_id(day: str, rank: int, alert_node_ids: tuple[str, ...]) -> str:
    payload = f"{day}|" + "|".join(alert_node_ids)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:10]
    return f"{day}:chain:{rank:03d}:{digest}"


def assemble_chains(
    day_graph: DayGraph,
    cfg: ChainsConfig,
    *,
    connections: ConnectionResult | None = None,
) -> ChainAssemblyResult:
    """Group connected alerts into weakly connected causal chains and rank top-K.

    Args:
        day_graph: Daily directed provenance graph with alert scores.
        cfg: Validated chains configuration section.
        connections: Optional precomputed :class:`ConnectionResult`.

    Returns:
        :class:`ChainAssemblyResult` separating kept top-K chains from orphan alerts.

    Complexity:
        O(V_c + E_c + C log C) for union subgraph components C.
    """
    conn = connections if connections is not None else connect_alerts(day_graph, cfg)
    g = day_graph.graph
    if not day_graph.alert_vids:
        return ChainAssemblyResult(
            day=day_graph.day,
            chains=(),
            orphan_alert_ids=(),
            total_components_before_topk=0,
            chains_truncated_by_topk=0,
            expansions_truncated=conn.expansions_truncated,
            total_states_expanded=conn.total_states_expanded,
        )

    v_node_ids = [str(x) for x in g.vs["node_id"]]
    v_scores = [float(x) for x in g.vs["score"]]
    nid_to_score = dict(zip(v_node_ids, v_scores, strict=True))
    alert_ids_all = {v_node_ids[v] for v in day_graph.alert_vids}

    union_nodes: set[str] = set(alert_ids_all)
    union_edges: set[str] = set()
    edge_lookup: dict[str, tuple[str, str]] = {}
    if g.ecount() > 0:
        for edge, eid in zip(g.es, g.es["event_id"], strict=True):
            edge_lookup[str(eid)] = (v_node_ids[edge.source], v_node_ids[edge.target])

    for path in conn.paths:
        union_nodes.update(path.node_ids)
        union_edges.update(path.edge_ids)

    ordered_nodes = sorted(union_nodes)
    local_idx = {nid: i for i, nid in enumerate(ordered_nodes)}
    ug = ig.Graph(n=len(ordered_nodes), directed=False)
    ug_edges = [
        (local_idx[edge_lookup[eid][0]], local_idx[edge_lookup[eid][1]])
        for eid in sorted(union_edges)
        if eid in edge_lookup
    ]
    if ug_edges:
        ug.add_edges(ug_edges)

    components = ug.connected_components(mode="weak")
    raw_chains: list[tuple[float, tuple[str, ...], tuple[str, ...], tuple[str, ...], int]] = []
    orphan_alerts: list[str] = []

    for comp in components:
        comp_node_ids = sorted(ordered_nodes[i] for i in comp)
        comp_node_set = set(comp_node_ids)
        comp_alerts = tuple(sorted(nid for nid in comp_node_ids if nid in alert_ids_all))
        if len(comp_alerts) < cfg.min_alerts:
            orphan_alerts.extend(comp_alerts)
            continue
        comp_edges = tuple(
            sorted(
                eid
                for eid in union_edges
                if eid in edge_lookup
                and edge_lookup[eid][0] in comp_node_set
                and edge_lookup[eid][1] in comp_node_set
            )
        )
        chain_score = sum(nid_to_score.get(nid, 0.0) for nid in comp_alerts)
        path_count = sum(
            1
            for p in conn.paths
            if p.src_alert_id in comp_node_set and p.dst_alert_id in comp_node_set
        )
        raw_chains.append((chain_score, comp_alerts, tuple(comp_node_ids), comp_edges, path_count))

    raw_chains.sort(key=lambda item: (-item[0], -len(item[1]), item[1]))
    total_before = len(raw_chains)
    truncated_by_topk = max(0, total_before - cfg.top_k)
    if truncated_by_topk > 0:
        logger.info(
            "Chain top-K cap applied on day=%s: kept=%d dropped=%d",
            day_graph.day,
            cfg.top_k,
            truncated_by_topk,
        )
        raw_chains = raw_chains[: cfg.top_k]

    chains = tuple(
        CausalChain(
            chain_id=_make_chain_id(day_graph.day, rank, alerts),
            day=day_graph.day,
            rank=rank,
            score=score,
            alert_node_ids=alerts,
            node_ids=nodes,
            edge_ids=edges,
            connecting_path_count=pcount,
        )
        for rank, (score, alerts, nodes, edges, pcount) in enumerate(raw_chains, start=1)
    )

    return ChainAssemblyResult(
        day=day_graph.day,
        chains=chains,
        orphan_alert_ids=tuple(sorted(set(orphan_alerts))),
        total_components_before_topk=total_before,
        chains_truncated_by_topk=truncated_by_topk,
        expansions_truncated=conn.expansions_truncated,
        total_states_expanded=conn.total_states_expanded,
    )
