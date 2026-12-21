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
    """Drop pattern ``P`` if any proper super-pattern ``Q`` has equal support.

    Uses integer token-set bitmasks to reject non-subsequences in O(1) before
    running the exact order-preserving subsequence check.
    """
    by_support: dict[int, list[tuple[tuple[int, ...], int, int]]] = defaultdict(list)
    for pat, (sup, _, _, _) in patterns.items():
        mask = 0
        for tok in pat:
            mask |= 1 << tok
        by_support[sup].append((pat, len(pat), mask))

    closed: dict[tuple[int, ...], tuple[int, int, dict[str, int], tuple[str, ...]]] = {}
    for _sup, group in by_support.items():
        group.sort(key=lambda item: item[1])
        n = len(group)
        for i in range(n):
            pat, pat_len, pat_mask = group[i]
            dominated = False
            for j in range(n - 1, i, -1):
                other, other_len, other_mask = group[j]
                if other_len <= pat_len:
                    break
                if (pat_mask & other_mask) != pat_mask:
                    continue
                if is_subsequence(pat, other):
                    dominated = True
                    break
            if not dominated:
                closed[pat] = patterns[pat]
    return closed


def _collect_examples(
    seq_ids: Sequence[int],
    sequences: Sequence[DeduplicatedSequence],
    *,
    limit: int = 5,
) -> tuple[str, ...]:
    examples: list[str] = []
    seen: set[str] = set()
    for sid in seq_ids:
        for ex in sequences[sid].example_unit_ids:
            if ex not in seen:
                seen.add(ex)
                examples.append(ex)
                if len(examples) >= limit:
                    return tuple(sorted(examples)[:limit])
    return tuple(sorted(examples)[:limit])


def _project_next(
    projected: Sequence[tuple[int, tuple[tuple[int, int], ...]]],
    seq_tok_positions: Sequence[dict[int, list[tuple[int, int]]]],
    seq_tok_pos_index: Sequence[dict[int, list[int]]],
    sequences: Sequence[DeduplicatedSequence],
    gap_ns: int,
    min_sup: int,
) -> dict[int, tuple[int, list[tuple[int, tuple[tuple[int, int], ...]]]]]:
    """Compute exact gap-constrained projected databases for all 1-step extensions."""
    import bisect

    next_proj: dict[int, list[tuple[int, tuple[tuple[int, int], ...]]]] = defaultdict(list)
    next_sup: dict[int, int] = defaultdict(int)

    for sid, active in projected:
        pos_map = seq_tok_positions[sid]
        idx_map = seq_tok_pos_index[sid]
        min_active_pos = active[0][0]
        min_active_ts = active[0][1]
        max_active_ts = active[-1][1]
        ts_upper = max_active_ts + gap_ns
        mult = sequences[sid].multiplicity

        for tid, occs in pos_map.items():
            pos_list = idx_map[tid]
            start_i = bisect.bisect_right(pos_list, min_active_pos)
            if start_i >= len(occs):
                continue
            matched: list[tuple[int, int]] = []
            a_start = 0
            a_len = len(active)
            for idx in range(start_i, len(occs)):
                pos, ts = occs[idx]
                if ts < min_active_ts:
                    continue
                if ts > ts_upper:
                    break
                # Advance past active entries whose timestamp is too old for ts (monotonic).
                while a_start < a_len and active[a_start][1] + gap_ns < ts:
                    a_start += 1
                for a_idx in range(a_start, a_len):
                    p_prev, t_prev = active[a_idx]
                    if p_prev >= pos or t_prev > ts:
                        break
                    matched.append((pos, ts))
                    break
            if matched:
                pruned = _prune_dominated_positions(matched)
                next_proj[tid].append((sid, pruned))
                next_sup[tid] += mult

    return {
        tid: (next_sup[tid], proj) for tid, proj in next_proj.items() if next_sup[tid] >= min_sup
    }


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

    Uses exact best-first branch-and-bound ordered by ``(-support, prefix)``.
    Because every extension ``Q`` of prefix ``R`` satisfies ``support(Q) <= support(R)``
    and ``R < Q`` lexicographically, popping ``max_patterns`` length-``max_len``
    patterns at the current support level reproduces exhaustive PrefixSpan +
    closedness filtering + top-``max_patterns`` sorting **identically** while
    avoiding combinatorial blow-up on tied high-support patterns.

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
        Tuple of ``(retained SequenceMotif list, truncated pattern count lower bound)``.

    Complexity:
        Exact branch-and-bound bounded by ``min_sup``, ``min_days``, ``gap_s``, and
        early termination once the exact top-``max_patterns`` set is certified.
    """
    import heapq

    if not sequences or max_len <= 0 or max_patterns <= 0:
        return [], 0

    total_units = sum(seq.multiplicity for seq in sequences)
    min_sup = max(min_support_abs, math.ceil(min_support_frac * total_units))
    if total_units < min_sup:
        return [], 0

    gap_ns = gap_s * NS_PER_SECOND
    stability_rule = "single_day_time_folds" if single_day_mode else "distinct_days"
    num_folds = max(2, min_days)
    fold_bounds = global_fold_bounds if single_day_mode else None

    # Integer-encode tokens deterministically to keep projections fast.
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

    # Store per-sequence positions grouped by frequent token ID plus parallel pos indices.
    seq_tok_positions: list[dict[int, list[tuple[int, int]]]] = []
    seq_tok_pos_index: list[dict[int, list[int]]] = []
    freq_set = set(frequent_tokens)
    for enc, rel_ts in encoded_seqs:
        pos_map: dict[int, list[tuple[int, int]]] = defaultdict(list)
        idx_map: dict[int, list[int]] = defaultdict(list)
        for pos, tid in enumerate(enc):
            if tid in freq_set:
                pos_map[tid].append((pos, rel_ts[pos]))
                idx_map[tid].append(pos)
        seq_tok_positions.append(pos_map)
        seq_tok_pos_index.append(idx_map)

    # Priority queue ordered by (-support, encoded_prefix) so parents precede children
    # and equal-support max_len patterns emerge in exact lexicographical rank order.
    heap: list[
        tuple[
            int,
            tuple[int, ...],
            int,
            dict[str, int],
            list[tuple[int, tuple[tuple[int, int], ...]]],
        ]
    ] = []

    for tid in frequent_tokens:
        init_proj: list[tuple[int, tuple[tuple[int, int], ...]]] = []
        sup = 0
        seq_ids: list[int] = []
        for sid, pos_map in enumerate(seq_tok_positions):
            occs = pos_map.get(tid)
            if occs:
                init_proj.append((sid, _prune_dominated_positions(occs)))
                sup += sequences[sid].multiplicity
                seq_ids.append(sid)
        if sup < min_sup:
            continue
        n_days, day_counts = _stability_count(
            seq_ids,
            sequences,
            single_day_mode=single_day_mode,
            fold_bounds=fold_bounds,
            num_folds=num_folds,
        )
        # Stability (n_days >= min_days) is anti-monotone under extension.
        if n_days < min_days:
            continue
        heapq.heappush(heap, (-sup, (tid,), n_days, day_counts, init_proj))

    finalized: list[tuple[tuple[int, ...], tuple[int, int, dict[str, int], tuple[str, ...]]]] = []
    current_sup: int | None = None
    level_patterns: dict[tuple[int, ...], tuple[int, int, dict[str, int], tuple[str, ...]]] = {}
    level_maxlen_top: list[
        tuple[tuple[int, ...], tuple[int, int, dict[str, int], tuple[str, ...]]]
    ] = []
    early_stopped = False
    truncated = 0

    def _flush_level() -> None:
        nonlocal truncated, level_patterns, level_maxlen_top
        if not level_patterns:
            return
        kept_map = _filter_closed_patterns(level_patterns) if closed_only else level_patterns
        ordered = sorted(kept_map.items(), key=lambda item: (-len(item[0]), item[0]))
        remaining_k = max_patterns - len(finalized)
        if len(ordered) > remaining_k:
            finalized.extend(ordered[:remaining_k])
            truncated += len(ordered) - remaining_k
        else:
            finalized.extend(ordered)
        level_patterns = {}
        level_maxlen_top = []

    while heap:
        neg_sup, pat, n_days, day_counts, projected = heapq.heappop(heap)
        sup = -neg_sup

        if current_sup is not None and sup < current_sup:
            _flush_level()
            if len(finalized) >= max_patterns:
                truncated += 1 + len(heap)
                early_stopped = True
                break
        current_sup = sup

        seq_ids = [sid for sid, _ in projected]
        meta = (sup, n_days, day_counts, _collect_examples(seq_ids, sequences))
        level_patterns[pat] = meta

        remaining_k = max_patterns - len(finalized)
        if len(pat) == max_len:
            level_maxlen_top.append((pat, meta))
            if len(level_maxlen_top) >= remaining_k:
                # Exact top-max_patterns certified: all remaining heap items have lower
                # support or strictly larger lexicographical prefix.
                finalized.extend(level_maxlen_top[:remaining_k])
                level_patterns = {}
                level_maxlen_top = []
                if heap:
                    truncated += len(heap)
                    early_stopped = True
                break
            continue

        ext_map = _project_next(
            projected, seq_tok_positions, seq_tok_pos_index, sequences, gap_ns, min_sup
        )
        for tid, (child_sup, child_proj) in ext_map.items():
            child_ids = [sid for sid, _ in child_proj]
            c_days, c_day_counts = _stability_count(
                child_ids,
                sequences,
                single_day_mode=single_day_mode,
                fold_bounds=fold_bounds,
                num_folds=num_folds,
            )
            if c_days < min_days:
                continue
            heapq.heappush(heap, (-child_sup, (*pat, tid), c_days, c_day_counts, child_proj))

    if not early_stopped and level_patterns:
        _flush_level()

    if truncated > 0:
        qualifier = "at least " if early_stopped else ""
        logger.warning(
            "Tier A pattern cap reached for type=%s: kept=%d truncated=%s%d",
            process_type,
            len(finalized),
            qualifier,
            truncated,
        )

    motifs: list[SequenceMotif] = []
    for enc_pat, (sup, n_days, day_counts, examples) in finalized:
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
