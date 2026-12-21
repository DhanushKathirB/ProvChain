"""Canonical temporal subgraph motif miner for Tier B motifs (Section 8.4).

A pattern is a variable-numbered ordered edge list
``[(u1, lbl_u1, op1, v1, lbl_v1), ..., (uk, lbl_uk, opk, vk, lbl_vk)]`` with:
  - ``1 <= k <= max_edges_graph`` (default 4)
  - at most ``max_nodes_graph`` (default 4) distinct node variables
  - weakly connected by construction (each edge attaches to an existing variable)
  - at least one process variable (root process of the first edge)
  - edge keys strictly ordered by ``(timestamp_rec, event_uuid)``
  - total span ``ts_k - ts_1 <= span_s * 1e9`` (default 60 s)

Because variables are numbered strictly by first appearance, the tuple is its own
canonical form (no graph isomorphism test is required). Per-type mining runs across
a process pool with deterministic ordered merge so outputs are identical for any
worker count.
"""

from __future__ import annotations

import bisect
import hashlib
import itertools
import logging
import math
from collections import defaultdict
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from typing import Any

from provchain.config import MotifsConfig
from provchain.data.windows import NS_PER_SECOND, BehaviourUnit, CleanedEvent, NodeCatalog

logger = logging.getLogger(__name__)

# (u_var, u_label, operation, v_var, v_label)
EdgePattern = tuple[int, str, str, int, str]
TemporalPattern = tuple[EdgePattern, ...]

# Compact integer-encoded edge pattern: (u_var, u_lbl_id, op_id, v_var, v_lbl_id)
_IntEdgePat = tuple[int, int, int, int, int]
_IntPattern = tuple[_IntEdgePat, ...]


@dataclass(frozen=True)
class TemporalMotif:
    """One retained Tier B temporal subgraph motif."""

    motif_id: str
    process_type: str
    tier: str
    edges: TemporalPattern
    support_abs: int
    support_frac: float
    n_days: int
    day_counts: dict[str, int]
    example_unit_ids: tuple[str, ...]
    example_event_ids: tuple[str, ...]
    stability_rule: str

    def render(self) -> str:
        """Render the ordered temporal edge pattern cleanly for humans."""
        parts = [f"(v{u}:{ul})-[{op}]->(v{v}:{vl})" for u, ul, op, v, vl in self.edges]
        return f"{self.process_type}: " + " ; ".join(parts)


@dataclass(frozen=True)
class TierBMiningResult:
    """Output and approximation diagnostics from Tier B temporal motif mining."""

    motifs_by_type: dict[str, list[TemporalMotif]]
    stability_rule_used: str
    fanout_truncations: int
    fanout_truncations_by_type: dict[str, int]
    patterns_truncated_by_type: dict[str, int]
    total_patterns_truncated: int
    total_motifs: int


@dataclass(frozen=True)
class _TypeTask:
    """Self-contained picklable payload for mining one process type in a worker pool."""

    process_type: str
    # (day, unit_id, root_ts_ns, event_indices_in_day) for units belonging to this type
    unit_meta: list[tuple[str, str, int]]
    # Integer-encoded events referenced within span_ns of any unit's first edge, per day:
    # day -> list of (ts_ns, event_id, src_id, dst_id, op_id, src_lbl_id, dst_lbl_id,
    #                  src_is_subject, dst_is_subject)
    day_events: dict[
        str,
        list[tuple[int, str, int, int, int, int, int, bool, bool]],
    ]
    # Root edge references for this type: (unit_idx, day, event_pos_in_day_events)
    root_edges: list[tuple[int, str, int]]
    id_to_label: tuple[str, ...]
    id_to_op: tuple[str, ...]
    min_support_frac: float
    min_support_abs: int
    max_edges: int
    max_nodes: int
    span_ns: int
    fanout_cap: int
    min_days: int
    closed_only: bool
    max_patterns: int
    single_day_mode: bool
    global_fold_bounds: tuple[int, int] | None


def make_tier_b_motif_id(process_type: str, edges: TemporalPattern) -> str:
    """Generate a deterministic motif identifier for a Tier B temporal pattern."""
    payload = f"B|{process_type}|" + "|".join(
        f"{u}:{ul}:{op}:{v}:{vl}" for u, ul, op, v, vl in edges
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    safe_type = process_type.replace(":", "_")
    return f"B:{safe_type}:{digest}"


def canonicalize_edge_list(
    raw_edges: Sequence[tuple[Any, str, str, Any, str]],
) -> TemporalPattern:
    """Assign node variable IDs strictly by first appearance in edge list order."""
    var_map: dict[Any, int] = {}
    out: list[EdgePattern] = []
    for src, src_lbl, op, dst, dst_lbl in raw_edges:
        if src not in var_map:
            var_map[src] = len(var_map)
        u = var_map[src]
        if dst not in var_map:
            var_map[dst] = len(var_map)
        v = var_map[dst]
        out.append((u, src_lbl, op, v, dst_lbl))
    return tuple(out)


def _canonicalize_int_edges(raw_edges: Sequence[_IntEdgePat]) -> _IntPattern:
    """Canonicalize an edge subsequence of integer variable IDs by first appearance."""
    var_map: dict[int, int] = {}
    out: list[_IntEdgePat] = []
    for u, ul, op, v, vl in raw_edges:
        cu = var_map.get(u)
        if cu is None:
            cu = len(var_map)
            var_map[u] = cu
        cv = var_map.get(v)
        if cv is None:
            cv = len(var_map)
            var_map[v] = cv
        out.append((cu, ul, op, cv, vl))
    return tuple(out)


def is_canonical_subpattern(small: _IntPattern, large: _IntPattern) -> bool:
    """Return True if ``small`` equals some canonicalized edge subsequence of ``large``."""
    m = len(small)
    if m >= len(large):
        return False
    for chosen in itertools.combinations(large, m):
        if _canonicalize_int_edges(chosen) == small:
            return True
    return False


def _filter_closed_temporal(
    patterns: dict[_IntPattern, tuple[int, int, dict[str, int], tuple[str, ...], tuple[str, ...]]],
) -> dict[_IntPattern, tuple[int, int, dict[str, int], tuple[str, ...], tuple[str, ...]]]:
    """Drop pattern ``P`` if any retained proper super-pattern ``Q`` has equal support.

    Exact optimization: instead of comparing every pair of patterns in the same
    support group, enumerate the (at most ``2^4 - 2 = 14``) proper edge subsequences
    of each pattern ``Q``, canonicalize them, and mark any pattern present in
    ``Q``'s support group as dominated. This reproduces the pairwise definition
    ``exists Q: support(Q) == support(P) and P == canonical_subsequence(Q)``.
    """
    by_support: dict[int, set[_IntPattern]] = defaultdict(set)
    for pat, meta in patterns.items():
        by_support[meta[0]].add(pat)

    dominated: set[_IntPattern] = set()
    for pat, meta in patterns.items():
        m = len(pat)
        if m <= 1:
            continue
        group = by_support[meta[0]]
        if len(group) <= 1:
            continue
        for k in range(1, m):
            for chosen in itertools.combinations(pat, k):
                sub = _canonicalize_int_edges(chosen)
                if sub in group:
                    dominated.add(sub)

    return {pat: meta for pat, meta in patterns.items() if pat not in dominated}


def _compute_stability(
    unit_indices: set[int],
    unit_meta: list[tuple[str, str, int]],
    *,
    single_day_mode: bool,
    fold_bounds: tuple[int, int] | None,
    num_folds: int,
) -> tuple[int, dict[str, int]]:
    day_counts: dict[str, int] = {}
    for uidx in unit_indices:
        day = unit_meta[uidx][0]
        day_counts[day] = day_counts.get(day, 0) + 1

    if not single_day_mode:
        return len(day_counts), dict(sorted(day_counts.items()))

    if fold_bounds is None:
        return 0, dict(sorted(day_counts.items()))
    min_ts, max_ts = fold_bounds
    span = max_ts - min_ts
    if span <= 0:
        return 1, dict(sorted(day_counts.items()))

    folds: set[int] = set()
    for uidx in unit_indices:
        ts = unit_meta[uidx][2]
        folds.add(min(((ts - min_ts) * num_folds) // span, num_folds - 1))
    return len(folds), dict(sorted(day_counts.items()))


# Embedding tuple used by Tier B growth:
# (unit_idx, day, first_ts, last_ts, last_eid, vmap, edge_positions)
_Embedding = tuple[int, str, int, int, str, tuple[int, ...], tuple[int, ...]]


def _prune_dominated_embeddings(embeddings: Sequence[_Embedding]) -> list[_Embedding]:
    """Drop embeddings that can never enable an extension another embedding cannot.

    For a fixed ``(unit_idx, day, vmap)`` an embedding ``A`` dominates ``B`` when
    ``A.first_ts >= B.first_ts`` (its ``first_ts + span`` window reaches at least as
    far) and ``(A.last_ts, A.last_eid) <= (B.last_ts, B.last_eid)`` (it may append
    every candidate edge ``B`` can append, in the same order). Extension candidates
    depend only on these state fields and the node-variable map, so removing
    dominated embeddings preserves the exact pattern set, support counts, and
    stability counts while bounding the frontier per unit and vmap.
    """
    groups: dict[tuple[int, str, tuple[int, ...]], list[_Embedding]] = defaultdict(list)
    for emb in embeddings:
        groups[(emb[0], emb[1], emb[5])].append(emb)
    if len(groups) == len(embeddings):
        return list(embeddings)

    kept: list[_Embedding] = []
    for items in groups.values():
        items.sort(key=lambda e: (-e[2], e[3], e[4]))
        best_last: tuple[int, str] | None = None
        for emb in items:
            last_key = (emb[3], emb[4])
            if best_last is None or last_key < best_last:
                kept.append(emb)
                best_last = last_key
    return kept


def _mine_single_type(task: _TypeTask) -> tuple[str, list[TemporalMotif], int, int]:
    """Execute Tier B canonical pattern-growth mining for a single process type."""
    total_units = len(task.unit_meta)
    if total_units == 0 or not task.root_edges:
        return task.process_type, [], 0, 0

    min_sup = max(task.min_support_abs, math.ceil(task.min_support_frac * total_units))
    if total_units < min_sup:
        return task.process_type, [], 0, 0

    stability_rule = "single_day_time_folds" if task.single_day_mode else "distinct_days"
    num_folds = max(2, task.min_days)
    fanout_truncations = 0

    # Build per-day adjacency lists sorted by (ts_ns, event_id, pos) for bisect_right lookup.
    adj_keys: dict[str, dict[int, list[tuple[int, str, int]]]] = {}
    adj_pos: dict[str, dict[int, list[int]]] = {}
    for day, evs in task.day_events.items():
        node_lists: dict[int, list[tuple[int, str, int]]] = defaultdict(list)
        for pos, ev in enumerate(evs):
            ts_ns, eid, src_id, dst_id = ev[0], ev[1], ev[2], ev[3]
            node_lists[src_id].append((ts_ns, eid, pos))
            if dst_id != src_id:
                node_lists[dst_id].append((ts_ns, eid, pos))
        adj_keys[day] = {}
        adj_pos[day] = {}
        for nid, entries in node_lists.items():
            entries.sort()
            adj_keys[day][nid] = entries
            adj_pos[day][nid] = [entry[2] for entry in entries]

    # Seed 1-edge canonical patterns from root_edges.
    # Embedding tuple: (unit_idx, day, first_ts, last_ts, last_eid, var_to_node, edge_positions)
    init_groups: dict[
        _IntPattern,
        list[tuple[int, str, int, int, str, tuple[int, ...], tuple[int, ...]]],
    ] = defaultdict(list)
    init_units: dict[_IntPattern, set[int]] = defaultdict(set)

    for uidx, day, pos in task.root_edges:
        ev = task.day_events[day][pos]
        ts_ns, eid, src_id, dst_id, op_id, src_lbl, dst_lbl = (
            ev[0],
            ev[1],
            ev[2],
            ev[3],
            ev[4],
            ev[5],
            ev[6],
        )
        if src_id == dst_id:
            pat: _IntPattern = ((0, src_lbl, op_id, 0, dst_lbl),)
            vmap: tuple[int, ...] = (src_id,)
        else:
            pat = ((0, src_lbl, op_id, 1, dst_lbl),)
            vmap = (src_id, dst_id)
        init_groups[pat].append((uidx, day, ts_ns, ts_ns, eid, vmap, (pos,)))
        init_units[pat].add(uidx)

    collected: dict[
        _IntPattern, tuple[int, int, dict[str, int], tuple[str, ...], tuple[str, ...]]
    ] = {}

    def _recurse(
        pat: _IntPattern,
        embeddings: list[tuple[int, str, int, int, str, tuple[int, ...], tuple[int, ...]]],
        unit_ids_set: set[int],
    ) -> None:
        nonlocal fanout_truncations
        sup = len(unit_ids_set)
        if sup < min_sup:
            return

        n_days, day_counts = _compute_stability(
            unit_ids_set,
            task.unit_meta,
            single_day_mode=task.single_day_mode,
            fold_bounds=task.global_fold_bounds,
            num_folds=num_folds,
        )
        # Stability is anti-monotone under extension (child units are a subset
        # of parent units), so an unstable pattern can never yield stable children.
        if n_days < task.min_days:
            return
        ex_units = tuple(sorted(task.unit_meta[i][1] for i in unit_ids_set)[:5])
        first_emb = min(
            embeddings,
            key=lambda e: (e[1], e[2], e[4]),
        )
        ex_day = first_emb[1]
        ex_eids = tuple(task.day_events[ex_day][p][1] for p in first_emb[6])
        collected[pat] = (sup, n_days, day_counts, ex_units, ex_eids)

        if len(pat) >= task.max_edges:
            return

        ext_groups: dict[
            _IntPattern,
            list[tuple[int, str, int, int, str, tuple[int, ...], tuple[int, ...]]],
        ] = defaultdict(list)
        ext_units: dict[_IntPattern, set[int]] = defaultdict(set)

        for uidx, day, first_ts, last_ts, last_eid, vmap, e_positions in embeddings:
            evs = task.day_events[day]
            day_adj = adj_keys[day]
            upper_ts = first_ts + task.span_ns
            lower_key = (last_ts, last_eid, 10**18)
            upper_key = (upper_ts, "\uffff", 10**18)
            node_to_var = {nid: vi for vi, nid in enumerate(vmap)}
            seen_candidates: set[int] = set()

            for nid in vmap:
                entries = day_adj.get(nid)
                if not entries:
                    continue
                start_idx = bisect.bisect_right(entries, lower_key)
                end_idx = bisect.bisect_right(entries, upper_key)
                avail = end_idx - start_idx
                if avail <= 0:
                    continue
                if avail > task.fanout_cap:
                    fanout_truncations += 1
                    end_idx = start_idx + task.fanout_cap
                for idx in range(start_idx, end_idx):
                    seen_candidates.add(entries[idx][2])

            for cpos in sorted(seen_candidates):
                cev = evs[cpos]
                cts, ceid, csrc, cdst, cop, cs_lbl, cd_lbl = (
                    cev[0],
                    cev[1],
                    cev[2],
                    cev[3],
                    cev[4],
                    cev[5],
                    cev[6],
                )
                u_var = node_to_var.get(csrc)
                v_var = node_to_var.get(cdst)
                new_vmap_list = list(vmap)
                if u_var is None:
                    u_var = len(new_vmap_list)
                    new_vmap_list.append(csrc)
                if v_var is None:
                    if cdst == csrc:
                        v_var = u_var
                    else:
                        v_var = len(new_vmap_list)
                        new_vmap_list.append(cdst)
                if len(new_vmap_list) > task.max_nodes:
                    continue
                new_pat = (*pat, (u_var, cs_lbl, cop, v_var, cd_lbl))
                ext_groups[new_pat].append(
                    (uidx, day, first_ts, cts, ceid, tuple(new_vmap_list), (*e_positions, cpos))
                )
                ext_units[new_pat].add(uidx)

        for child_pat in sorted(ext_groups):
            if len(ext_units[child_pat]) >= min_sup:
                _recurse(
                    child_pat,
                    _prune_dominated_embeddings(ext_groups[child_pat]),
                    ext_units[child_pat],
                )

    for pat in sorted(init_groups):
        if len(init_units[pat]) >= min_sup:
            _recurse(pat, _prune_dominated_embeddings(init_groups[pat]), init_units[pat])

    if task.closed_only:
        collected = _filter_closed_temporal(collected)

    def _decode(int_pat: _IntPattern) -> TemporalPattern:
        return tuple(
            (u, task.id_to_label[ul], task.id_to_op[op], v, task.id_to_label[vl])
            for u, ul, op, v, vl in int_pat
        )

    ranked = sorted(
        ((_decode(p), meta) for p, meta in collected.items()),
        key=lambda item: (-item[1][0], -len(item[0]), item[0]),
    )
    truncated = max(0, len(ranked) - task.max_patterns)
    if truncated > 0:
        logger.warning(
            "Tier B pattern cap reached for type=%s: kept=%d truncated=%d",
            task.process_type,
            task.max_patterns,
            truncated,
        )
        ranked = ranked[: task.max_patterns]

    motifs: list[TemporalMotif] = []
    for dec_pat, (sup, n_days, day_counts, ex_units, ex_eids) in ranked:
        motifs.append(
            TemporalMotif(
                motif_id=make_tier_b_motif_id(task.process_type, dec_pat),
                process_type=task.process_type,
                tier="B",
                edges=dec_pat,
                support_abs=sup,
                support_frac=sup / total_units,
                n_days=n_days,
                day_counts=day_counts,
                example_unit_ids=ex_units,
                example_event_ids=ex_eids,
                stability_rule=stability_rule,
            )
        )
    return task.process_type, motifs, truncated, fanout_truncations


def _build_tasks(
    events_by_day: dict[str, Sequence[CleanedEvent]],
    units: Sequence[BehaviourUnit],
    catalog: NodeCatalog,
    cfg: MotifsConfig,
) -> tuple[list[_TypeTask], str]:
    """Encode day events and group support units by root process type."""
    distinct_days = sorted(events_by_day.keys())
    single_day_mode = len(distinct_days) == 1
    stability_rule = "single_day_time_folds" if single_day_mode else "distinct_days"

    # Build event_id -> (unit_id, process_id, process_type, window_k, first_ts) lookup per day.
    # For process-to-process events, the root is the src process (Section 8.4).
    ev_to_unit_by_day: dict[str, dict[tuple[str, str], tuple[str, str, int]]] = defaultdict(dict)
    all_unit_ts: list[int] = []
    for unit in units:
        all_unit_ts.append(unit.first_ts_ns)
        for eid in unit.event_ids:
            ev_to_unit_by_day[unit.day][(eid, unit.process_id)] = (
                unit.unit_id,
                unit.process_type,
                unit.first_ts_ns,
            )

    fold_bounds: tuple[int, int] | None = None
    if single_day_mode and all_unit_ts:
        fold_bounds = (min(all_unit_ts), max(all_unit_ts))

    label_to_id: dict[str, int] = {}
    op_to_id: dict[str, int] = {}
    node_to_id: dict[str, int] = {}

    def _lbl(label: str) -> int:
        idx = label_to_id.get(label)
        if idx is None:
            idx = len(label_to_id)
            label_to_id[label] = idx
        return idx

    def _op(op: str) -> int:
        idx = op_to_id.get(op)
        if idx is None:
            idx = len(op_to_id)
            op_to_id[op] = idx
        return idx

    def _nid(nid: str) -> int:
        idx = node_to_id.get(nid)
        if idx is None:
            idx = len(node_to_id)
            node_to_id[nid] = idx
        return idx

    encoded_days: dict[str, list[tuple[int, str, int, int, int, int, int, bool, bool]]] = {}
    type_unit_maps: dict[str, dict[tuple[str, str], int]] = defaultdict(dict)
    type_unit_meta: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
    type_root_edges: dict[str, list[tuple[int, str, int]]] = defaultdict(list)
    type_active_days: dict[str, set[str]] = defaultdict(set)

    for day in distinct_days:
        ordered_evs = sorted(events_by_day[day], key=lambda e: (e.timestamp_rec, e.event_id))
        enc_list: list[tuple[int, str, int, int, int, int, int, bool, bool]] = []
        unit_lookup = ev_to_unit_by_day.get(day, {})

        for pos, ev in enumerate(ordered_evs):
            s_info = catalog.get(ev.src_node)
            d_info = catalog.get(ev.dst_node)
            s_is_subj = s_info.node_type == "subject"
            d_is_subj = d_info.node_type == "subject"
            enc_list.append(
                (
                    ev.timestamp_rec,
                    ev.event_id,
                    _nid(ev.src_node),
                    _nid(ev.dst_node),
                    _op(ev.operation),
                    _lbl(s_info.label),
                    _lbl(d_info.label),
                    s_is_subj,
                    d_is_subj,
                )
            )
            if not s_is_subj and not d_is_subj:
                continue
            root_proc_id = ev.src_node if s_is_subj else ev.dst_node
            uinfo = unit_lookup.get((ev.event_id, root_proc_id))
            if uinfo is None:
                continue
            unit_id, root_type, unit_first_ts = uinfo
            umap = type_unit_maps[root_type]
            key = (day, unit_id)
            uidx = umap.get(key)
            if uidx is None:
                uidx = len(type_unit_meta[root_type])
                umap[key] = uidx
                type_unit_meta[root_type].append((day, unit_id, unit_first_ts))
            type_root_edges[root_type].append((uidx, day, pos))
            type_active_days[root_type].add(day)

        encoded_days[day] = enc_list

    id_to_label = tuple(label for label, _ in sorted(label_to_id.items(), key=lambda x: x[1]))
    id_to_op = tuple(op for op, _ in sorted(op_to_id.items(), key=lambda x: x[1]))
    span_ns = cfg.span_s * NS_PER_SECOND

    tasks: list[_TypeTask] = []
    for ptype in sorted(type_root_edges):
        needed_days = {d: encoded_days[d] for d in sorted(type_active_days[ptype])}
        tasks.append(
            _TypeTask(
                process_type=ptype,
                unit_meta=type_unit_meta[ptype],
                day_events=needed_days,
                root_edges=type_root_edges[ptype],
                id_to_label=id_to_label,
                id_to_op=id_to_op,
                min_support_frac=cfg.min_support_frac,
                min_support_abs=cfg.min_support_abs,
                max_edges=cfg.max_edges_graph,
                max_nodes=cfg.max_nodes_graph,
                span_ns=span_ns,
                fanout_cap=cfg.fanout_cap,
                min_days=cfg.min_days,
                closed_only=cfg.closed_only,
                max_patterns=cfg.max_patterns_per_type,
                single_day_mode=single_day_mode,
                global_fold_bounds=fold_bounds,
            )
        )
    return tasks, stability_rule


def mine_tier_b_motifs(
    events_by_day: dict[str, Sequence[CleanedEvent]],
    training_units: Sequence[BehaviourUnit],
    catalog: NodeCatalog,
    cfg: MotifsConfig,
    *,
    workers: int = 1,
) -> TierBMiningResult:
    """Mine Tier B canonical temporal subgraph motifs over benign training days.

    Args:
        events_by_day: Cleaned events per benign training day ``day -> events``.
        training_units: Behaviour units constructed from those training days.
        catalog: Abstract node label catalog.
        cfg: Validated motif configuration section.
        workers: Process-pool worker count (outputs are identical for any value).

    Returns:
        :class:`TierBMiningResult` containing motifs and truncation diagnostics.

    Complexity:
        Exponential in ``max_edges_graph`` worst case, bounded by support pruning,
        ``span_s``, and ``fanout_cap``.
    """
    tasks, stability_rule = _build_tasks(events_by_day, training_units, catalog, cfg)
    if not tasks:
        return TierBMiningResult({}, stability_rule, 0, {}, {}, 0, 0)

    if workers > 1 and len(tasks) > 1:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            raw_results = list(pool.map(_mine_single_type, tasks))
    else:
        raw_results = [_mine_single_type(task) for task in tasks]

    # Ordered deterministic merge guarantees identical results for any worker count.
    raw_results.sort(key=lambda item: item[0])

    motifs_by_type: dict[str, list[TemporalMotif]] = {}
    fanout_by_type: dict[str, int] = {}
    pat_trunc_by_type: dict[str, int] = {}
    total_fanout = 0
    total_pat_trunc = 0
    total_motifs = 0

    for ptype, motifs, pat_trunc, fanout_trunc in raw_results:
        if motifs:
            motifs_by_type[ptype] = motifs
            total_motifs += len(motifs)
        if fanout_trunc > 0:
            fanout_by_type[ptype] = fanout_trunc
            total_fanout += fanout_trunc
        if pat_trunc > 0:
            pat_trunc_by_type[ptype] = pat_trunc
            total_pat_trunc += pat_trunc

    logger.info(
        "Tier B mining complete: types=%d motifs=%d fanout_trunc=%d pat_trunc=%d rule=%s",
        len(motifs_by_type),
        total_motifs,
        total_fanout,
        total_pat_trunc,
        stability_rule,
    )
    return TierBMiningResult(
        motifs_by_type=motifs_by_type,
        stability_rule_used=stability_rule,
        fanout_truncations=total_fanout,
        fanout_truncations_by_type=fanout_by_type,
        patterns_truncated_by_type=pat_trunc_by_type,
        total_patterns_truncated=total_pat_trunc,
        total_motifs=total_motifs,
    )


def find_tier_b_covered_events(
    events: Sequence[CleanedEvent],
    units: Sequence[BehaviourUnit],
    motifs_by_type: dict[str, list[TemporalMotif]],
    catalog: NodeCatalog,
    *,
    span_s: int,
    fanout_cap: int,
) -> tuple[dict[str, tuple[str, ...]], int]:
    """Identify all event IDs in one day covered by retained Tier B motifs.

    Guides expansion strictly along a prefix trie of retained patterns for each
    process type so matching never explores irrelevant subgraphs.

    Args:
        events: Cleaned events of a single UTC day.
        units: Behaviour units of that day.
        motifs_by_type: Retained Tier B motifs keyed by root process type.
        catalog: Abstract node label catalog.
        span_s: Temporal span window ``delta`` in seconds.
        fanout_cap: Per-node candidate fan-out limit.

    Returns:
        Tuple of ``(event_id -> sorted tuple of covering motif IDs, fanout_truncations)``.

    Complexity:
        Proportional to active trie prefixes within ``span_s`` and ``fanout_cap``.
    """
    if not events or not motifs_by_type:
        return {}, 0

    span_ns = span_s * NS_PER_SECOND
    ordered = sorted(events, key=lambda e: (e.timestamp_rec, e.event_id))

    # Pre-build per-type prefix tries: prefix_tuple -> list[motif_ids if terminal].
    valid_prefixes_by_type: dict[str, set[TemporalPattern]] = {}
    terminals_by_type: dict[str, dict[TemporalPattern, list[str]]] = {}
    for ptype, motifs in motifs_by_type.items():
        if not motifs:
            continue
        pref: set[TemporalPattern] = set()
        terms: dict[TemporalPattern, list[str]] = defaultdict(list)
        for m in motifs:
            for k in range(1, len(m.edges) + 1):
                pref.add(m.edges[:k])
            terms[m.edges].append(m.motif_id)
        valid_prefixes_by_type[ptype] = pref
        terminals_by_type[ptype] = terms

    # Build day adjacency list sorted by (ts_ns, event_id, pos).
    adj: dict[str, list[tuple[int, str, int]]] = defaultdict(list)
    for pos, ev in enumerate(ordered):
        adj[ev.src_node].append((ev.timestamp_rec, ev.event_id, pos))
        if ev.dst_node != ev.src_node:
            adj[ev.dst_node].append((ev.timestamp_rec, ev.event_id, pos))
    for entries in adj.values():
        entries.sort()

    unit_type_lookup: dict[tuple[str, str], str] = {}
    for u in units:
        for eid in u.event_ids:
            unit_type_lookup[(eid, u.process_id)] = u.process_type

    covering: dict[str, set[str]] = defaultdict(set)
    truncations = 0

    def _expand(
        pat: TemporalPattern,
        valid_prefixes: set[TemporalPattern],
        terminals: dict[TemporalPattern, list[str]],
        first_ts: int,
        last_ts: int,
        last_eid: str,
        vmap: tuple[str, ...],
        e_positions: tuple[int, ...],
    ) -> None:
        nonlocal truncations
        term_mids = terminals.get(pat)
        if term_mids:
            for p in e_positions:
                eid = ordered[p].event_id
                for mid in term_mids:
                    covering[eid].add(mid)

        if len(pat) >= 4 and not any(len(x) > len(pat) for x in valid_prefixes):
            return

        upper_key = (first_ts + span_ns, "\uffff", 10**18)
        lower_key = (last_ts, last_eid, 10**18)
        node_to_var = {nid: vi for vi, nid in enumerate(vmap)}
        candidates: set[int] = set()
        for nid in vmap:
            entries = adj.get(nid)
            if not entries:
                continue
            s_idx = bisect.bisect_right(entries, lower_key)
            e_idx = bisect.bisect_right(entries, upper_key)
            if e_idx <= s_idx:
                continue
            if e_idx - s_idx > fanout_cap:
                truncations += 1
                e_idx = s_idx + fanout_cap
            for i in range(s_idx, e_idx):
                candidates.add(entries[i][2])

        for cpos in sorted(candidates):
            cev = ordered[cpos]
            s_lbl = catalog.get(cev.src_node).label
            d_lbl = catalog.get(cev.dst_node).label
            u_var = node_to_var.get(cev.src_node)
            v_var = node_to_var.get(cev.dst_node)
            new_vmap = list(vmap)
            if u_var is None:
                u_var = len(new_vmap)
                new_vmap.append(cev.src_node)
            if v_var is None:
                if cev.dst_node == cev.src_node:
                    v_var = u_var
                else:
                    v_var = len(new_vmap)
                    new_vmap.append(cev.dst_node)
            new_pat = (*pat, (u_var, s_lbl, cev.operation, v_var, d_lbl))
            if new_pat not in valid_prefixes:
                continue
            _expand(
                new_pat,
                valid_prefixes,
                terminals,
                first_ts,
                cev.timestamp_rec,
                cev.event_id,
                tuple(new_vmap),
                (*e_positions, cpos),
            )

    for pos, ev in enumerate(ordered):
        s_info = catalog.get(ev.src_node)
        d_info = catalog.get(ev.dst_node)
        s_is_subj = s_info.node_type == "subject"
        d_is_subj = d_info.node_type == "subject"
        if not s_is_subj and not d_is_subj:
            continue
        root_proc = ev.src_node if s_is_subj else ev.dst_node
        root_type = unit_type_lookup.get((ev.event_id, root_proc))
        if root_type is None or root_type not in valid_prefixes_by_type:
            continue
        if ev.src_node == ev.dst_node:
            pat0: TemporalPattern = ((0, s_info.label, ev.operation, 0, d_info.label),)
            vmap0: tuple[str, ...] = (ev.src_node,)
        else:
            pat0 = ((0, s_info.label, ev.operation, 1, d_info.label),)
            vmap0 = (ev.src_node, ev.dst_node)
        valid_prefs = valid_prefixes_by_type[root_type]
        if pat0 not in valid_prefs:
            continue
        _expand(
            pat0,
            valid_prefs,
            terminals_by_type[root_type],
            ev.timestamp_rec,
            ev.timestamp_rec,
            ev.event_id,
            vmap0,
            (pos,),
        )

    return {eid: tuple(sorted(mids)) for eid, mids in covering.items()}, truncations
