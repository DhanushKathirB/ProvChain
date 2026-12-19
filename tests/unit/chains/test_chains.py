# TOY DATA — unit tests for hub control, time-respecting search, and chain assembly (Section 8.8).
"""Unit tests for provchain.chains (Phase 3e)."""

from __future__ import annotations

from provchain.chains.assemble import assemble_chains
from provchain.chains.build_graph import build_day_graph
from provchain.chains.connect import connect_alerts
from provchain.chains.hubs import HubList, build_hub_list
from provchain.config import ChainsConfig
from provchain.data.windows import (
    NS_PER_SECOND,
    CleanedEvent,
    NodeCatalog,
    NodeInfo,
    build_behaviour_units,
)
from provchain.scoring.novelty import DayScoringResult


def _toy_catalog() -> NodeCatalog:
    nodes = {
        "a1": NodeInfo("a1", "subject", "proc:nginx", "nginx"),
        "mid": NodeInfo("mid", "file", "file:TMP.so", "/tmp/drop.so"),
        "hub": NodeInfo("hub", "file", "file:/dev/null", "/dev/null"),
        "a2": NodeInfo("a2", "subject", "proc:sh", "sh"),
        "orphan": NodeInfo("orphan", "subject", "proc:weird", "weird"),
    }
    return NodeCatalog(os_family="linux", nodes=nodes)


def _dummy_scoring(
    day: str, node_scores: dict[str, float], edge_scores: dict[str, float]
) -> DayScoringResult:
    return DayScoringResult(
        day=day,
        event_scores={},
        unit_scores={},
        node_scores=node_scores,
        edge_scores=edge_scores,
        node_primary_reason={},
        reason_completeness=1.0,
    )


def _cfg(**overrides: object) -> ChainsConfig:
    base = {
        "depth": 5,
        "max_span_s": 3600,
        "beta": 2.0,
        "hub_label_frac": 0.20,
        "hub_degree_pct": 99.9,
        "min_alerts": 2,
        "top_k": 20,
        "max_expanded_nodes": 5000,
    }
    base.update(overrides)
    return ChainsConfig.model_validate(base)


def test_time_respecting_search_never_uses_backward_edge() -> None:
    cat = _toy_catalog()
    # Edge 1 (a1 -> mid) at t=20s; Edge 2 (mid -> a2) at t=10s (backward in time!).
    events = [
        CleanedEvent("e1", "2018-04-06", "a1", "mid", "EVENT_WRITE", 20 * NS_PER_SECOND),
        CleanedEvent("e2", "2018-04-06", "mid", "a2", "EVENT_READ", 10 * NS_PER_SECOND),
    ]
    scoring = _dummy_scoring(
        "2018-04-06", {"a1": 2.5, "a2": 2.5, "mid": 0.2}, {"e1": 2.0, "e2": 2.0}
    )
    dg = build_day_graph("2018-04-06", events, scoring, cat, frozenset({"a1", "a2"}), None)
    conn = connect_alerts(dg, _cfg())
    assert conn.paths == ()

    # Now make timestamps non-decreasing (10s -> 20s): connects!
    events_ok = [
        CleanedEvent("e1", "2018-04-06", "a1", "mid", "EVENT_WRITE", 10 * NS_PER_SECOND),
        CleanedEvent("e2", "2018-04-06", "mid", "a2", "EVENT_READ", 20 * NS_PER_SECOND),
    ]
    dg_ok = build_day_graph("2018-04-06", events_ok, scoring, cat, frozenset({"a1", "a2"}), None)
    conn_ok = connect_alerts(dg_ok, _cfg())
    assert len(conn_ok.paths) == 1
    assert conn_ok.paths[0].node_ids == ("a1", "mid", "a2")
    assert conn_ok.paths[0].edge_ids == ("e1", "e2")


def test_hub_blocked_as_intermediate_but_allowed_as_endpoint() -> None:
    cat = _toy_catalog()
    events = [
        CleanedEvent("e1", "2018-04-06", "a1", "hub", "EVENT_WRITE", 10 * NS_PER_SECOND),
        CleanedEvent("e2", "2018-04-06", "hub", "a2", "EVENT_READ", 20 * NS_PER_SECOND),
    ]
    scoring = _dummy_scoring(
        "2018-04-06", {"a1": 2.5, "hub": 2.5, "a2": 2.5}, {"e1": 2.0, "e2": 2.0}
    )
    hubs = HubList(
        hub_labels=frozenset({"file:/dev/null"}),
        hub_node_ids=frozenset(),
        degree_threshold=100.0,
        total_training_units=10,
    )
    # Only a1 and a2 are alerts -> hub cannot relay between them.
    dg_blocked = build_day_graph("2018-04-06", events, scoring, cat, frozenset({"a1", "a2"}), hubs)
    assert connect_alerts(dg_blocked, _cfg()).paths == ()

    # If hub itself IS an alert, paths a1->hub and hub->a2 connect directly (endpoint allowed).
    dg_endpoint = build_day_graph(
        "2018-04-06", events, scoring, cat, frozenset({"a1", "hub", "a2"}), hubs
    )
    conn_ep = connect_alerts(dg_endpoint, _cfg())
    pairs = {(p.src_alert_id, p.dst_alert_id) for p in conn_ep.paths}
    assert ("a1", "hub") in pairs
    assert ("hub", "a2") in pairs
    assert ("a1", "a2") not in pairs


def test_assemble_chains_ranks_separates_orphans_and_truncates_expansions() -> None:
    cat = _toy_catalog()
    events = [
        CleanedEvent("e1", "2018-04-06", "a1", "mid", "EVENT_WRITE", 10 * NS_PER_SECOND),
        CleanedEvent("e2", "2018-04-06", "mid", "a2", "EVENT_READ", 20 * NS_PER_SECOND),
    ]
    scoring = _dummy_scoring(
        "2018-04-06",
        {"a1": 3.0, "a2": 2.5, "orphan": 4.0, "mid": 0.2},
        {"e1": 2.0, "e2": 2.0},
    )
    dg = build_day_graph(
        "2018-04-06", events, scoring, cat, frozenset({"a1", "a2", "orphan"}), None
    )
    res = assemble_chains(dg, _cfg())
    assert len(res.chains) == 1
    assert res.chains[0].alert_node_ids == ("a1", "a2")
    assert res.chains[0].score == 5.5
    assert res.orphan_alert_ids == ("orphan",)

    # Force complexity guard truncation using minimum valid cap=1 (2-hop path needs >1 expansion).
    res_trunc = assemble_chains(dg, _cfg(max_expanded_nodes=1))
    assert res_trunc.expansions_truncated > 0


def test_build_hub_list_from_training_units() -> None:
    cat = _toy_catalog()
    events = [
        CleanedEvent(f"t{i}", "2018-04-02", "a1", "hub", "EVENT_WRITE", i * NS_PER_SECOND)
        for i in range(1, 5)
    ]
    # Add low-degree peripheral edge so a1/hub strictly exceed the 50th percentile degree.
    events.append(
        CleanedEvent("t5", "2018-04-02", "orphan", "mid", "EVENT_READ", 5 * NS_PER_SECOND)
    )
    units = build_behaviour_units(events, cat, day="2018-04-02", width_s=300)
    hubs = build_hub_list(units, events, _cfg(hub_label_frac=0.5, hub_degree_pct=50.0))
    assert "file:/dev/null" in hubs.hub_labels
    assert "a1" in hubs.hub_node_ids
    assert "hub" in hubs.hub_node_ids
    assert "mid" not in hubs.hub_node_ids


def test_depth_and_max_span_bounds() -> None:
    cat = _toy_catalog()
    events = [
        CleanedEvent("e1", "2018-04-06", "a1", "mid", "EVENT_WRITE", 10 * NS_PER_SECOND),
        CleanedEvent("e2", "2018-04-06", "mid", "a2", "EVENT_READ", 100 * NS_PER_SECOND),
    ]
    scoring = _dummy_scoring("2018-04-06", {"a1": 2.0, "a2": 2.0}, {"e1": 1.0, "e2": 1.0})
    dg = build_day_graph("2018-04-06", events, scoring, cat, frozenset({"a1", "a2"}), None)
    assert connect_alerts(dg, _cfg(depth=1)).paths == ()
    assert connect_alerts(dg, _cfg(max_span_s=50)).paths == ()
    assert len(connect_alerts(dg, _cfg(depth=2, max_span_s=90)).paths) == 1


def test_beta_cost_prefers_anomalous_path() -> None:
    nodes = {
        "a1": NodeInfo("a1", "subject", "proc:nginx", "nginx"),
        "quiet": NodeInfo("quiet", "file", "file:/etc/a", "/etc/a"),
        "noisy": NodeInfo("noisy", "file", "file:/tmp/b", "/tmp/b"),
        "a2": NodeInfo("a2", "subject", "proc:sh", "sh"),
    }
    cat = NodeCatalog(os_family="linux", nodes=nodes)
    events = [
        CleanedEvent("q1", "2018-04-06", "a1", "quiet", "EVENT_WRITE", 10 * NS_PER_SECOND),
        CleanedEvent("q2", "2018-04-06", "quiet", "a2", "EVENT_READ", 20 * NS_PER_SECOND),
        CleanedEvent("n1", "2018-04-06", "a1", "noisy", "EVENT_WRITE", 10 * NS_PER_SECOND),
        CleanedEvent("n2", "2018-04-06", "noisy", "a2", "EVENT_READ", 20 * NS_PER_SECOND),
    ]
    scoring = _dummy_scoring(
        "2018-04-06",
        {"a1": 2.5, "a2": 2.5},
        {"q1": 0.1, "q2": 0.1, "n1": 2.0, "n2": 2.0},
    )
    dg = build_day_graph(
        "2018-04-06", events, scoring, cat, frozenset({"a1", "a2"}), None, beta=2.0
    )
    conn = connect_alerts(dg, _cfg(beta=2.0))
    assert len(conn.paths) == 1
    assert conn.paths[0].node_ids == ("a1", "noisy", "a2")
    assert conn.paths[0].edge_ids == ("n1", "n2")


def test_pareto_dominance_keeps_tighter_anchor_path() -> None:
    nodes = {
        "a1": NodeInfo("a1", "subject", "proc:a", "a"),
        "x1": NodeInfo("x1", "file", "file:/tmp/x1", "/tmp/x1"),
        "u": NodeInfo("u", "subject", "proc:u", "u"),
        "a2": NodeInfo("a2", "subject", "proc:b", "b"),
    }
    cat = NodeCatalog(os_family="linux", nodes=nodes)
    # Path 1 (p1_a, p1_b): cost 2.0, arrives at u at t=100 with anchor=0, hops=2.
    # Path 2 (p2_a): cost 5.0, arrives at u at t=100 with anchor=100, hops=1.
    # Tail u->a2 is at t=150 with max_span_s=100: Path 1 exceeds span (150-0 > 100), Path 2 fits.
    events = [
        CleanedEvent("p1_a", "2018-04-06", "a1", "x1", "EVENT_WRITE", 0),
        CleanedEvent("p1_b", "2018-04-06", "x1", "u", "EVENT_READ", 100 * NS_PER_SECOND),
        CleanedEvent("p2_a", "2018-04-06", "a1", "u", "EVENT_WRITE", 100 * NS_PER_SECOND),
        CleanedEvent("tail", "2018-04-06", "u", "a2", "EVENT_READ", 150 * NS_PER_SECOND),
    ]
    scoring = _dummy_scoring(
        "2018-04-06",
        {"a1": 2.5, "a2": 2.5},
        {"p1_a": 2.0, "p1_b": 2.0, "p2_a": 0.0, "tail": 2.0},
    )
    dg = build_day_graph(
        "2018-04-06", events, scoring, cat, frozenset({"a1", "a2"}), None, beta=4.0
    )
    conn = connect_alerts(dg, _cfg(depth=3, max_span_s=100, beta=4.0))
    assert len(conn.paths) == 1
    assert conn.paths[0].edge_ids == ("p2_a", "tail")


def test_assemble_chains_topk_truncation() -> None:
    nodes = {
        f"n{i}_{s}": NodeInfo(f"n{i}_{s}", "subject", f"proc:p{i}", f"p{i}")
        for i in range(3)
        for s in ("a", "b")
    }
    cat = NodeCatalog(os_family="linux", nodes=nodes)
    events = [
        CleanedEvent(f"e{i}", "2018-04-06", f"n{i}_a", f"n{i}_b", "EVENT_FORK", 10 * NS_PER_SECOND)
        for i in range(3)
    ]
    scores = {f"n{i}_{s}": float(i + 1) for i in range(3) for s in ("a", "b")}
    scoring = _dummy_scoring("2018-04-06", scores, {f"e{i}": 1.0 for i in range(3)})
    dg = build_day_graph("2018-04-06", events, scoring, cat, frozenset(scores), None)
    res = assemble_chains(dg, _cfg(top_k=2))
    assert res.total_components_before_topk == 3
    assert res.chains_truncated_by_topk == 1
    assert len(res.chains) == 2
    assert res.chains[0].score == 6.0
    assert res.chains[1].score == 4.0
