# TOY DATA — unit tests for behaviour units, tumbling windows, and sequence deduplication.
"""Unit tests for provchain.data.windows (Phase 3a)."""

from __future__ import annotations

from pathlib import Path

import pytest

from provchain.data.manifest import load_manifest
from provchain.data.schema import discover_schema
from provchain.data.views import open_duckdb, register_dataset_views
from provchain.data.windows import (
    NS_PER_SECOND,
    CleanedEvent,
    NodeCatalog,
    NodeInfo,
    build_behaviour_units,
    build_node_catalog,
    deduplicate_sequences,
    derive_parent_types,
    format_action_token,
    load_day_cleaned_events,
)


def _toy_catalog() -> NodeCatalog:
    nodes = {
        "p_parent": NodeInfo("p_parent", "subject", "proc:bash", "bash"),
        "p1": NodeInfo("p1", "subject", "proc:nginx", "nginx"),
        "p2": NodeInfo("p2", "subject", "proc:nginx", "nginx"),
        "f1": NodeInfo("f1", "file", "file:/etc/*.conf", "/etc/nginx.conf"),
        "n1": NodeInfo("n1", "netflow", "net:80:public", "x:80"),
    }
    return NodeCatalog(os_family="linux", nodes=nodes)


def test_tumbling_windows_collapse_runs_and_track_parents() -> None:
    cat = _toy_catalog()
    events = [
        CleanedEvent("e0", "2018-04-02", "p_parent", "p1", "EVENT_FORK", 10 * NS_PER_SECOND),
        CleanedEvent("e1", "2018-04-02", "f1", "p1", "EVENT_READ", 20 * NS_PER_SECOND),
        # Consecutive identical token should collapse with repeat_count=2
        CleanedEvent("e2", "2018-04-02", "f1", "p1", "EVENT_READ", 25 * NS_PER_SECOND),
        CleanedEvent("e3", "2018-04-02", "p1", "n1", "EVENT_SENDTO", 40 * NS_PER_SECOND),
        # Window width 300s -> anchor for p1 is 10s (EVENT_FORK dst); 350s starts window_k=1
        CleanedEvent("e4", "2018-04-02", "p1", "f1", "EVENT_WRITE", 350 * NS_PER_SECOND),
        # Self-loop on p2 produces out and in
        CleanedEvent("e5", "2018-04-02", "p2", "p2", "EVENT_SIGNAL", 100 * NS_PER_SECOND),
    ]
    parents = derive_parent_types(events, cat)
    assert parents == {"p1": "proc:bash"}

    units = build_behaviour_units(
        events,
        cat,
        day="2018-04-02",
        width_s=300,
        parent_types=parents,
    )
    by_id = {u.unit_id: u for u in units}
    u_p1_w0 = by_id["2018-04-02:p1:0"]
    assert u_p1_w0.parent_type == "proc:bash"
    assert len(u_p1_w0.items) == 3
    assert u_p1_w0.items[1].token == ("in", "EVENT_READ", "file:/etc/*.conf")
    assert u_p1_w0.items[1].repeat_count == 2
    assert u_p1_w0.items[1].event_ids == ("e1", "e2")
    assert u_p1_w0.total_raw_tokens == 4

    u_p1_w1 = by_id["2018-04-02:p1:1"]
    assert len(u_p1_w1.items) == 1
    assert u_p1_w1.items[0].event_ids == ("e4",)

    u_p2_w0 = by_id["2018-04-02:p2:0"]
    assert [it.token[0] for it in u_p2_w0.items] == ["in", "out"]

    assert format_action_token(u_p1_w0.items[1].token) == "in:EVENT_READ<-file:/etc/*.conf"


def test_deduplicate_sequences_clamps_deltas_preserving_gap_semantics() -> None:
    cat = _toy_catalog()
    # Two units with identical tokens and inter-token deltas > gap_s (60s) should merge.
    events_a = [
        CleanedEvent("a1", "2018-04-02", "f1", "p1", "EVENT_READ", 0),
        CleanedEvent("a2", "2018-04-02", "p1", "n1", "EVENT_SENDTO", 100 * NS_PER_SECOND),
    ]
    events_b = [
        CleanedEvent("b1", "2018-04-03", "f1", "p2", "EVENT_READ", 0),
        CleanedEvent("b2", "2018-04-03", "p2", "n1", "EVENT_SENDTO", 250 * NS_PER_SECOND),
    ]
    u_a = build_behaviour_units(events_a, cat, day="2018-04-02", width_s=300)
    u_b = build_behaviour_units(events_b, cat, day="2018-04-03", width_s=300)
    dedup = deduplicate_sequences([*u_a, *u_b], gap_s=60)
    assert len(dedup["proc:nginx"]) == 1
    seq = dedup["proc:nginx"][0]
    assert seq.multiplicity == 2
    assert seq.day_counts == {"2018-04-02": 1, "2018-04-03": 1}
    assert seq.rel_timestamps_ns == (0, 60 * NS_PER_SECOND + 1)


def test_invalid_window_or_gap_rejected() -> None:
    cat = _toy_catalog()
    with pytest.raises(ValueError, match="positive"):
        build_behaviour_units([], cat, day="2018-04-02", width_s=0)
    with pytest.raises(ValueError, match="positive"):
        deduplicate_sequences([], gap_s=0)


def test_windows_on_real_cadets_fixture() -> None:
    fixture_dir = Path(__file__).resolve().parents[2] / "fixtures" / "cadets_e3_slice"
    if not (fixture_dir / "manifest.json").is_file():
        pytest.skip("Real CADETS_E3 slice fixture missing.")

    manifest = load_manifest(fixture_dir)
    schema = discover_schema(manifest)
    con = open_duckdb(memory_limit="1GB")
    try:
        register_dataset_views(con, fixture_dir, manifest, schema, days=["2018-04-06"])
        catalog = build_node_catalog(con, schema.os_family)
        events, stats = load_day_cleaned_events(con, fixture_dir, manifest, schema, "2018-04-06")
    finally:
        con.close()

    assert stats["raw_events"] == 20_000
    assert stats["dropped_null_timestamp"] == 0
    assert stats["dropped_null_endpoints"] == 0
    units = build_behaviour_units(events, catalog, day="2018-04-06", width_s=300)
    assert len(units) > 0
    assert all(u.total_raw_tokens >= 1 for u in units)
