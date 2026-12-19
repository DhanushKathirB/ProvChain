# TOY DATA — unit tests and Hypothesis brute-force oracle for Tier A PrefixSpan (Section 8.3).
"""Unit tests for provchain.mining.prefixspan (Phase 3b)."""

from __future__ import annotations

import itertools
from collections import defaultdict

from hypothesis import given, settings
from hypothesis import strategies as st

from provchain.data.windows import (
    NS_PER_SECOND,
    ActionToken,
    BehaviourUnit,
    CollapsedItem,
    DeduplicatedSequence,
)
from provchain.mining.prefixspan import (
    find_tier_a_covered_events,
    is_subsequence,
    mine_prefixspan_for_type,
)


def _brute_force_contains(
    seq_tokens: tuple[ActionToken, ...],
    seq_ts: tuple[int, ...],
    pat: tuple[ActionToken, ...],
    gap_ns: int,
) -> bool:
    m = len(pat)
    for idxs in itertools.combinations(range(len(seq_tokens)), m):
        if tuple(seq_tokens[i] for i in idxs) != pat:
            continue
        if all(
            seq_ts[idxs[k - 1]] <= seq_ts[idxs[k]] <= seq_ts[idxs[k - 1]] + gap_ns
            for k in range(1, m)
        ):
            return True
    return False


def _brute_force_oracle(
    seqs: list[DeduplicatedSequence],
    *,
    min_sup: int,
    max_len: int,
    gap_s: int,
    min_days: int,
    closed_only: bool,
) -> dict[tuple[ActionToken, ...], int]:
    gap_ns = gap_s * NS_PER_SECOND
    candidates: set[tuple[ActionToken, ...]] = set()
    for seq in seqs:
        n = len(seq.tokens)
        for length in range(1, min(max_len, n) + 1):
            for idxs in itertools.combinations(range(n), length):
                candidates.add(tuple(seq.tokens[i] for i in idxs))

    freq: dict[tuple[ActionToken, ...], int] = {}
    for pat in candidates:
        sup = 0
        days: set[str] = set()
        for seq in seqs:
            if _brute_force_contains(seq.tokens, seq.rel_timestamps_ns, pat, gap_ns):
                sup += seq.multiplicity
                days.update(seq.day_counts.keys())
        if sup >= min_sup and len(days) >= min_days:
            freq[pat] = sup

    if not closed_only:
        return freq

    # Convert tokens to ids for shared subsequence helper
    vocab = sorted({tok for seq in seqs for tok in seq.tokens})
    t2i = {tok: i for i, tok in enumerate(vocab)}
    enc_freq = {tuple(t2i[t] for t in pat): sup for pat, sup in freq.items()}
    kept: dict[tuple[ActionToken, ...], int] = {}
    for pat, sup in freq.items():
        ep = tuple(t2i[t] for t in pat)
        if not any(
            len(eq) > len(ep) and q_sup == sup and is_subsequence(ep, eq)
            for eq, q_sup in enc_freq.items()
        ):
            kept[pat] = sup
    return kept


_TOK_ALPHABET: tuple[ActionToken, ...] = (
    ("in", "READ", "file:A"),
    ("out", "WRITE", "file:B"),
    ("out", "CONNECT", "net:80:public"),
)


@given(
    raw_seqs=st.lists(
        st.tuples(
            st.lists(
                st.tuples(
                    st.sampled_from(_TOK_ALPHABET),
                    st.integers(min_value=0, max_value=4),
                ),
                min_size=1,
                max_size=5,
            ),
            st.integers(min_value=1, max_value=3),  # multiplicity
            st.lists(
                st.sampled_from(["2018-04-02", "2018-04-03", "2018-04-04"]),
                min_size=1,
                max_size=2,
                unique=True,
            ),
        ),
        min_size=1,
        max_size=6,
    ),
    gap_s=st.integers(min_value=1, max_value=3),
    max_len=st.integers(min_value=1, max_value=4),
    closed_only=st.booleans(),
)
@settings(max_examples=80, deadline=None)
def test_prefixspan_matches_brute_force_oracle(
    raw_seqs: list[tuple[list[tuple[ActionToken, int]], int, list[str]]],
    gap_s: int,
    max_len: int,
    closed_only: bool,
) -> None:
    dedup: list[DeduplicatedSequence] = []
    for idx, (items, mult, days) in enumerate(raw_seqs):
        tokens = tuple(tok for tok, _ in items)
        rel_ts: list[int] = [0]
        acc = 0
        for _, dt_s in items[1:]:
            acc += dt_s * NS_PER_SECOND
            rel_ts.append(acc)
        day_counts: dict[str, int] = defaultdict(int)
        for i in range(mult):
            day_counts[days[i % len(days)]] += 1
        dedup.append(
            DeduplicatedSequence(
                process_type="proc:test",
                tokens=tokens,
                rel_timestamps_ns=tuple(rel_ts),
                multiplicity=mult,
                day_counts=dict(sorted(day_counts.items())),
                unit_timestamps_ns=tuple((d, 0) for d in days),
                example_unit_ids=(f"u{idx}",),
            )
        )

    min_sup = 2
    motifs, truncated = mine_prefixspan_for_type(
        "proc:test",
        dedup,
        min_support_frac=0.01,
        min_support_abs=min_sup,
        max_len=max_len,
        gap_s=gap_s,
        min_days=2,
        closed_only=closed_only,
        max_patterns=1000,
    )
    assert truncated == 0
    actual = {m.tokens: m.support_abs for m in motifs}
    expected = _brute_force_oracle(
        dedup,
        min_sup=min_sup,
        max_len=max_len,
        gap_s=gap_s,
        min_days=2,
        closed_only=closed_only,
    )
    assert actual == expected


def test_prefixspan_single_day_fold_stability_and_truncation() -> None:
    tok_a, tok_b = _TOK_ALPHABET[0], _TOK_ALPHABET[1]
    seqs = [
        DeduplicatedSequence(
            process_type="proc:svc",
            tokens=(tok_a, tok_b),
            rel_timestamps_ns=(0, 5 * NS_PER_SECOND),
            multiplicity=3,
            day_counts={"2018-04-02": 3},
            unit_timestamps_ns=(
                ("2018-04-02", 0),
                ("2018-04-02", 10 * NS_PER_SECOND),
                ("2018-04-02", 20 * NS_PER_SECOND),
            ),
            example_unit_ids=("u1", "u2", "u3"),
        ),
        DeduplicatedSequence(
            process_type="proc:svc",
            tokens=(tok_b, tok_a),
            rel_timestamps_ns=(0, 5 * NS_PER_SECOND),
            multiplicity=3,
            day_counts={"2018-04-02": 3},
            unit_timestamps_ns=(
                ("2018-04-02", 900 * NS_PER_SECOND),
                ("2018-04-02", 910 * NS_PER_SECOND),
                ("2018-04-02", 920 * NS_PER_SECOND),
            ),
            example_unit_ids=("u4", "u5", "u6"),
        ),
    ]
    motifs, truncated = mine_prefixspan_for_type(
        "proc:svc",
        seqs,
        min_support_frac=0.01,
        min_support_abs=2,
        max_len=3,
        gap_s=60,
        min_days=2,
        closed_only=True,
        max_patterns=1,
        single_day_mode=True,
        global_fold_bounds=(0, 1000 * NS_PER_SECOND),
    )
    assert len(motifs) == 1
    assert truncated >= 1
    assert motifs[0].stability_rule == "single_day_time_folds"


def test_find_tier_a_covered_events_respects_gap() -> None:
    tok_a, tok_b = _TOK_ALPHABET[0], _TOK_ALPHABET[1]
    seqs = [
        DeduplicatedSequence(
            process_type="proc:svc",
            tokens=(tok_a, tok_b),
            rel_timestamps_ns=(0, 10 * NS_PER_SECOND),
            multiplicity=5,
            day_counts={"2018-04-02": 2, "2018-04-03": 3},
            unit_timestamps_ns=(("2018-04-02", 0), ("2018-04-03", 0)),
            example_unit_ids=("u1",),
        )
    ]
    motifs, _ = mine_prefixspan_for_type(
        "proc:svc",
        seqs,
        min_support_frac=0.01,
        min_support_abs=5,
        max_len=2,
        gap_s=60,
        min_days=2,
        closed_only=True,
    )
    assert len(motifs) == 1

    # Gap is 100s > 60s -> NOT covered!
    unit_far = BehaviourUnit(
        unit_id="u_far",
        day="2018-04-06",
        process_id="p1",
        process_type="proc:svc",
        parent_type=None,
        window_k=0,
        first_ts_ns=0,
        last_ts_ns=100 * NS_PER_SECOND,
        items=(
            CollapsedItem(tok_a, 0, 0, 1, ("e1",)),
            CollapsedItem(tok_b, 100 * NS_PER_SECOND, 100 * NS_PER_SECOND, 1, ("e2",)),
        ),
        total_raw_tokens=2,
        event_ids=frozenset({"e1", "e2"}),
    )
    assert find_tier_a_covered_events(unit_far, motifs, gap_s=60) == {}

    # Gap is 20s <= 60s -> BOTH covered!
    unit_near = BehaviourUnit(
        unit_id="u_near",
        day="2018-04-06",
        process_id="p1",
        process_type="proc:svc",
        parent_type=None,
        window_k=0,
        first_ts_ns=0,
        last_ts_ns=20 * NS_PER_SECOND,
        items=(
            CollapsedItem(tok_a, 0, 0, 1, ("e1", "e1b")),
            CollapsedItem(tok_b, 20 * NS_PER_SECOND, 20 * NS_PER_SECOND, 1, ("e2",)),
        ),
        total_raw_tokens=3,
        event_ids=frozenset({"e1", "e1b", "e2"}),
    )
    cov = find_tier_a_covered_events(unit_near, motifs, gap_s=60)
    assert set(cov.keys()) == {"e1", "e1b", "e2"}
    assert all(cov[eid] == (motifs[0].motif_id,) for eid in cov)
