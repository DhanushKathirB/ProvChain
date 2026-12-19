"""Reversible causal-chain graph summarisation (Section 8.9, Phase 3f).

Applies four lossless compression steps to a single :class:`CausalChain`:
  a. Edge merging: parallel ``(src, op, dst)`` events collapse into one edge with
     count, first/last timestamp, and all raw ``event_ids``.
  b. Sibling grouping: non-alert nodes sharing ``(label, in_neighbors, out_neighbors,
     incident_operations)`` collapse into one group node with cardinality and member
     list. Alert nodes always stay individual.
  c. Chain contraction: linear runs of non-alert, non-group nodes with exactly one
     incoming and one outgoing distinct neighbour contract into a single edge
     annotated with the hidden labels, node IDs, and raw event IDs.
  d. Context pruning: non-alert, non-bridging leaf nodes carrying hub labels are
     removed from the summary view while stored in the expansion map.

Every step records explicit expansion metadata so :func:`expand_summary` recovers
the exact induced raw node set, raw event set, and 100% of alert nodes individually.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

from provchain.chains.assemble import CausalChain
from provchain.chains.hubs import HubList
from provchain.data.windows import CleanedEvent, NodeCatalog
from provchain.scoring.novelty import DayScoringResult


@dataclass(frozen=True)
class SummaryNode:
    """One node in a summarised causal chain (individual or sibling group)."""

    node_id: str
    node_type: str
    label: str
    display_name: str
    score: float
    is_alert: bool
    is_hub: bool
    is_group: bool
    cardinality: int
    member_node_ids: tuple[str, ...]
    reason_code: str

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["member_node_ids"] = list(self.member_node_ids)
        return payload


@dataclass(frozen=True)
class SummaryEdge:
    """One directed edge in a summarised causal chain (merged or contracted)."""

    edge_id: str
    src: str
    dst: str
    operation: str
    count: int
    first_ts_ns: int
    last_ts_ns: int
    max_score: float
    is_contracted: bool
    hidden_labels: tuple[str, ...]
    hidden_node_ids: tuple[str, ...]
    event_ids: tuple[str, ...]
    reason_code: str

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["hidden_labels"] = list(self.hidden_labels)
        payload["hidden_node_ids"] = list(self.hidden_node_ids)
        payload["event_ids"] = list(self.event_ids)
        return payload


@dataclass(frozen=True)
class PrunedNodeRecord:
    """Expansion record preserving a pruned hub-label leaf node and its incident edges."""

    node: SummaryNode
    incident_edges: tuple[SummaryEdge, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "node": self.node.to_dict(),
            "incident_edges": [e.to_dict() for e in self.incident_edges],
        }


@dataclass(frozen=True)
class SummaryMetrics:
    """Compression ratios and alert retention for one summarised chain."""

    raw_node_count: int
    raw_edge_count: int
    raw_dup_expanded_event_count: int
    summary_node_count: int
    summary_edge_count: int
    edge_compression_ratio: float
    node_compression_ratio: float
    alert_count: int
    retained_alert_count: int
    alert_retention: float
    edges_merged_delta: int
    nodes_grouped_delta: int
    nodes_contracted_delta: int
    nodes_pruned_delta: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ChainSummary:
    """Reversible summary subgraph plus expansion maps and metrics."""

    chain_id: str
    day: str
    rank: int
    chain_score: float
    summarisation_enabled: bool
    nodes: tuple[SummaryNode, ...]
    edges: tuple[SummaryEdge, ...]
    alert_node_ids: tuple[str, ...]
    raw_node_ids: tuple[str, ...]
    raw_event_ids: tuple[str, ...]
    group_map: dict[str, tuple[str, ...]]
    contraction_map: dict[str, tuple[str, ...]]
    edge_event_map: dict[str, tuple[str, ...]]
    pruned_records: tuple[PrunedNodeRecord, ...]
    metrics: SummaryMetrics

    def to_dict(self) -> dict[str, Any]:
        return {
            "chain_id": self.chain_id,
            "day": self.day,
            "rank": self.rank,
            "chain_score": self.chain_score,
            "summarisation_enabled": self.summarisation_enabled,
            "nodes": [n.to_dict() for n in self.nodes],
            "edges": [e.to_dict() for e in self.edges],
            "alert_node_ids": list(self.alert_node_ids),
            "raw_node_ids": list(self.raw_node_ids),
            "raw_event_ids": list(self.raw_event_ids),
            "group_map": {k: list(v) for k, v in sorted(self.group_map.items())},
            "contraction_map": {k: list(v) for k, v in sorted(self.contraction_map.items())},
            "edge_event_map": {k: list(v) for k, v in sorted(self.edge_event_map.items())},
            "pruned_records": [r.to_dict() for r in self.pruned_records],
            "metrics": self.metrics.to_dict(),
        }


@dataclass(frozen=True)
class ExpandedSummary:
    """Raw node, alert, and event sets recovered purely from a :class:`ChainSummary`."""

    raw_node_ids: frozenset[str]
    raw_event_ids: frozenset[str]
    individual_alert_ids: frozenset[str]


def _make_merged_edge_id(src: str, op: str, dst: str, first_eid: str) -> str:
    digest = hashlib.sha256(f"M|{src}|{op}|{dst}|{first_eid}".encode()).hexdigest()[:10]
    return f"edge:{digest}"


def _make_group_node_id(label: str, members: Sequence[str]) -> str:
    payload = f"G|{label}|" + "|".join(sorted(members))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:10]
    return f"group:{digest}"


def _make_contracted_edge_id(src: str, dst: str, hidden_nodes: Sequence[str]) -> str:
    payload = f"C|{src}|{dst}|" + "|".join(hidden_nodes)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:10]
    return f"contracted:{digest}"


def _best_edge_reason(event_ids: Sequence[str], scoring: DayScoringResult) -> str:
    best_score = -1.0
    best_eid = ""
    best_reason = "unknown"
    for eid in event_ids:
        rec = scoring.event_scores.get(eid)
        if rec is None:
            continue
        if rec.score > best_score or (rec.score == best_score and eid < best_eid):
            best_score = rec.score
            best_eid = eid
            best_reason = rec.reason_code
    return best_reason


def _step_merge_edges(
    events: Sequence[CleanedEvent],
    scoring: DayScoringResult,
) -> list[SummaryEdge]:
    """Step (a): collapse parallel ``(src, op, dst)`` events into one summary edge."""
    buckets: dict[tuple[str, str, str], list[CleanedEvent]] = defaultdict(list)
    for ev in events:
        buckets[(ev.src_node, ev.operation, ev.dst_node)].append(ev)

    merged: list[SummaryEdge] = []
    for (src, op, dst), grp in sorted(buckets.items()):
        ordered = sorted(grp, key=lambda e: (e.timestamp_rec, e.event_id))
        eids = tuple(e.event_id for e in ordered)
        max_sc = max((scoring.edge_scores.get(eid, 0.0) for eid in eids), default=0.0)
        merged.append(
            SummaryEdge(
                edge_id=_make_merged_edge_id(src, op, dst, eids[0]),
                src=src,
                dst=dst,
                operation=op,
                count=len(ordered),
                first_ts_ns=ordered[0].timestamp_rec,
                last_ts_ns=ordered[-1].timestamp_rec,
                max_score=max_sc,
                is_contracted=False,
                hidden_labels=(),
                hidden_node_ids=(),
                event_ids=eids,
                reason_code=_best_edge_reason(eids, scoring),
            )
        )
    return merged


def _merge_duplicate_summary_edges(
    edges: Sequence[SummaryEdge],
    scoring: DayScoringResult,
) -> list[SummaryEdge]:
    """Re-merge parallel edges created after redirecting sibling group endpoints."""
    buckets: dict[tuple[str, str, str], list[SummaryEdge]] = defaultdict(list)
    for edge in edges:
        buckets[(edge.src, edge.operation, edge.dst)].append(edge)

    out: list[SummaryEdge] = []
    for (src, op, dst), grp in sorted(buckets.items()):
        if len(grp) == 1:
            out.append(grp[0])
            continue
        all_eids = tuple(sorted({eid for e in grp for eid in e.event_ids}))
        first_ts = min(e.first_ts_ns for e in grp)
        last_ts = max(e.last_ts_ns for e in grp)
        total_cnt = sum(e.count for e in grp)
        max_sc = max(e.max_score for e in grp)
        hidden_lbls = tuple(lbl for e in grp for lbl in e.hidden_labels)
        hidden_nids = tuple(sorted({nid for e in grp for nid in e.hidden_node_ids}))
        out.append(
            SummaryEdge(
                edge_id=_make_merged_edge_id(src, op, dst, all_eids[0]),
                src=src,
                dst=dst,
                operation=op,
                count=total_cnt,
                first_ts_ns=first_ts,
                last_ts_ns=last_ts,
                max_score=max_sc,
                is_contracted=any(e.is_contracted for e in grp),
                hidden_labels=hidden_lbls,
                hidden_node_ids=hidden_nids,
                event_ids=all_eids,
                reason_code=_best_edge_reason(all_eids, scoring),
            )
        )
    return out


def _step_group_siblings(
    nodes: dict[str, SummaryNode],
    edges: list[SummaryEdge],
    scoring: DayScoringResult,
) -> tuple[dict[str, SummaryNode], list[SummaryEdge], dict[str, tuple[str, ...]], int]:
    """Step (b): group non-alert nodes sharing label, neighbour sets, and operations."""
    in_sig: dict[str, set[tuple[str, str]]] = defaultdict(set)
    out_sig: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for edge in edges:
        out_sig[edge.src].add((edge.operation, edge.dst))
        in_sig[edge.dst].add((edge.operation, edge.src))

    by_sig: dict[
        tuple[str, str, tuple[tuple[str, str], ...], tuple[tuple[str, str], ...]],
        list[str],
    ] = defaultdict(list)

    for nid, node in sorted(nodes.items()):
        if node.is_alert or node.is_group:
            continue
        # Only group nodes that have at least one incident edge so isolates stay intact.
        if not in_sig[nid] and not out_sig[nid]:
            continue
        sig = (
            node.label,
            node.node_type,
            tuple(sorted(in_sig[nid])),
            tuple(sorted(out_sig[nid])),
        )
        by_sig[sig].append(nid)

    remap: dict[str, str] = {}
    new_nodes = dict(nodes)
    group_map: dict[str, tuple[str, ...]] = {}
    grouped_delta = 0

    for (_, _, _, _), members in sorted(by_sig.items(), key=lambda kv: kv[1][0]):
        if len(members) < 2:
            continue
        ordered_members = tuple(sorted(members))
        rep = nodes[ordered_members[0]]
        gid = _make_group_node_id(rep.label, ordered_members)
        member_nodes = [nodes[m] for m in ordered_members]
        max_sc = max(n.score for n in member_nodes)
        best_reason = max(member_nodes, key=lambda n: (n.score, n.node_id)).reason_code
        new_nodes[gid] = SummaryNode(
            node_id=gid,
            node_type=rep.node_type,
            label=rep.label,
            display_name=f"{rep.label} ({len(ordered_members)} siblings)",
            score=max_sc,
            is_alert=False,
            is_hub=all(n.is_hub for n in member_nodes),
            is_group=True,
            cardinality=len(ordered_members),
            member_node_ids=ordered_members,
            reason_code=best_reason,
        )
        group_map[gid] = ordered_members
        for m in ordered_members:
            remap[m] = gid
            del new_nodes[m]
        grouped_delta += len(ordered_members) - 1

    if not remap:
        return new_nodes, edges, group_map, 0

    redirected = [
        SummaryEdge(
            edge_id=e.edge_id,
            src=remap.get(e.src, e.src),
            dst=remap.get(e.dst, e.dst),
            operation=e.operation,
            count=e.count,
            first_ts_ns=e.first_ts_ns,
            last_ts_ns=e.last_ts_ns,
            max_score=e.max_score,
            is_contracted=e.is_contracted,
            hidden_labels=e.hidden_labels,
            hidden_node_ids=e.hidden_node_ids,
            event_ids=e.event_ids,
            reason_code=e.reason_code,
        )
        for e in edges
    ]
    merged_edges = _merge_duplicate_summary_edges(redirected, scoring)
    return new_nodes, merged_edges, group_map, grouped_delta


def _step_contract_chains(
    nodes: dict[str, SummaryNode],
    edges: list[SummaryEdge],
    scoring: DayScoringResult,
) -> tuple[dict[str, SummaryNode], list[SummaryEdge], dict[str, tuple[str, ...]], int]:
    """Step (c): contract linear runs of non-alert, non-group degree-2 relay nodes."""
    cur_nodes = dict(nodes)
    cur_edges = list(edges)
    contraction_map: dict[str, tuple[str, ...]] = {}
    contracted_delta = 0

    while True:
        in_edges: dict[str, list[int]] = defaultdict(list)
        out_edges: dict[str, list[int]] = defaultdict(list)
        self_loop_nodes: set[str] = set()
        for idx, e in enumerate(cur_edges):
            if e.src == e.dst:
                self_loop_nodes.add(e.src)
                continue
            out_edges[e.src].append(idx)
            in_edges[e.dst].append(idx)

        candidate: str | None = None
        for nid in sorted(cur_nodes):
            node = cur_nodes[nid]
            if node.is_alert or node.is_group or nid in self_loop_nodes:
                continue
            if len(in_edges[nid]) == 1 and len(out_edges[nid]) == 1:
                e_in = cur_edges[in_edges[nid][0]]
                e_out = cur_edges[out_edges[nid][0]]
                # Avoid collapsing a 2-cycle (u -> v -> u) into a self-loop.
                if e_in.src != e_out.dst and e_in.src != nid and e_out.dst != nid:
                    candidate = nid
                    break

        if candidate is None:
            break

        in_idx = in_edges[candidate][0]
        out_idx = out_edges[candidate][0]
        e_in = cur_edges[in_idx]
        e_out = cur_edges[out_idx]
        v_node = cur_nodes[candidate]

        hidden_nodes = (*e_in.hidden_node_ids, candidate, *e_out.hidden_node_ids)
        hidden_labels = (*e_in.hidden_labels, v_node.label, *e_out.hidden_labels)
        all_eids = tuple(sorted(set(e_in.event_ids) | set(e_out.event_ids)))
        op_desc = f"CONTRACTED({e_in.operation}->{e_out.operation})"
        new_edge_id = _make_contracted_edge_id(e_in.src, e_out.dst, hidden_nodes)
        new_edge = SummaryEdge(
            edge_id=new_edge_id,
            src=e_in.src,
            dst=e_out.dst,
            operation=op_desc,
            count=e_in.count + e_out.count,
            first_ts_ns=min(e_in.first_ts_ns, e_out.first_ts_ns),
            last_ts_ns=max(e_in.last_ts_ns, e_out.last_ts_ns),
            max_score=max(e_in.max_score, e_out.max_score),
            is_contracted=True,
            hidden_labels=hidden_labels,
            hidden_node_ids=hidden_nodes,
            event_ids=all_eids,
            reason_code=_best_edge_reason(all_eids, scoring),
        )

        # Clean up superseded intermediate contraction map entries.
        contraction_map.pop(e_in.edge_id, None)
        contraction_map.pop(e_out.edge_id, None)
        contraction_map[new_edge_id] = hidden_nodes

        cur_edges = [e for i, e in enumerate(cur_edges) if i not in (in_idx, out_idx)]
        cur_edges.append(new_edge)
        cur_edges.sort(key=lambda e: (e.first_ts_ns, e.edge_id))
        del cur_nodes[candidate]
        contracted_delta += 1

    return cur_nodes, cur_edges, contraction_map, contracted_delta


def _step_prune_hub_leaves(
    nodes: dict[str, SummaryNode],
    edges: list[SummaryEdge],
) -> tuple[dict[str, SummaryNode], list[SummaryEdge], tuple[PrunedNodeRecord, ...], int]:
    """Step (d): drop non-alert, non-bridging leaf nodes carrying hub labels."""
    cur_nodes = dict(nodes)
    cur_edges = list(edges)
    pruned: list[PrunedNodeRecord] = []

    while True:
        neighbors: dict[str, set[str]] = defaultdict(set)
        inc_edges: dict[str, list[int]] = defaultdict(list)
        for idx, e in enumerate(cur_edges):
            inc_edges[e.src].append(idx)
            if e.dst != e.src:
                inc_edges[e.dst].append(idx)
                neighbors[e.src].add(e.dst)
                neighbors[e.dst].add(e.src)

        victim: str | None = None
        for nid in sorted(cur_nodes):
            node = cur_nodes[nid]
            if node.is_alert or not node.is_hub:
                continue
            # A node with <= 1 distinct neighbour cannot bridge any two other nodes.
            if len(neighbors[nid]) <= 1:
                victim = nid
                break

        if victim is None:
            break

        drop_idxs = set(inc_edges[victim])
        victim_edges = tuple(sorted((cur_edges[i] for i in drop_idxs), key=lambda e: e.edge_id))
        pruned.append(PrunedNodeRecord(node=cur_nodes[victim], incident_edges=victim_edges))
        cur_edges = [e for i, e in enumerate(cur_edges) if i not in drop_idxs]
        del cur_nodes[victim]

    return cur_nodes, cur_edges, tuple(pruned), len(pruned)


def _induced_chain_events(
    chain: CausalChain,
    day_events: Sequence[CleanedEvent],
) -> list[CleanedEvent]:
    node_set = set(chain.node_ids)
    return [ev for ev in day_events if ev.src_node in node_set and ev.dst_node in node_set]


def summarise_chain(
    chain: CausalChain,
    day_events: Sequence[CleanedEvent],
    scoring: DayScoringResult,
    catalog: NodeCatalog,
    hubs: HubList | None,
    *,
    enabled: bool = True,
) -> ChainSummary:
    """Compress one causal chain reversibly and compute compression/retention metrics.

    Args:
        chain: Ranked causal chain for a single day.
        day_events: Cleaned unique events of that day (used to extract the induced subgraph).
        scoring: Deviation scores and reason records for that day.
        catalog: Node abstraction catalog.
        hubs: Optional benign hub list (used for step d context pruning).
        enabled: If ``False``, skips steps (a)-(d) for the "no summarisation" ablation.

    Returns:
        :class:`ChainSummary` carrying summary nodes/edges, expansion maps, and metrics.

    Complexity:
        O(V_c^2 + E_c log E_c) in chain vertices V_c and induced events E_c (small per chain).
    """
    induced = _induced_chain_events(chain, day_events)
    induced.sort(key=lambda e: (e.timestamp_rec, e.event_id))
    alert_set = set(chain.alert_node_ids)

    raw_nodes_map: dict[str, SummaryNode] = {}
    for nid in sorted(chain.node_ids):
        info = catalog.get(nid)
        is_hub = hubs.is_hub(nid, info.label) if hubs is not None else False
        raw_nodes_map[nid] = SummaryNode(
            node_id=nid,
            node_type=info.node_type,
            label=info.label,
            display_name=info.display_name,
            score=scoring.node_scores.get(nid, 0.0),
            is_alert=nid in alert_set,
            is_hub=is_hub,
            is_group=False,
            cardinality=1,
            member_node_ids=(nid,),
            reason_code=scoring.node_primary_reason.get(nid, "unknown"),
        )

    raw_node_ids = tuple(sorted(raw_nodes_map.keys()))
    raw_event_ids = tuple(ev.event_id for ev in induced)
    raw_dup_expanded = sum(ev.dup_count for ev in induced)

    if not enabled:
        raw_edges = [
            SummaryEdge(
                edge_id=ev.event_id,
                src=ev.src_node,
                dst=ev.dst_node,
                operation=ev.operation,
                count=1,
                first_ts_ns=ev.timestamp_rec,
                last_ts_ns=ev.timestamp_rec,
                max_score=scoring.edge_scores.get(ev.event_id, 0.0),
                is_contracted=False,
                hidden_labels=(),
                hidden_node_ids=(),
                event_ids=(ev.event_id,),
                reason_code=_best_edge_reason((ev.event_id,), scoring),
            )
            for ev in induced
        ]
        summary_nodes = tuple(raw_nodes_map[nid] for nid in raw_node_ids)
        edge_event_map = {e.edge_id: e.event_ids for e in raw_edges}
        metrics = SummaryMetrics(
            raw_node_count=len(raw_node_ids),
            raw_edge_count=len(induced),
            raw_dup_expanded_event_count=raw_dup_expanded,
            summary_node_count=len(summary_nodes),
            summary_edge_count=len(raw_edges),
            edge_compression_ratio=1.0,
            node_compression_ratio=1.0,
            alert_count=len(alert_set),
            retained_alert_count=len(alert_set),
            alert_retention=1.0,
            edges_merged_delta=0,
            nodes_grouped_delta=0,
            nodes_contracted_delta=0,
            nodes_pruned_delta=0,
        )
        return ChainSummary(
            chain_id=chain.chain_id,
            day=chain.day,
            rank=chain.rank,
            chain_score=chain.score,
            summarisation_enabled=False,
            nodes=summary_nodes,
            edges=tuple(raw_edges),
            alert_node_ids=tuple(sorted(alert_set)),
            raw_node_ids=raw_node_ids,
            raw_event_ids=raw_event_ids,
            group_map={},
            contraction_map={},
            edge_event_map=edge_event_map,
            pruned_records=(),
            metrics=metrics,
        )

    # Step (a): parallel edge merging.
    merged_edges = _step_merge_edges(induced, scoring)
    edges_merged_delta = len(induced) - len(merged_edges)

    # Step (b): sibling grouping (non-alerts only).
    g_nodes, g_edges, group_map, grouped_delta = _step_group_siblings(
        raw_nodes_map, merged_edges, scoring
    )

    # Step (c): linear chain contraction (non-alert, non-group degree-2 relays).
    c_nodes, c_edges, contraction_map, contracted_delta = _step_contract_chains(
        g_nodes, g_edges, scoring
    )

    # Step (d): context pruning of non-alert hub-label leaf nodes.
    p_nodes, p_edges, pruned_records, pruned_delta = _step_prune_hub_leaves(c_nodes, c_edges)

    summary_nodes = tuple(p_nodes[nid] for nid in sorted(p_nodes))
    summary_edges = tuple(sorted(p_edges, key=lambda e: (e.first_ts_ns, e.edge_id)))
    edge_event_map = {e.edge_id: e.event_ids for e in summary_edges}

    indiv_alerts = {n.node_id for n in summary_nodes if n.is_alert and not n.is_group}
    retained_count = len(indiv_alerts & alert_set)
    retention = (retained_count / len(alert_set)) if alert_set else 1.0

    edge_ratio = (len(induced) / len(summary_edges)) if (induced and summary_edges) else 1.0
    node_ratio = (
        (len(raw_node_ids) / len(summary_nodes)) if (raw_node_ids and summary_nodes) else 1.0
    )

    metrics = SummaryMetrics(
        raw_node_count=len(raw_node_ids),
        raw_edge_count=len(induced),
        raw_dup_expanded_event_count=raw_dup_expanded,
        summary_node_count=len(summary_nodes),
        summary_edge_count=len(summary_edges),
        edge_compression_ratio=edge_ratio,
        node_compression_ratio=node_ratio,
        alert_count=len(alert_set),
        retained_alert_count=retained_count,
        alert_retention=retention,
        edges_merged_delta=edges_merged_delta,
        nodes_grouped_delta=grouped_delta,
        nodes_contracted_delta=contracted_delta,
        nodes_pruned_delta=pruned_delta,
    )

    return ChainSummary(
        chain_id=chain.chain_id,
        day=chain.day,
        rank=chain.rank,
        chain_score=chain.score,
        summarisation_enabled=True,
        nodes=summary_nodes,
        edges=summary_edges,
        alert_node_ids=tuple(sorted(alert_set)),
        raw_node_ids=raw_node_ids,
        raw_event_ids=raw_event_ids,
        group_map=group_map,
        contraction_map=contraction_map,
        edge_event_map=edge_event_map,
        pruned_records=pruned_records,
        metrics=metrics,
    )


def expand_summary(summary: ChainSummary) -> ExpandedSummary:
    """Losslessly recover raw node IDs, raw event IDs, and individual alert IDs.

    Does not consult external data: relies solely on the expansion maps stored in
    :class:`ChainSummary` to prove reversibility by construction.
    """
    recovered_nodes: set[str] = set()
    recovered_events: set[str] = set()
    indiv_alerts: set[str] = set()

    for node in summary.nodes:
        if node.is_group:
            members = summary.group_map.get(node.node_id, node.member_node_ids)
            recovered_nodes.update(members)
        else:
            recovered_nodes.add(node.node_id)
            if node.is_alert:
                indiv_alerts.add(node.node_id)

    for edge in summary.edges:
        recovered_events.update(summary.edge_event_map.get(edge.edge_id, edge.event_ids))
        hidden = summary.contraction_map.get(edge.edge_id, edge.hidden_node_ids)
        recovered_nodes.update(hidden)

    for prec in summary.pruned_records:
        if prec.node.is_group:
            recovered_nodes.update(prec.node.member_node_ids)
        else:
            recovered_nodes.add(prec.node.node_id)
        for edge in prec.incident_edges:
            recovered_events.update(edge.event_ids)
            recovered_nodes.update(edge.hidden_node_ids)

    return ExpandedSummary(
        raw_node_ids=frozenset(recovered_nodes),
        raw_event_ids=frozenset(recovered_events),
        individual_alert_ids=frozenset(indiv_alerts),
    )
