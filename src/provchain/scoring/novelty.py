"""Context-novelty deviation scoring and full H3 reason records (Section 8.6, Phase 3d).

Combines token rarity ``rho(e)``, motif-coverage context novelty ``nu(e)``, and
sparse-type backoff penalty into ``S(e) = rho(e) + lambda_novelty * nu(e) + penalty``.
Every scored event produces a complete reason record naming either covering motif
ID(s), ``uncovered_action``, or ``unseen_or_sparse_type``.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

from provchain.config import ScoringConfig
from provchain.data.windows import (
    BehaviourUnit,
    CleanedEvent,
    NodeCatalog,
    format_action_token,
)
from provchain.scoring.rarity import RarityModel

ReasonCode = Literal["covered_by_motif", "uncovered_action", "unseen_or_sparse_type"]


@dataclass(frozen=True)
class EventScoreRecord:
    """Complete score and H3 explainability reason record for one event."""

    event_id: str
    day: str
    timestamp_rec: int
    src_node: str
    dst_node: str
    operation: str
    process_id: str
    process_type: str
    token_rendered: str
    rarity: float
    novelty: int
    penalty: float
    score: float
    backoff_source: str
    token_count: int
    model_total_tokens: int
    covering_motif_ids: tuple[str, ...]
    reason_code: ReasonCode

    def is_reason_complete(self) -> bool:
        """Verify H3 completeness: valid reason code and motif IDs when covered."""
        if self.reason_code == "covered_by_motif":
            return len(self.covering_motif_ids) > 0
        return self.reason_code in ("uncovered_action", "unseen_or_sparse_type")

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["covering_motif_ids"] = list(self.covering_motif_ids)
        return payload


@dataclass(frozen=True)
class DayScoringResult:
    """Scored events, units, nodes, and edges for a single UTC day."""

    day: str
    event_scores: dict[str, EventScoreRecord]
    unit_scores: dict[str, float]
    node_scores: dict[str, float]
    edge_scores: dict[str, float]
    node_primary_reason: dict[str, str]
    reason_completeness: float


def _aggregate_scores(
    values: Sequence[float],
    aggregation: Literal["max", "top_k_mean"],
    *,
    top_k: int = 3,
) -> float:
    if not values:
        return 0.0
    if aggregation == "max":
        return max(values)
    top = sorted(values, reverse=True)[:top_k]
    return sum(top) / len(top)


def score_day(
    day: str,
    events: Sequence[CleanedEvent],
    units: Sequence[BehaviourUnit],
    catalog: NodeCatalog,
    rarity_model: RarityModel,
    covered_event_motifs: dict[str, tuple[str, ...]],
    cfg: ScoringConfig,
    *,
    mode: Literal["full", "rarity_only", "novelty_only"] = "full",
) -> DayScoringResult:
    """Score every event, behaviour unit, node, and edge in one UTC day.

    Args:
        day: UTC day label ``YYYY-MM-DD``.
        events: Cleaned events of the day.
        units: Behaviour units built from those events.
        catalog: Node abstraction catalog.
        rarity_model: Rarity model trained on benign training days only.
        covered_event_motifs: Mapping ``event_id -> tuple of covering motif IDs``
            from Tier A and/or Tier B retained motifs.
        cfg: Validated scoring configuration.
        mode: Scoring mode (``full`` default; ``rarity_only`` and ``novelty_only``
            support Section 8.11 ablations using identical code paths).

    Returns:
        :class:`DayScoringResult` with 100% reason-record coverage.

    Complexity:
        O(E + U) time and memory in day events E and units U.
    """
    ev_by_id = {ev.event_id: ev for ev in events}

    event_scores: dict[str, EventScoreRecord] = {}
    unit_scores: dict[str, float] = {}
    node_incident_scores: dict[str, list[float]] = defaultdict(list)
    node_best_event: dict[str, tuple[float, str]] = {}

    for unit in sorted(units, key=lambda u: u.unit_id):
        u_ev_scores: list[float] = []
        for item in unit.items:
            lookup = rarity_model.score_token(
                unit.process_type,
                item.token,
                parent_type=unit.parent_type,
            )
            tok_str = format_action_token(item.token)
            for eid in item.event_ids:
                ev = ev_by_id.get(eid)
                if ev is None:
                    continue
                covering = covered_event_motifs.get(eid, ())
                novelty = 0 if covering else 1

                if mode == "rarity_only":
                    score = lookup.rarity + lookup.penalty
                elif mode == "novelty_only":
                    score = cfg.lambda_novelty * float(novelty) + lookup.penalty
                else:
                    score = lookup.rarity + cfg.lambda_novelty * float(novelty) + lookup.penalty

                if lookup.unseen_or_sparse:
                    reason_code: ReasonCode = "unseen_or_sparse_type"
                elif novelty == 1:
                    reason_code = "uncovered_action"
                else:
                    reason_code = "covered_by_motif"

                rec = EventScoreRecord(
                    event_id=eid,
                    day=day,
                    timestamp_rec=ev.timestamp_rec,
                    src_node=ev.src_node,
                    dst_node=ev.dst_node,
                    operation=ev.operation,
                    process_id=unit.process_id,
                    process_type=unit.process_type,
                    token_rendered=tok_str,
                    rarity=lookup.rarity,
                    novelty=novelty,
                    penalty=lookup.penalty,
                    score=score,
                    backoff_source=lookup.backoff_source,
                    token_count=lookup.token_count,
                    model_total_tokens=lookup.model_total_tokens,
                    covering_motif_ids=covering,
                    reason_code=reason_code,
                )
                u_ev_scores.append(score)

                existing = event_scores.get(eid)
                if existing is None or (
                    rec.score > existing.score
                    or (rec.score == existing.score and rec.process_id < existing.process_id)
                ):
                    event_scores[eid] = rec

        unit_score = _aggregate_scores(u_ev_scores, cfg.aggregation)
        unit_scores[unit.unit_id] = unit_score
        node_incident_scores[unit.process_id].append(unit_score)
        prev_best = node_best_event.get(unit.process_id)
        # Track process-level unit score anchor for primary reason reporting.
        if prev_best is None or unit_score > prev_best[0]:
            best_rec = max(
                (event_scores[eid] for eid in unit.event_ids if eid in event_scores),
                key=lambda r: (r.score, r.event_id),
                default=None,
            )
            if best_rec is not None:
                node_best_event[unit.process_id] = (unit_score, best_rec.event_id)

    # Ensure even non-process-incident events (rare/orphan) receive a reason record.
    for ev in events:
        if ev.event_id not in event_scores:
            s_info = catalog.get(ev.src_node)
            d_info = catalog.get(ev.dst_node)
            token: tuple[Literal["in", "out"], str, str] = ("out", ev.operation, d_info.label)
            lookup = rarity_model.score_token(s_info.label, token)
            covering = covered_event_motifs.get(ev.event_id, ())
            novelty = 0 if covering else 1
            if mode == "rarity_only":
                score = lookup.rarity + lookup.penalty
            elif mode == "novelty_only":
                score = cfg.lambda_novelty * float(novelty) + lookup.penalty
            else:
                score = lookup.rarity + cfg.lambda_novelty * float(novelty) + lookup.penalty
            reason_code = (
                "unseen_or_sparse_type"
                if lookup.unseen_or_sparse
                else ("uncovered_action" if novelty == 1 else "covered_by_motif")
            )
            event_scores[ev.event_id] = EventScoreRecord(
                event_id=ev.event_id,
                day=day,
                timestamp_rec=ev.timestamp_rec,
                src_node=ev.src_node,
                dst_node=ev.dst_node,
                operation=ev.operation,
                process_id=ev.src_node,
                process_type=s_info.label,
                token_rendered=format_action_token(token),
                rarity=lookup.rarity,
                novelty=novelty,
                penalty=lookup.penalty,
                score=score,
                backoff_source=lookup.backoff_source,
                token_count=lookup.token_count,
                model_total_tokens=lookup.model_total_tokens,
                covering_motif_ids=covering,
                reason_code=reason_code,
            )

    edge_scores: dict[str, float] = {}
    for eid, rec in event_scores.items():
        edge_scores[eid] = rec.score
        for nid in (rec.src_node, rec.dst_node):
            node_incident_scores[nid].append(rec.score)
            prev = node_best_event.get(nid)
            if prev is None or (rec.score > prev[0] or (rec.score == prev[0] and eid < prev[1])):
                node_best_event[nid] = (rec.score, eid)

    node_scores = {
        nid: _aggregate_scores(vals, cfg.aggregation)
        for nid, vals in sorted(node_incident_scores.items())
    }
    node_primary_reason: dict[str, str] = {
        nid: str(event_scores[eid].reason_code) for nid, (_, eid) in sorted(node_best_event.items())
    }

    complete_count = sum(1 for rec in event_scores.values() if rec.is_reason_complete())
    completeness = (complete_count / len(event_scores)) if event_scores else 1.0

    return DayScoringResult(
        day=day,
        event_scores=event_scores,
        unit_scores=unit_scores,
        node_scores=node_scores,
        edge_scores=edge_scores,
        node_primary_reason=node_primary_reason,
        reason_completeness=completeness,
    )
