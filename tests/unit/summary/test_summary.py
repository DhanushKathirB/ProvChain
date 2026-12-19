# TOY DATA — unit tests for reversible summarisation, explanations, and exports (Section 8.9-8.10).
"""Unit tests for provchain.summary (Phase 3f)."""

from __future__ import annotations

import csv
import json
import xml.etree.ElementTree as ET
from pathlib import Path

from provchain.chains.assemble import CausalChain
from provchain.chains.hubs import HubList
from provchain.data.windows import NS_PER_SECOND, CleanedEvent, NodeCatalog, NodeInfo
from provchain.mining.catalogue import CatalogueEntry
from provchain.scoring.novelty import DayScoringResult, EventScoreRecord
from provchain.summary.compress import expand_summary, summarise_chain
from provchain.summary.explain import build_chain_narrative
from provchain.summary.export import export_chain_summary, to_graphviz_dot


def _make_rec(
    event_id: str,
    src: str,
    dst: str,
    op: str,
    ts_s: int,
    *,
    score: float,
    rarity: float,
    novelty: int,
    reason_code: str,
    covering: tuple[str, ...] = (),
    process_type: str = "proc:nginx",
    token_rendered: str = "out:EVENT_WRITE->file:TMP",
    backoff_source: str = "self",
    penalty: float = 0.0,
) -> EventScoreRecord:
    return EventScoreRecord(
        event_id=event_id,
        day="2018-04-06",
        timestamp_rec=ts_s * NS_PER_SECOND,
        src_node=src,
        dst_node=dst,
        operation=op,
        process_id=src,
        process_type=process_type,
        token_rendered=token_rendered,
        rarity=rarity,
        novelty=novelty,
        penalty=penalty,
        score=score,
        backoff_source=backoff_source,
        token_count=2 if reason_code == "covered_by_motif" else 0,
        model_total_tokens=100,
        covering_motif_ids=covering,
        reason_code=reason_code,  # type: ignore[arg-type]
    )


def _toy_catalogue() -> list[CatalogueEntry]:
    return [
        CatalogueEntry(
            motif_id="A:proc_nginx:abc123",
            process_type="proc:nginx",
            tier="A",
            rendered="proc:nginx: out:EVENT_WRITE->file:TMP",
            length=1,
            support_abs=42,
            support_frac=0.25,
            n_days=2,
            first_seen_day="2018-04-02",
            last_seen_day="2018-04-03",
            day_counts={"2018-04-02": 20, "2018-04-03": 22},
            example_unit_ids=("u1",),
            example_event_ids=(),
            stability_rule="min_days>=2",
            raw_pattern=[{"direction": "out", "operation": "EVENT_WRITE", "peer": "file:TMP"}],
        )
    ]


def _build_fixture_chain() -> tuple[
    CausalChain,
    list[CleanedEvent],
    DayScoringResult,
    NodeCatalog,
    HubList,
]:
    nodes = {
        "a1": NodeInfo("a1", "subject", "proc:nginx", "nginx"),
        "a2": NodeInfo("a2", "subject", "proc:sh", "sh"),
        "relay1": NodeInfo("relay1", "file", "file:/tmp/stage1", "/tmp/stage1"),
        "relay2": NodeInfo("relay2", "subject", "proc:curl", "curl"),
        "sib1": NodeInfo("sib1", "file", "file:TMP", "/tmp/t1"),
        "sib2": NodeInfo("sib2", "file", "file:TMP", "/tmp/t2"),
        "sib3": NodeInfo("sib3", "file", "file:TMP", "/tmp/t3"),
        "hub_leaf": NodeInfo("hub_leaf", "file", "file:/dev/null", "/dev/null"),
    }
    catalog = NodeCatalog(os_family="linux", nodes=nodes)
    events = [
        # Parallel edges (step a merge) between a1 and relay1
        CleanedEvent("e1", "2018-04-06", "a1", "relay1", "EVENT_WRITE", 10 * NS_PER_SECOND),
        CleanedEvent("e2", "2018-04-06", "a1", "relay1", "EVENT_WRITE", 12 * NS_PER_SECOND),
        # Linear degree-2 relays (step c contract): relay1 -> relay2 -> a2
        CleanedEvent("e3", "2018-04-06", "relay1", "relay2", "EVENT_READ", 15 * NS_PER_SECOND),
        CleanedEvent("e4", "2018-04-06", "relay2", "a2", "EVENT_EXECUTE", 18 * NS_PER_SECOND),
        # Three sibling non-alert leaves (step b group)
        CleanedEvent("e5", "2018-04-06", "a1", "sib1", "EVENT_WRITE", 20 * NS_PER_SECOND),
        CleanedEvent("e6", "2018-04-06", "a1", "sib2", "EVENT_WRITE", 21 * NS_PER_SECOND),
        CleanedEvent("e7", "2018-04-06", "a1", "sib3", "EVENT_WRITE", 22 * NS_PER_SECOND),
        # Hub leaf (step d prune)
        CleanedEvent("e8", "2018-04-06", "a2", "hub_leaf", "EVENT_WRITE", 25 * NS_PER_SECOND),
    ]
    recs = {
        "e1": _make_rec(
            "e1",
            "a1",
            "relay1",
            "EVENT_WRITE",
            10,
            score=1.8,
            rarity=0.8,
            novelty=1,
            reason_code="uncovered_action",
        ),
        "e2": _make_rec(
            "e2",
            "a1",
            "relay1",
            "EVENT_WRITE",
            12,
            score=0.3,
            rarity=0.3,
            novelty=0,
            reason_code="covered_by_motif",
            covering=("A:proc_nginx:abc123",),
        ),
        "e3": _make_rec(
            "e3",
            "relay1",
            "relay2",
            "EVENT_READ",
            15,
            score=2.5,
            rarity=0.5,
            novelty=1,
            reason_code="unseen_or_sparse_type",
            process_type="proc:curl",
            backoff_source="global",
            penalty=1.0,
        ),
        "e4": _make_rec(
            "e4",
            "relay2",
            "a2",
            "EVENT_EXECUTE",
            18,
            score=1.9,
            rarity=0.9,
            novelty=1,
            reason_code="uncovered_action",
        ),
        "e5": _make_rec(
            "e5",
            "a1",
            "sib1",
            "EVENT_WRITE",
            20,
            score=0.2,
            rarity=0.2,
            novelty=0,
            reason_code="covered_by_motif",
            covering=("A:proc_nginx:abc123",),
        ),
        "e6": _make_rec(
            "e6",
            "a1",
            "sib2",
            "EVENT_WRITE",
            21,
            score=0.2,
            rarity=0.2,
            novelty=0,
            reason_code="covered_by_motif",
            covering=("A:proc_nginx:abc123",),
        ),
        "e7": _make_rec(
            "e7",
            "a1",
            "sib3",
            "EVENT_WRITE",
            22,
            score=0.2,
            rarity=0.2,
            novelty=0,
            reason_code="covered_by_motif",
            covering=("A:proc_nginx:abc123",),
        ),
        "e8": _make_rec(
            "e8",
            "a2",
            "hub_leaf",
            "EVENT_WRITE",
            25,
            score=0.1,
            rarity=0.1,
            novelty=0,
            reason_code="covered_by_motif",
            covering=("A:proc_nginx:abc123",),
        ),
    }
    scoring = DayScoringResult(
        day="2018-04-06",
        event_scores=recs,
        unit_scores={},
        node_scores={
            "a1": 2.5,
            "a2": 2.4,
            "relay1": 0.9,
            "relay2": 0.8,
            "sib1": 0.2,
            "sib2": 0.2,
            "sib3": 0.2,
            "hub_leaf": 0.1,
        },
        edge_scores={eid: r.score for eid, r in recs.items()},
        node_primary_reason={
            "a1": "uncovered_action",
            "a2": "unseen_or_sparse_type",
            "relay1": "uncovered_action",
            "relay2": "unseen_or_sparse_type",
            "sib1": "covered_by_motif",
            "sib2": "covered_by_motif",
            "sib3": "covered_by_motif",
            "hub_leaf": "covered_by_motif",
        },
        reason_completeness=1.0,
    )
    chain = CausalChain(
        chain_id="2018-04-06:chain:001:deadbeef01",
        day="2018-04-06",
        rank=1,
        score=4.9,
        alert_node_ids=("a1", "a2"),
        node_ids=tuple(sorted(nodes.keys())),
        edge_ids=tuple(ev.event_id for ev in events),
        connecting_path_count=1,
    )
    hubs = HubList(
        hub_labels=frozenset({"file:/dev/null"}),
        hub_node_ids=frozenset(),
        degree_threshold=100.0,
        total_training_units=50,
    )
    return chain, events, scoring, catalog, hubs


def test_summarise_chain_applies_all_four_steps_and_expands_losslessly() -> None:
    chain, events, scoring, catalog, hubs = _build_fixture_chain()
    summary = summarise_chain(chain, events, scoring, catalog, hubs, enabled=True)

    # All four compression steps fired.
    assert summary.metrics.edges_merged_delta >= 1
    assert summary.metrics.nodes_grouped_delta == 2  # 3 siblings -> 1 group
    assert summary.metrics.nodes_contracted_delta == 2  # relay1 + relay2
    assert summary.metrics.nodes_pruned_delta == 1  # hub_leaf
    assert summary.metrics.edge_compression_ratio > 1.0
    assert summary.metrics.node_compression_ratio > 1.0
    assert summary.metrics.alert_retention == 1.0

    # Verify group node keeps alert nodes individual and carries all 3 siblings.
    group_nodes = [n for n in summary.nodes if n.is_group]
    assert len(group_nodes) == 1
    assert group_nodes[0].cardinality == 3
    assert set(group_nodes[0].member_node_ids) == {"sib1", "sib2", "sib3"}

    # Verify contracted edge preserves hidden labels and nodes.
    contracted_edges = [e for e in summary.edges if e.is_contracted]
    assert len(contracted_edges) == 1
    assert contracted_edges[0].src == "a1"
    assert contracted_edges[0].dst == "a2"
    assert set(contracted_edges[0].hidden_node_ids) == {"relay1", "relay2"}
    assert "file:/tmp/stage1" in contracted_edges[0].hidden_labels
    assert "proc:curl" in contracted_edges[0].hidden_labels

    # Lossless expansion purely from summary metadata.
    expanded = expand_summary(summary)
    assert expanded.raw_node_ids == frozenset(chain.node_ids)
    assert expanded.raw_event_ids == frozenset(ev.event_id for ev in events)
    assert expanded.individual_alert_ids == frozenset({"a1", "a2"})


def test_summarise_chain_disabled_preserves_raw_subgraph() -> None:
    chain, events, scoring, catalog, hubs = _build_fixture_chain()
    summary = summarise_chain(chain, events, scoring, catalog, hubs, enabled=False)
    assert summary.summarisation_enabled is False
    assert summary.metrics.raw_node_count == summary.metrics.summary_node_count
    assert summary.metrics.raw_edge_count == summary.metrics.summary_edge_count
    assert summary.metrics.edge_compression_ratio == 1.0
    assert summary.metrics.node_compression_ratio == 1.0
    assert summary.metrics.alert_retention == 1.0


def test_narrative_is_deterministic_and_covers_all_reason_codes() -> None:
    chain, events, scoring, catalog, hubs = _build_fixture_chain()
    summary = summarise_chain(chain, events, scoring, catalog, hubs)
    cat = _toy_catalogue()
    n1 = build_chain_narrative(summary, events, scoring, catalog, cat)
    n2 = build_chain_narrative(summary, events, scoring, catalog, cat)
    assert n1 == n2
    assert "A:proc_nginx:abc123" in n1.text
    assert "support=42" in n1.text
    assert "uncovered action" in n1.text
    assert "unseen or sparse" in n1.text
    assert "backoff=global" in n1.text
    # Strictly chronological order.
    ts_list = [s.timestamp_ns for s in n1.steps]
    assert ts_list == sorted(ts_list)


def test_export_chain_summary_writes_valid_artifacts(tmp_path: Path) -> None:
    chain, events, scoring, catalog, hubs = _build_fixture_chain()
    summary = summarise_chain(chain, events, scoring, catalog, hubs)
    narrative = build_chain_narrative(summary, events, scoring, catalog, _toy_catalogue())
    out = export_chain_summary(summary, scoring, narrative, tmp_path)

    cyto = json.loads(Path(out["cytoscape_json"]).read_text(encoding="utf-8"))
    assert len(cyto["elements"]["nodes"]) == len(summary.nodes)
    assert len(cyto["elements"]["edges"]) == len(summary.edges)

    dot = to_graphviz_dot(summary)
    assert dot.startswith('digraph "')
    assert "->" in dot

    svg_text = Path(out["svg"]).read_text(encoding="utf-8")
    root = ET.fromstring(svg_text)
    assert root.tag.endswith("svg")
    assert out["svg_renderer"] in ("graphviz_dot", "builtin_svg")

    with Path(out["csv"]).open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == len(summary.edges)
