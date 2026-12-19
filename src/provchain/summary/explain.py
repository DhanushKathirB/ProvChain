"""Deterministic, template-based causal-chain explanations (Section 8.10, Phase 3f).

Generates strictly factual, time-ordered narratives with zero LLM text and no
invented facts. Every alert edge or node traces back to its exact reason record:
covering motif ID(s) with benign support, ``uncovered_action``, or
``unseen_or_sparse_type`` with backoff source and rarity value.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from provchain.data.windows import NS_PER_SECOND, CleanedEvent, NodeCatalog
from provchain.mining.catalogue import CatalogueEntry
from provchain.scoring.novelty import DayScoringResult, EventScoreRecord
from provchain.summary.compress import ChainSummary


@dataclass(frozen=True)
class NarrativeStep:
    """One time-ordered factual narrative sentence backed by an event reason record."""

    timestamp_ns: int
    timestamp_iso: str
    event_id: str
    src_node: str
    dst_node: str
    operation: str
    score: float
    rarity: float
    novelty: int
    reason_code: str
    covering_motif_ids: tuple[str, ...]
    nearest_motif_id: str | None
    sentence: str

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["covering_motif_ids"] = list(self.covering_motif_ids)
        return payload


@dataclass(frozen=True)
class ChainNarrative:
    """Complete deterministic narrative for one summarised causal chain."""

    chain_id: str
    day: str
    header: str
    steps: tuple[NarrativeStep, ...]
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "chain_id": self.chain_id,
            "day": self.day,
            "header": self.header,
            "steps": [s.to_dict() for s in self.steps],
            "text": self.text,
        }


def _format_ts_iso(ts_ns: int) -> str:
    sec, rem = divmod(ts_ns, NS_PER_SECOND)
    dt = datetime.fromtimestamp(sec, tz=UTC)
    return f"{dt.strftime('%Y-%m-%dT%H:%M:%S')}.{rem // 1_000_000:03d}Z"


def _find_nearest_motif(
    process_type: str,
    token_rendered: str,
    catalogue_by_type: Mapping[str, Sequence[CatalogueEntry]],
) -> tuple[str | None, int]:
    """Optional factual nearest-motif lookup: same-type motif sharing token prefix."""
    candidates = catalogue_by_type.get(process_type, ())
    best_id: str | None = None
    best_sup = -1
    for entry in candidates:
        if entry.tier != "A" or not entry.raw_pattern:
            continue
        first = entry.raw_pattern[0]
        if isinstance(first, dict):
            d = first.get("direction", "")
            op = first.get("operation", "")
            peer = first.get("peer", "")
            arrow = "<-" if d == "in" else "->"
            rendered_first = f"{d}:{op}{arrow}{peer}"
            if rendered_first == token_rendered and entry.support_abs > best_sup:
                best_id = entry.motif_id
                best_sup = entry.support_abs
    return best_id, best_sup


def _build_reason_clause(
    rec: EventScoreRecord,
    catalogue_by_id: Mapping[str, CatalogueEntry],
    catalogue_by_type: Mapping[str, Sequence[CatalogueEntry]],
) -> tuple[str, str | None]:
    if rec.reason_code == "unseen_or_sparse_type":
        return (
            f"process type {rec.process_type} was unseen or sparse in benign training "
            f"(backoff={rec.backoff_source}, penalty={rec.penalty:.2f}, "
            f"rarity={rec.rarity:.4f}, token_count={rec.token_count}/{rec.model_total_tokens})",
            None,
        )

    if rec.reason_code == "covered_by_motif":
        parts: list[str] = []
        for mid in rec.covering_motif_ids[:3]:
            entry = catalogue_by_id.get(mid)
            if entry is not None:
                parts.append(
                    f"{mid} (support={entry.support_abs}, "
                    f"frac={entry.support_frac:.4f}, days={entry.n_days})"
                )
            else:
                parts.append(mid)
        extra = ""
        if len(rec.covering_motif_ids) > 3:
            extra = f" (+{len(rec.covering_motif_ids) - 3} more)"
        return (
            f"covered by benign motif {', '.join(parts)}{extra} "
            f"(rarity={rec.rarity:.4f}, novelty={rec.novelty}, "
            f"token_count={rec.token_count}/{rec.model_total_tokens})",
            None,
        )

    nearest_id, nearest_sup = _find_nearest_motif(
        rec.process_type, rec.token_rendered, catalogue_by_type
    )
    nearest_clause = (
        f"; nearest same-type Tier A motif sharing first token: {nearest_id} "
        f"(support={nearest_sup})"
        if nearest_id is not None
        else ""
    )
    return (
        f"uncovered action (no retained benign motif covers this event; "
        f"novelty={rec.novelty}, rarity={rec.rarity:.4f}, "
        f"token_count={rec.token_count}/{rec.model_total_tokens}){nearest_clause}",
        nearest_id,
    )


def build_chain_narrative(
    summary: ChainSummary,
    day_events: Sequence[CleanedEvent],
    scoring: DayScoringResult,
    catalog: NodeCatalog,
    catalogue_entries: Sequence[CatalogueEntry] = (),
    *,
    max_steps: int = 50,
) -> ChainNarrative:
    """Build a deterministic, time-ordered factual narrative for one causal chain.

    Args:
        summary: Reversible :class:`ChainSummary`.
        day_events: Cleaned events of the day.
        scoring: Deviation scores and reason records for the day.
        catalog: Node abstraction catalog.
        catalogue_entries: Motif catalogue entries used to attach benign support counts.
        max_steps: Maximum representative event steps emitted (prioritising alert-incident
            events, ordered chronologically; truncation is stated explicitly in ``text``).

    Returns:
        :class:`ChainNarrative` with structured steps and rendered plain text.

    Complexity:
        O(E_c log E_c + M) in chain events E_c and catalogue entries M.
    """
    m = summary.metrics
    header = (
        f"Chain {summary.chain_id} (day={summary.day}, rank={summary.rank}, "
        f"score={summary.chain_score:.4f}): {m.alert_count} alert nodes, "
        f"{m.raw_edge_count} raw events -> {m.summary_edge_count} summary edges "
        f"(edge_ratio={m.edge_compression_ratio:.2f}x, "
        f"node_ratio={m.node_compression_ratio:.2f}x, "
        f"alert_retention={m.alert_retention * 100.0:.1f}%)."
    )

    cat_by_id = {entry.motif_id: entry for entry in catalogue_entries}
    cat_by_type: dict[str, list[CatalogueEntry]] = {}
    for entry in catalogue_entries:
        cat_by_type.setdefault(entry.process_type, []).append(entry)

    raw_eid_set = set(summary.raw_event_ids)
    alert_set = set(summary.alert_node_ids)
    chain_events = [ev for ev in day_events if ev.event_id in raw_eid_set]

    # Prioritise alert-incident high-score events if capping, then display in time order.
    def _priority(ev: CleanedEvent) -> tuple[int, float, int, str]:
        touches_alert = 1 if (ev.src_node in alert_set or ev.dst_node in alert_set) else 0
        sc = scoring.edge_scores.get(ev.event_id, 0.0)
        return (-touches_alert, -sc, ev.timestamp_rec, ev.event_id)

    truncated_count = max(0, len(chain_events) - max_steps)
    selected = sorted(chain_events, key=_priority)[:max_steps]
    selected.sort(key=lambda e: (e.timestamp_rec, e.event_id))

    steps: list[NarrativeStep] = []
    for ev in selected:
        rec = scoring.event_scores.get(ev.event_id)
        if rec is None:
            continue
        src_info = catalog.get(ev.src_node)
        dst_info = catalog.get(ev.dst_node)
        ts_iso = _format_ts_iso(ev.timestamp_rec)
        reason_clause, nearest_id = _build_reason_clause(rec, cat_by_id, cat_by_type)
        sentence = (
            f"[{ts_iso}] {src_info.label} ({src_info.display_name}) "
            f"--{ev.operation}--> {dst_info.label} ({dst_info.display_name}) "
            f"[score={rec.score:.4f}]: {reason_clause}."
        )
        steps.append(
            NarrativeStep(
                timestamp_ns=ev.timestamp_rec,
                timestamp_iso=ts_iso,
                event_id=ev.event_id,
                src_node=ev.src_node,
                dst_node=ev.dst_node,
                operation=ev.operation,
                score=rec.score,
                rarity=rec.rarity,
                novelty=rec.novelty,
                reason_code=rec.reason_code,
                covering_motif_ids=rec.covering_motif_ids,
                nearest_motif_id=nearest_id,
                sentence=sentence,
            )
        )

    lines = [header, *(f"- {s.sentence}" for s in steps)]
    if truncated_count > 0:
        lines.append(
            f"- ({truncated_count} additional lower-priority chain events omitted; "
            "all raw event IDs remain available in the chain expansion map.)"
        )

    return ChainNarrative(
        chain_id=summary.chain_id,
        day=summary.day,
        header=header,
        steps=tuple(steps),
        text="\n".join(lines),
    )
