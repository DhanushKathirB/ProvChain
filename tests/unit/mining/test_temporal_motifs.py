# TOY DATA — brute-force oracle, worker invariance, and catalogue tests for Tier B (Section 8.4).
"""Unit tests for provchain.mining.temporal_motifs and catalogue (Phase 3c)."""

from __future__ import annotations

import itertools
from pathlib import Path

from provchain.config import MotifsConfig
from provchain.data.windows import (
    NS_PER_SECOND,
    CleanedEvent,
    NodeCatalog,
    NodeInfo,
    build_behaviour_units,
)
from provchain.mining.catalogue import build_motif_catalogue, export_motif_catalogue
from provchain.mining.temporal_motifs import (
    TemporalPattern,
    canonicalize_edge_list,
    find_tier_b_covered_events,
    mine_tier_b_motifs,
)


def _toy_catalog() -> NodeCatalog:
    nodes = {
        "p1": NodeInfo("p1", "subject", "proc:web", "web"),
        "p2": NodeInfo("p2", "subject", "proc:web", "web"),
        "p3": NodeInfo("p3", "subject", "proc:worker", "worker"),
        "p4": NodeInfo("p4", "subject", "proc:worker", "worker"),
        "f1": NodeInfo("f1", "file", "file:/etc/cfg", "/etc/cfg"),
        "f2": NodeInfo("f2", "file", "file:/etc/cfg", "/etc/cfg"),
        "n1": NodeInfo("n1", "netflow", "net:443:public", "x:443"),
        "n2": NodeInfo("n2", "netflow", "net:443:public", "y:443"),
    }
    return NodeCatalog(os_family="linux", nodes=nodes)


def _is_weakly_connected_extension(chosen: tuple[CleanedEvent, ...]) -> bool:
    seen: set[str] = {chosen[0].src_node, chosen[0].dst_node}
    for ev in chosen[1:]:
        if ev.src_node not in seen and ev.dst_node not in seen:
            return False
        seen.add(ev.src_node)
        seen.add(ev.dst_node)
    return True


def _brute_force_tier_b(
    events_by_day: dict[str, list[CleanedEvent]],
    catalog: NodeCatalog,
    *,
    min_sup: int,
    max_edges: int,
    max_nodes: int,
    span_s: int,
    min_days: int,
    closed_only: bool,
) -> dict[tuple[str, TemporalPattern], int]:
    span_ns = span_s * NS_PER_SECOND
    pat_units: dict[tuple[str, TemporalPattern], set[str]] = {}
    pat_days: dict[tuple[str, TemporalPattern], set[str]] = {}

    for day, evs in events_by_day.items():
        ordered = sorted(evs, key=lambda e: (e.timestamp_rec, e.event_id))
        units = build_behaviour_units(ordered, catalog, day=day, width_s=300)
        ev_unit = {}
        for u in units:
            for eid in u.event_ids:
                ev_unit[(eid, u.process_id)] = (u.unit_id, u.process_type)

        for length in range(1, min(max_edges, len(ordered)) + 1):
            for chosen in itertools.combinations(ordered, length):
                first = chosen[0]
                s_info = catalog.get(first.src_node)
                d_info = catalog.get(first.dst_node)
                if s_info.node_type != "subject" and d_info.node_type != "subject":
                    continue
                if chosen[-1].timestamp_rec - first.timestamp_rec > span_ns:
                    continue
                if not _is_weakly_connected_extension(chosen):
                    continue
                distinct_nodes = {n for ev in chosen for n in (ev.src_node, ev.dst_node)}
                if len(distinct_nodes) > max_nodes:
                    continue
                root_proc = first.src_node if s_info.node_type == "subject" else first.dst_node
                unit_id, root_type = ev_unit[(first.event_id, root_proc)]
                raw_pat = [
                    (
                        ev.src_node,
                        catalog.get(ev.src_node).label,
                        ev.operation,
                        ev.dst_node,
                        catalog.get(ev.dst_node).label,
                    )
                    for ev in chosen
                ]
                canon = canonicalize_edge_list(raw_pat)
                key = (root_type, canon)
                pat_units.setdefault(key, set()).add(unit_id)
                pat_days.setdefault(key, set()).add(day)

    freq = {
        key: len(uids)
        for key, uids in pat_units.items()
        if len(uids) >= min_sup and len(pat_days[key]) >= min_days
    }
    if not closed_only:
        return freq

    kept: dict[tuple[str, TemporalPattern], int] = {}
    for (ptype, pat), sup in freq.items():
        dominated = False
        for (qtype, qpat), qsup in freq.items():
            if qtype != ptype or qsup != sup or len(qpat) <= len(pat):
                continue
            for sub in itertools.combinations(qpat, len(pat)):
                if canonicalize_edge_list(sub) == pat:
                    dominated = True
                    break
            if dominated:
                break
        if not dominated:
            kept[(ptype, pat)] = sup
    return kept


def test_tier_b_matches_brute_force_oracle_and_worker_invariant() -> None:
    cat = _toy_catalog()
    events_by_day = {
        "2018-04-02": [
            CleanedEvent("d1_1", "2018-04-02", "f1", "p1", "EVENT_READ", 10 * NS_PER_SECOND),
            CleanedEvent("d1_2", "2018-04-02", "p1", "n1", "EVENT_SENDTO", 20 * NS_PER_SECOND),
            CleanedEvent("d1_3", "2018-04-02", "p1", "f1", "EVENT_WRITE", 35 * NS_PER_SECOND),
            CleanedEvent("d1_4", "2018-04-02", "f2", "p3", "EVENT_READ", 10 * NS_PER_SECOND),
            CleanedEvent("d1_5", "2018-04-02", "p3", "n2", "EVENT_SENDTO", 25 * NS_PER_SECOND),
        ],
        "2018-04-03": [
            CleanedEvent("d2_1", "2018-04-03", "f2", "p2", "EVENT_READ", 10 * NS_PER_SECOND),
            CleanedEvent("d2_2", "2018-04-03", "p2", "n2", "EVENT_SENDTO", 25 * NS_PER_SECOND),
            CleanedEvent("d2_3", "2018-04-03", "p2", "f2", "EVENT_WRITE", 30 * NS_PER_SECOND),
            CleanedEvent("d2_4", "2018-04-03", "f1", "p4", "EVENT_READ", 15 * NS_PER_SECOND),
            CleanedEvent("d2_5", "2018-04-03", "p4", "n1", "EVENT_SENDTO", 30 * NS_PER_SECOND),
            # Outside 60s span
            CleanedEvent("d2_6", "2018-04-03", "p4", "f1", "EVENT_WRITE", 120 * NS_PER_SECOND),
        ],
    }
    units = [
        *build_behaviour_units(events_by_day["2018-04-02"], cat, day="2018-04-02", width_s=300),
        *build_behaviour_units(events_by_day["2018-04-03"], cat, day="2018-04-03", width_s=300),
    ]
    cfg = MotifsConfig(
        min_support_frac=0.01,
        min_support_abs=2,
        max_len_seq=4,
        gap_s=60,
        max_edges_graph=3,
        max_nodes_graph=3,
        span_s=60,
        fanout_cap=50,
        max_patterns_per_type=100,
        min_days=2,
        closed_only=True,
    )

    res_1 = mine_tier_b_motifs(events_by_day, units, cat, cfg, workers=1)
    res_4 = mine_tier_b_motifs(events_by_day, units, cat, cfg, workers=4)
    assert res_1 == res_4
    assert res_1.fanout_truncations == 0

    actual = {
        (m.process_type, m.edges): m.support_abs for ms in res_1.motifs_by_type.values() for m in ms
    }
    expected = _brute_force_tier_b(
        events_by_day,
        cat,
        min_sup=2,
        max_edges=3,
        max_nodes=3,
        span_s=60,
        min_days=2,
        closed_only=True,
    )
    assert actual == expected


def test_tier_b_fanout_truncation_logged_and_coverage_works(tmp_path: Path) -> None:
    cat = _toy_catalog()
    events_by_day = {
        "2018-04-02": [
            CleanedEvent("e1", "2018-04-02", "f1", "p1", "EVENT_READ", 1 * NS_PER_SECOND),
            CleanedEvent("e2", "2018-04-02", "p1", "n1", "EVENT_SENDTO", 2 * NS_PER_SECOND),
            CleanedEvent("e3", "2018-04-02", "p1", "f1", "EVENT_WRITE", 3 * NS_PER_SECOND),
        ],
        "2018-04-03": [
            CleanedEvent("e4", "2018-04-03", "f2", "p2", "EVENT_READ", 1 * NS_PER_SECOND),
            CleanedEvent("e5", "2018-04-03", "p2", "n2", "EVENT_SENDTO", 2 * NS_PER_SECOND),
            CleanedEvent("e6", "2018-04-03", "p2", "f2", "EVENT_WRITE", 3 * NS_PER_SECOND),
        ],
    }
    units = [
        *build_behaviour_units(events_by_day["2018-04-02"], cat, day="2018-04-02", width_s=300),
        *build_behaviour_units(events_by_day["2018-04-03"], cat, day="2018-04-03", width_s=300),
    ]
    cfg = MotifsConfig(
        min_support_frac=0.01,
        min_support_abs=2,
        max_len_seq=3,
        gap_s=60,
        max_edges_graph=2,
        max_nodes_graph=3,
        span_s=60,
        fanout_cap=1,  # Force truncation: 2 candidate edges follow e1 and e4
        max_patterns_per_type=100,
        min_days=2,
        closed_only=True,
    )
    res = mine_tier_b_motifs(events_by_day, units, cat, cfg, workers=1)
    assert res.fanout_truncations >= 2
    assert res.total_motifs >= 1

    cov, trunc = find_tier_b_covered_events(
        events_by_day["2018-04-02"],
        [u for u in units if u.day == "2018-04-02"],
        res.motifs_by_type,
        cat,
        span_s=60,
        fanout_cap=50,
    )
    assert trunc == 0
    assert "e1" in cov and "e2" in cov

    entries = build_motif_catalogue([], [m for ms in res.motifs_by_type.values() for m in ms])
    out = export_motif_catalogue(entries, tmp_path / "cat")
    assert Path(out["json_path"]).is_file()
    assert Path(out["csv_path"]).is_file()
    assert Path(out["md_path"]).is_file()
    assert len(out["json_sha256"]) == 64
