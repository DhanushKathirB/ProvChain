"""Time-constrained closed PrefixSpan miner for Tier A sequence motifs (Section 8.3).

Mines frequent closed subsequence motifs per process type ``T`` on benign
training units only. Consecutive matched tokens must satisfy
``0 <= ts_next - ts_prev <= gap_s * 1e9``.

No external mining library is used; the algorithm is implemented directly over
integer-encoded action tokens with exact projected databases.
"""

from __future__ import annotations

import hashlib
import logging
import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from provchain.config import MotifsConfig
from provchain.data.windows import (
    NS_PER_SECOND,
    ActionToken,
    BehaviourUnit,
    DeduplicatedSequence,
    deduplicate_sequences,
    format_action_token,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SequenceMotif:
    """One retained Tier A sequence motif."""

    motif_id: str
    process_type: str
    tier: str
    tokens: tuple[ActionToken, ...]
    support_abs: int
    support_frac: float
    n_days: int
    day_counts: dict[str, int]
    example_unit_ids: tuple[str, ...]
    stability_rule: str

    def render(self) -> str:
        """Human-readable representation for the motif catalogue and narratives."""
        body = " -> ".join(format_action_token(tok) for tok in self.tokens)
        return f"{self.process_type}: {body}"


@dataclass(frozen=True)
class TierAMiningResult:
    """Output and diagnostics from Tier A PrefixSpan mining."""

    motifs_by_type: dict[str, list[SequenceMotif]]
    stability_rule_used: str
    patterns_truncated_by_type: dict[str, int]
    total_patterns_truncated: int
    total_motifs: int


def make_tier_a_motif_id(process_type: str, tokens: tuple[ActionToken, ...]) -> str:
    """Generate a deterministic stable motif identifier for a Tier A pattern."""
    payload = f"A|{process_type}|" + "|".join(f"{d}:{op}:{peer}" for d, op, peer in tokens)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    safe_type = process_type.replace(":", "_")
    return f"A:{safe_type}:{digest}"


def is_subsequence(small: tuple[int, ...], large: tuple[int, ...]) -> bool:
    """Return True if ``small`` is an order-preserving subsequence of ``large``."""
    it = iter(large)
    return all(tok in it for tok in small)


def _prune_dominated_positions(matches: list[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    """Drop position entries dominated by an earlier position at the identical timestamp.

    If ``pos_a < pos_b`` and ``ts_a == ts_b``, then ``(pos_a, ts_a)`` can match every
    future extension that ``(pos_b, ts_b)`` can match (strictly more suffix positions
    and identical gap window).
    """
    if len(matches) <= 1:
        return tuple(matches)
    seen_ts: set[int] = set()
    kept: list[tuple[int, int]] = []
    for pos, ts in sorted(matches):
        if ts not in seen_ts:
            seen_ts.add(ts)
            kept.append((pos, ts))
    return tuple(kept)


def _compute_fold_bounds(
    sequences: Sequence[DeduplicatedSequence],
    num_folds: int,
) -> tuple[int, int] | None:
    """Return ``(min_ts_ns, max_ts_ns)`` across all unit timestamps for single-day folding."""
    all_ts = [ts for seq in sequences for _, ts in seq.unit_timestamps_ns]
    if not all_ts:
        return None
    return min(all_ts), max(all_ts)


def _stability_count(
    seq_ids: Sequence[int],
    seqs: Sequence[DeduplicatedSequence],
    *,
    single_day_mode: bool,
    fold_bounds: tuple[int, int] | None,
    num_folds: int,
) -> tuple[int, dict[str, int]]:
    """Count distinct supporting training days (or contiguous time folds for 1-day training)."""
    day_counts: dict[str, int] = {}
    for sid in seq_ids:
        for day, cnt in seqs[sid].day_counts.items():
            day_counts[day] = day_counts.get(day, 0) + cnt

    if not single_day_mode:
        return len(day_counts), dict(sorted(day_counts.items()))

    if fold_bounds is None:
        return 0, dict(sorted(day_counts.items()))
    min_ts, max_ts = fold_bounds
    span = max_ts - min_ts
    if span <= 0:
        # All units share an identical timestamp; cannot span >=2 distinct time folds.
        return 1, dict(sorted(day_counts.items()))

    folds: set[int] = set()
    for sid in seq_ids:
        for _, ts in seqs[sid].unit_timestamps_ns:
            fold_idx = min(((ts - min_ts) * num_folds) // span, num_folds - 1)
            folds.add(fold_idx)
    return len(folds), dict(sorted(day_counts.items()))


def _filter_closed_patterns(
    patterns: dict[tuple[int, ...], tuple[int, int, dict[str, int], tuple[str, ...]]],
) -> dict[tuple[int, ...], tuple[int, int, dict[str, int], tuple[str, ...]]]:
    """Drop pattern ``P`` if any proper super-pattern ``Q`` has equal support."""
    by_support: dict[int, list[tuple[int, ...]]] = defaultdict(list)
    for pat, (sup, _, _, _) in patterns.items():
        by_support[sup].append(pat)

    closed: dict[tuple[int, ...], tuple[int, int, dict[str, int], tuple[str, ...]]] = {}
    for pat, meta in patterns.items():
        sup = meta[0]
        has_equal_sup_super = any(
            len(other) > len(pat) and is_subsequence(pat, other) for other in by_support[sup]
        )
        if not has_equal_sup_super:
            closed[pat] = meta
    return closed


def mine_prefixspan_for_type(
    process_type: str,
    sequences: Sequence[DeduplicatedSequence],
    *,
    min_support_frac: float,
    min_support_abs: int,
    max_len: int,
    gap_s: int,
    min_days: int = 2,
    closed_only: bool = True,
    max_patterns: int = 5000,
    single_day_mode: bool = False,
    global_fold_bounds: tuple[int, int] | None = None,
) -> tuple[list[SequenceMotif], int]:
    """Run exact time-constrained PrefixSpan for one process type ``T``.

    Args:
        process_type: Process label ``T``.
        sequences: Deduplicated benign training sequences for ``T``.
        min_support_frac: Minimum weighted fraction of units of ``T``.
        min_support_abs: Minimum absolute weighted unit count.
        max_len: Maximum motif length.
        gap_s: Maximum allowed time gap between consecutive matched tokens (seconds).
        min_days: Minimum distinct training days (or folds in single-day mode).
        closed_only: Drop patterns with an equal-support super-pattern.
        max_patterns: Maximum retained patterns per process type (logs truncation).
        single_day_mode: True when training contains only one UTC day.
        global_fold_bounds: ``(min_ts_ns, max_ts_ns)`` across the single training day.

    Returns:
        Tuple of ``(retained SequenceMotif list, truncated pattern count)``.

    Complexity:
        Exponential in ``max_len`` worst case, pruned by anti-monotonic support threshold,
        1-token pre-filtering, and ``gap_s`` window reachability.
    """
    if not sequences or max_len <= 0:
        return [], 0

    total_units = sum(seq.multiplicity for seq in sequences)
    min_sup = max(min_support_abs, math.ceil(min_support_frac * total_units))
    if total_units < min_sup:
        return [], 0

    gap_ns = gap_s * NS_PER_SECOND
    stability_rule = "single_day_time_folds" if single_day_mode else "distinct_days"
    num_folds = max(2, min_days)
    fold_bounds = global_fold_bounds if single_day_mode else None

    # Integer-encode tokens deterministically to keep recursive projections fast.
    all_tokens = sorted({tok for seq in sequences for tok in seq.tokens})
    tok_to_id = {tok: idx for idx, tok in enumerate(all_tokens)}
    id_to_tok = tuple(all_tokens)

    # Pre-filter tokens whose global unit support is below min_sup.
    tok_support: dict[int, int] = defaultdict(int)
    encoded_seqs: list[tuple[tuple[int, ...], tuple[int, ...]]] = []
    for seq in sequences:
        enc = tuple(tok_to_id[tok] for tok in seq.tokens)
        encoded_seqs.append((enc, seq.rel_timestamps_ns))
        for tid in set(enc):
            tok_support[tid] += seq.multiplicity

    frequent_tokens = sorted(tid for tid, sup in tok_support.items() if sup >= min_sup)
    if not frequent_tokens:
        return [], 0

    # Store per-sequence positions grouped by frequent token ID for O(occurrences) lookup.
    seq_tok_positions: list[dict[int, list[tuple[int, int]]]] = []
    freq_set = set(frequent_tokens)
    for enc, rel_ts in encoded_seqs:
        pos_map: dict[int, list[tuple[int, int]]] = defaultdict(list)
        for pos, tid in enumerate(enc):
            if tid in freq_set:
                pos_map[tid].append((pos, rel_ts[pos]))
        seq_tok_positions.append(pos_map)

    collected: dict[tuple[int, ...], tuple[int, int, dict[str, int], tuple[str, ...]]] = {}

    def _recurse(
        prefix: tuple[int, ...], projected: list[tuple[int, tuple[tuple[int, int], ...]]]
    ) -> None:
        sup = sum(sequences[sid].multiplicity for sid, _ in projected)
        if sup < min_sup:
            return

        if prefix:
            seq_ids = [sid for sid, _ in projected]
            n_days, day_counts = _stability_count(
                seq_ids,
                sequences,
                single_day_mode=single_day_mode,
                fold_bounds=fold_bounds,
                num_folds=num_folds,
            )
            if n_days >= min_days:
                examples: list[str] = []
                for sid in seq_ids:
                    for ex in sequences[sid].example_unit_ids:
                        if ex not in examples:
                            examples.append(ex)
                            if len(examples) >= 5:
                                break
                    if len(examples) >= 5:
                        break
                collected[prefix] = (sup, n_days, day_counts, tuple(sorted(examples)[:5]))

        if len(prefix) >= max_len:
            return

        # Group candidate next tokens reachable within gap_ns from any entry in projected.
        next_proj: dict[int, list[tuple[int, tuple[tuple[int, int], ...]]]] = defaultdict(list)
        next_sup: dict[int, int] = defaultdict(int)

        for sid, active in projected:
            pos_map = seq_tok_positions[sid]
            min_active_pos = active[0][0]
            min_active_ts = active[0][1]
            max_active_ts = active[-1][1]
            ts_upper = max_active_ts + gap_ns

            for tid, occs in pos_map.items():
                matched: list[tuple[int, int]] = []
                for pos, ts in occs:
                    if pos <= min_active_pos or ts < min_active_ts:
                        continue
                    if ts > ts_upper:
                        break
                    # Exact check: there exists an earlier active (p_prev, t_prev) within gap_ns.
                    for p_prev, t_prev in active:
                        if p_prev >= pos:
                            break
                        if t_prev <= ts <= t_prev + gap_ns:
                            matched.append((pos, ts))
                            break
                if matched:
                    pruned = _prune_dominated_positions(matched)
                    next_proj[tid].append((sid, pruned))
                    next_sup[tid] += sequences[sid].multiplicity

        for tid in sorted(next_proj):
            if next_sup[tid] >= min_sup:
                _recurse((*prefix, tid), next_proj[tid])

    for tid in frequent_tokens:
        init_proj: list[tuple[int, tuple[tuple[int, int], ...]]] = []
        for sid, pos_map in enumerate(seq_tok_positions):
            occs = pos_map.get(tid)
            if occs:
                init_proj.append((sid, _prune_dominated_positions(occs)))
        _recurse((tid,), init_proj)

    if closed_only:
        collected = _filter_closed_patterns(collected)

    ranked = sorted(
        collected.items(),
        key=lambda item: (-item[1][0], -len(item[0]), tuple(id_to_tok[t] for t in item[0])),
    )
    truncated = max(0, len(ranked) - max_patterns)
    if truncated > 0:
        logger.warning(
            "Tier A pattern cap reached for type=%s: kept=%d truncated=%d",
            process_type,
            max_patterns,
            truncated,
        )
        ranked = ranked[:max_patterns]

    motifs: list[SequenceMotif] = []
    for enc_pat, (sup, n_days, day_counts, examples) in ranked:
        tokens = tuple(id_to_tok[t] for t in enc_pat)
        motifs.append(
            SequenceMotif(
                motif_id=make_tier_a_motif_id(process_type, tokens),
                process_type=process_type,
                tier="A",
                tokens=tokens,
                support_abs=sup,
                support_frac=sup / total_units,
                n_days=n_days,
                day_counts=day_counts,
                example_unit_ids=examples,
                stability_rule=stability_rule,
            )
        )
    return motifs, truncated


def mine_tier_a_motifs(
    training_units: Sequence[BehaviourUnit],
    cfg: MotifsConfig,
) -> TierAMiningResult:
    """Mine Tier A closed time-constrained sequence motifs across all training types.

    Args:
        training_units: Behaviour units from benign **training** days only.
        cfg: Validated motif configuration section from ``configs/default.yaml``.

    Returns:
        :class:`TierAMiningResult` containing motifs per type and truncation counts.

    Complexity:
        Sum over process types ``T`` of :func:`mine_prefixspan_for_type`.
    """
    distinct_days = sorted({u.day for u in training_units})
    single_day_mode = len(distinct_days) == 1
    stability_rule = "single_day_time_folds" if single_day_mode else "distinct_days"

    dedup_by_type = deduplicate_sequences(training_units, gap_s=cfg.gap_s)
    fold_bounds: tuple[int, int] | None = None
    if single_day_mode:
        all_seqs = [s for group in dedup_by_type.values() for s in group]
        fold_bounds = _compute_fold_bounds(all_seqs, max(2, cfg.min_days))

    motifs_by_type: dict[str, list[SequenceMotif]] = {}
    truncated_by_type: dict[str, int] = {}
    total_truncated = 0
    total_motifs = 0

    for ptype in sorted(dedup_by_type):
        motifs, truncated = mine_prefixspan_for_type(
            ptype,
            dedup_by_type[ptype],
            min_support_frac=cfg.min_support_frac,
            min_support_abs=cfg.min_support_abs,
            max_len=cfg.max_len_seq,
            gap_s=cfg.gap_s,
            min_days=cfg.min_days,
            closed_only=cfg.closed_only,
            max_patterns=cfg.max_patterns_per_type,
            single_day_mode=single_day_mode,
            global_fold_bounds=fold_bounds,
        )
        if motifs:
            motifs_by_type[ptype] = motifs
            total_motifs += len(motifs)
        if truncated > 0:
            truncated_by_type[ptype] = truncated
            total_truncated += truncated

    logger.info(
        "Tier A mining complete: types=%d motifs=%d truncated=%d stability_rule=%s",
        len(motifs_by_type),
        total_motifs,
        total_truncated,
        stability_rule,
    )
    return TierAMiningResult(
        motifs_by_type=motifs_by_type,
        stability_rule_used=stability_rule,
        patterns_truncated_by_type=truncated_by_type,
        total_patterns_truncated=total_truncated,
        total_motifs=total_motifs,
    )


def _find_covered_positions(
    unit_tokens: tuple[ActionToken, ...],
    unit_ts_ns: tuple[int, ...],
    pattern: tuple[ActionToken, ...],
    gap_ns: int,
) -> set[int]:
    """Return every sequence index participating in at least one valid match of ``pattern``.

    Uses forward reachability DP followed by backward reachability DP so even
    long units run in ``O(L * m * gap_window)`` without exponential backtracking.
    """
    n = len(unit_tokens)
    m = len(pattern)
    if m == 0 or n < m:
        return set()

    # forward[k] = set of indices i matching pattern[k] reachable from pattern[0..k-1].
    forward: list[list[int]] = [[] for _ in range(m)]
    for i, tok in enumerate(unit_tokens):
        if tok == pattern[0]:
            forward[0].append(i)
    if not forward[0]:
        return set()

    for k in range(1, m):
        prev_list = forward[k - 1]
        if not prev_list:
            return set()
        target = pattern[k]
        for j in range(prev_list[0] + 1, n):
            if unit_tokens[j] != target:
                continue
            ts_j = unit_ts_ns[j]
            for i in prev_list:
                if i >= j:
                    break
                if unit_ts_ns[i] <= ts_j <= unit_ts_ns[i] + gap_ns:
                    forward[k].append(j)
                    break
        if not forward[k]:
            return set()

    # Backward pass retains only positions that can actually reach pattern[m - 1].
    backward: list[set[int]] = [set() for _ in range(m)]
    backward[m - 1] = set(forward[m - 1])
    for k in range(m - 2, -1, -1):
        next_set = backward[k + 1]
        for i in forward[k]:
            ts_i = unit_ts_ns[i]
            if any(i < j and ts_i <= unit_ts_ns[j] <= ts_i + gap_ns for j in next_set):
                backward[k].add(i)

    covered: set[int] = set()
    for level in backward:
        covered.update(level)
    return covered


def find_tier_a_covered_events(
    unit: BehaviourUnit,
    motifs_for_type: Sequence[SequenceMotif],
    *,
    gap_s: int,
) -> dict[str, tuple[str, ...]]:
    """Map every event ID in ``unit`` covered by a retained Tier A motif to covering motif IDs.

    Args:
        unit: Behaviour unit being scored.
        motifs_for_type: Retained Tier A motifs for ``unit.process_type``.
        gap_s: Consecutive matched-token gap threshold in seconds.

    Returns:
        Dictionary ``event_id -> sorted tuple of covering motif IDs``.

    Complexity:
        O(M * L^2) worst case per unit, typically fast after token-set pre-filtering.
    """
    if not unit.items or not motifs_for_type:
        return {}

    unit_tokens = tuple(item.token for item in unit.items)
    unit_ts = tuple(item.ts_ns for item in unit.items)
    tok_set = set(unit_tokens)
    gap_ns = gap_s * NS_PER_SECOND

    covering_by_eid: dict[str, set[str]] = defaultdict(set)
    for motif in motifs_for_type:
        if not all(tok in tok_set for tok in motif.tokens):
            continue
        positions = _find_covered_positions(unit_tokens, unit_ts, motif.tokens, gap_ns)
        for pos in positions:
            for eid in unit.items[pos].event_ids:
                covering_by_eid[eid].add(motif.motif_id)

    return {eid: tuple(sorted(mids)) for eid, mids in covering_by_eid.items()}
