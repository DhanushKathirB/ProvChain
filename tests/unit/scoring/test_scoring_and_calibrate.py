# TOY DATA — unit tests for rarity, novelty, reason records, and calibration (Sections 8.6-8.7).
"""Unit tests for provchain.scoring (Phase 3d)."""

from __future__ import annotations

import pytest

from provchain.config import ScoringConfig
from provchain.data.windows import (
    NS_PER_SECOND,
    CleanedEvent,
    NodeCatalog,
    NodeInfo,
    build_behaviour_units,
)
from provchain.scoring.calibrate import calibrate_all_budgets, calibrate_threshold_for_budget
from provchain.scoring.novelty import score_day
from provchain.scoring.rarity import fit_rarity_model


def _toy_catalog() -> NodeCatalog:
    nodes = {
        "p_parent": NodeInfo("p_parent", "subject", "proc:bash", "bash"),
        "p1": NodeInfo("p1", "subject", "proc:nginx", "nginx"),
        "p_new": NodeInfo("p_new", "subject", "proc:weirdbin", "weirdbin"),
        "f1": NodeInfo("f1", "file", "file:/etc/cfg", "/etc/cfg"),
        "f2": NodeInfo("f2", "file", "file:TMP", "/tmp/drop"),
        "n1": NodeInfo("n1", "netflow", "net:80:public", "x:80"),
    }
    return NodeCatalog(os_family="linux", nodes=nodes)


def _train_units(cat: NodeCatalog, n_units: int = 25) -> list:
    events = []
    for i in range(n_units):
        pid = f"p_t_{i}"
        cat.nodes[pid] = NodeInfo(pid, "subject", "proc:nginx", "nginx")
        # Common token appears twice per unit; rare token appears once total
        events.append(
            CleanedEvent(
                f"r{i}_1", "2018-04-02", "f1", pid, "EVENT_READ", (i * 10 + 1) * NS_PER_SECOND
            )
        )
        events.append(
            CleanedEvent(
                f"r{i}_2", "2018-04-02", "f1", pid, "EVENT_READ", (i * 10 + 2) * NS_PER_SECOND
            )
        )
    events.append(
        CleanedEvent("rare_1", "2018-04-02", "p_t_0", "n1", "EVENT_SENDTO", 5 * NS_PER_SECOND)
    )
    return build_behaviour_units(events, cat, day="2018-04-02", width_s=300)


def test_rarity_monotonic_in_count_and_unseen_equals_one() -> None:
    cat = _toy_catalog()
    units = _train_units(cat, n_units=25)
    cfg = ScoringConfig(
        alpha=0.5,
        lambda_novelty=1.0,
        sparse_type_min_units=20,
        sparse_type_penalty=1.0,
        aggregation="max",
    )
    model = fit_rarity_model(units, cfg)

    tok_common = ("in", "EVENT_READ", "file:/etc/cfg")
    tok_rare = ("out", "EVENT_SENDTO", "net:80:public")
    tok_unseen = ("out", "EVENT_WRITE", "file:TMP")

    r_common = model.score_token("proc:nginx", tok_common)
    r_rare = model.score_token("proc:nginx", tok_rare)
    r_unseen = model.score_token("proc:nginx", tok_unseen)

    assert r_common.backoff_source == "self"
    assert 0.0 <= r_common.rarity < r_rare.rarity < r_unseen.rarity == 1.0
    assert r_unseen.penalty == 0.0


def test_sparse_type_backs_off_to_parent_then_global_with_penalty() -> None:
    cat = _toy_catalog()
    units = _train_units(cat, n_units=25)
    cfg = ScoringConfig(
        alpha=0.5,
        lambda_novelty=1.0,
        sparse_type_min_units=20,
        sparse_type_penalty=1.0,
        aggregation="max",
    )
    model = fit_rarity_model(units, cfg)

    tok_common = ("in", "EVENT_READ", "file:/etc/cfg")
    res_parent = model.score_token("proc:weirdbin", tok_common, parent_type="proc:nginx")
    assert res_parent.unseen_or_sparse is True
    assert res_parent.backoff_source == "parent"
    assert res_parent.penalty == 1.0

    res_global = model.score_token("proc:weirdbin", tok_common, parent_type="proc:ghost")
    assert res_global.unseen_or_sparse is True
    assert res_global.backoff_source == "global"
    assert res_global.penalty == 1.0


def test_novelty_scoring_and_complete_reason_records() -> None:
    cat = _toy_catalog()
    train_units = _train_units(cat, n_units=25)
    cfg = ScoringConfig(
        alpha=0.5,
        lambda_novelty=1.0,
        sparse_type_min_units=20,
        sparse_type_penalty=1.0,
        aggregation="max",
    )
    model = fit_rarity_model(train_units, cfg)

    test_events = [
        CleanedEvent("e_cov", "2018-04-06", "f1", "p1", "EVENT_READ", 1 * NS_PER_SECOND),
        CleanedEvent("e_unc", "2018-04-06", "p1", "f2", "EVENT_WRITE", 2 * NS_PER_SECOND),
        CleanedEvent("e_new", "2018-04-06", "p_new", "f2", "EVENT_WRITE", 3 * NS_PER_SECOND),
    ]
    test_units = build_behaviour_units(test_events, cat, day="2018-04-06", width_s=300)
    covered = {"e_cov": ("A:proc_nginx:abc123",)}

    res = score_day("2018-04-06", test_events, test_units, cat, model, covered, cfg)
    assert res.reason_completeness == 1.0
    assert res.event_scores["e_cov"].reason_code == "covered_by_motif"
    assert res.event_scores["e_cov"].novelty == 0
    assert res.event_scores["e_unc"].reason_code == "uncovered_action"
    assert res.event_scores["e_unc"].novelty == 1
    assert res.event_scores["e_unc"].score == pytest.approx(2.0)  # rho=1 + lambda*1
    assert res.event_scores["e_new"].reason_code == "unseen_or_sparse_type"
    assert res.event_scores["e_new"].score == pytest.approx(3.0)  # rho=1 + nu=1 + penalty=1

    rarity_only = score_day(
        "2018-04-06", test_events, test_units, cat, model, covered, cfg, mode="rarity_only"
    )
    assert rarity_only.event_scores["e_unc"].score == pytest.approx(1.0)


def test_calibrate_returns_smallest_threshold_meeting_budget() -> None:
    scores_by_day = {
        "d1": [0.1, 0.5, 0.8, 1.0, 1.5],
        "d2": [0.2, 0.5, 0.9, 1.2, 2.0],
    }
    # Budget 2/day -> total allowed = 4 items.
    # Candidates >= 1.0: [1.0, 1.5, 1.2, 2.0] = 4 items (<=4); >= 0.9 -> 5 items (>4).
    t2 = calibrate_threshold_for_budget(scores_by_day, budget=2)
    assert t2.threshold == 1.0
    assert t2.total_flagged == 4
    assert t2.mean_flagged_per_day == 2.0
    assert t2.strict_sentinel_used is False

    # Tie at maximum exceeding budget triggers strict sentinel above max.
    tied = {"d1": [2.0, 2.0, 2.0]}
    t1 = calibrate_threshold_for_budget(tied, budget=1)
    assert t1.strict_sentinel_used is True
    assert t1.threshold > 2.0
    assert t1.total_flagged == 0

    cal = calibrate_all_budgets(scores_by_day, scores_by_day, [1, 2, 5], default_budget=2)
    assert cal.source == "val_days"
    assert cal.node_thresholds[2].threshold == 1.0
