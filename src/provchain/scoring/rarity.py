"""Smoothed token-rarity scoring with parent-type and global backoff (Section 8.6, Phase 3d).

Computes:
    rho(e) = -log((c_T(tau) + alpha) / (N_T + alpha * (V_T + 1))) / rho_max(T)
    rho_max(T) = -log(alpha / (N_T + alpha * (V_T + 1)))
Range is strictly ``[0.0, 1.0]`` with unseen tokens scoring ``1.0``.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from provchain.config import ScoringConfig
from provchain.data.windows import ActionToken, BehaviourUnit


@dataclass(frozen=True)
class TokenFrequencyModel:
    """Smoothed unigram token counts for one process type or the global corpus."""

    token_counts: dict[ActionToken, int]
    total_tokens: int
    vocab_size: int

    def rarity(self, token: ActionToken, *, alpha: float) -> float:
        """Compute normalized smoothed rarity ``rho in [0, 1]`` for ``token``."""
        if alpha <= 0.0:
            raise ValueError(f"alpha must be positive, got {alpha}")
        if self.total_tokens <= 0:
            return 1.0
        count = self.token_counts.get(token, 0)
        denom = self.total_tokens + alpha * (self.vocab_size + 1)
        rho_max = -math.log(alpha / denom)
        if rho_max <= 0.0:
            return 1.0
        if count == 0:
            return 1.0
        raw = -math.log((count + alpha) / denom) / rho_max
        return min(1.0, max(0.0, raw))


@dataclass(frozen=True)
class RarityLookup:
    """Result of evaluating token rarity with sparse-type backoff."""

    rarity: float
    penalty: float
    backoff_source: str  # "self" | "parent" | "global"
    unseen_or_sparse: bool
    token_count: int
    model_total_tokens: int


@dataclass(frozen=True)
class RarityModel:
    """Per-process-type and global token rarity models fitted on benign training units."""

    per_type: dict[str, TokenFrequencyModel]
    type_unit_counts: dict[str, int]
    global_model: TokenFrequencyModel
    alpha: float
    sparse_type_min_units: int
    sparse_type_penalty: float

    def score_token(
        self,
        process_type: str,
        token: ActionToken,
        *,
        parent_type: str | None = None,
    ) -> RarityLookup:
        """Score an action token for ``process_type`` with parent -> global backoff.

        Args:
            process_type: Abstract process type ``T`` of the unit.
            token: Action token ``tau(e, p) = (direction, op, peer_label)``.
            parent_type: Optional parent process type label for sparse-type backoff.

        Returns:
            :class:`RarityLookup` carrying normalized rarity, penalty, and backoff source.

        Complexity:
            O(1) dictionary lookup and log computation.
        """
        unit_count = self.type_unit_counts.get(process_type, 0)
        if unit_count >= self.sparse_type_min_units and process_type in self.per_type:
            model = self.per_type[process_type]
            return RarityLookup(
                rarity=model.rarity(token, alpha=self.alpha),
                penalty=0.0,
                backoff_source="self",
                unseen_or_sparse=False,
                token_count=model.token_counts.get(token, 0),
                model_total_tokens=model.total_tokens,
            )

        # Back off to parent type if parent has sufficient benign training units.
        if (
            parent_type is not None
            and self.type_unit_counts.get(parent_type, 0) >= self.sparse_type_min_units
            and parent_type in self.per_type
        ):
            p_model = self.per_type[parent_type]
            return RarityLookup(
                rarity=p_model.rarity(token, alpha=self.alpha),
                penalty=self.sparse_type_penalty,
                backoff_source="parent",
                unseen_or_sparse=True,
                token_count=p_model.token_counts.get(token, 0),
                model_total_tokens=p_model.total_tokens,
            )

        return RarityLookup(
            rarity=self.global_model.rarity(token, alpha=self.alpha),
            penalty=self.sparse_type_penalty,
            backoff_source="global",
            unseen_or_sparse=True,
            token_count=self.global_model.token_counts.get(token, 0),
            model_total_tokens=self.global_model.total_tokens,
        )


def fit_rarity_model(
    training_units: Sequence[BehaviourUnit],
    cfg: ScoringConfig,
) -> RarityModel:
    """Fit per-type and global rarity models strictly from benign training units.

    Uses run-collapsed token counts (one per collapsed item? No, raw token counts
    weighted by ``repeat_count`` reflect total benign action occurrences ``N_T``).

    Args:
        training_units: Behaviour units from benign training days only.
        cfg: Validated scoring config section.

    Returns:
        Fitted immutable :class:`RarityModel`.

    Complexity:
        O(sum of collapsed items) time and O(vocab) space.
    """
    per_type_counts: dict[str, Counter[ActionToken]] = defaultdict(Counter)
    unit_counts: Counter[str] = Counter()
    global_counts: Counter[ActionToken] = Counter()

    for unit in training_units:
        unit_counts[unit.process_type] += 1
        t_counter = per_type_counts[unit.process_type]
        for item in unit.items:
            t_counter[item.token] += item.repeat_count
            global_counts[item.token] += item.repeat_count

    per_type_models: dict[str, TokenFrequencyModel] = {}
    for ptype, counter in sorted(per_type_counts.items()):
        total = sum(counter.values())
        per_type_models[ptype] = TokenFrequencyModel(
            token_counts=dict(counter),
            total_tokens=total,
            vocab_size=len(counter),
        )

    global_model = TokenFrequencyModel(
        token_counts=dict(global_counts),
        total_tokens=sum(global_counts.values()),
        vocab_size=len(global_counts),
    )

    return RarityModel(
        per_type=per_type_models,
        type_unit_counts=dict(sorted(unit_counts.items())),
        global_model=global_model,
        alpha=cfg.alpha,
        sparse_type_min_units=cfg.sparse_type_min_units,
        sparse_type_penalty=cfg.sparse_type_penalty,
    )
