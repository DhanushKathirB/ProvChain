"""Validation-day false-positive budget threshold calibration (Section 8.7, Phase 3d).

Selects the **smallest** threshold ``t`` such that the mean number of flagged
items (nodes or edges) with ``score >= t`` per benign validation day is at most
budget ``B``. Identical logic applies to ProvChain and all baselines.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class BudgetThreshold:
    """Calibrated threshold and observed validation false positives for one budget."""

    budget: int
    threshold: float
    mean_flagged_per_day: float
    total_flagged: int
    num_days: int
    strict_sentinel_used: bool


@dataclass(frozen=True)
class CalibrationResult:
    """Complete node and edge threshold calibration table across budgets."""

    source: str  # "val_days" | "train_time_folds"
    days_used: tuple[str, ...]
    default_budget: int
    node_thresholds: dict[int, BudgetThreshold]
    edge_thresholds: dict[int, BudgetThreshold]

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "days_used": list(self.days_used),
            "default_budget": self.default_budget,
            "node_thresholds": {str(b): asdict(t) for b, t in sorted(self.node_thresholds.items())},
            "edge_thresholds": {str(b): asdict(t) for b, t in sorted(self.edge_thresholds.items())},
        }


def calibrate_threshold_for_budget(
    scores_by_day: dict[str, Sequence[float]],
    budget: int,
) -> BudgetThreshold:
    """Return the smallest threshold ``t`` with mean flagged count per day <= ``budget``.

    Args:
        scores_by_day: Mapping ``day -> sequence of anomaly scores`` on benign calibration days.
        budget: Non-negative maximum mean flagged count per day ``B``.

    Returns:
        :class:`BudgetThreshold` containing the smallest feasible threshold.

    Raises:
        ValueError: If ``scores_by_day`` is empty or ``budget < 0``.

    Complexity:
        O(N log N) time where N is total unique score entries across calibration days.
    """
    if not scores_by_day:
        raise ValueError("Cannot calibrate threshold on empty scores_by_day")
    if budget < 0:
        raise ValueError(f"Budget must be non-negative, got {budget}")

    num_days = len(scores_by_day)
    max_total_allowed = budget * num_days

    counts: Counter[float] = Counter()
    for vals in scores_by_day.values():
        counts.update(vals)

    if not counts:
        return BudgetThreshold(
            budget=budget,
            threshold=0.0,
            mean_flagged_per_day=0.0,
            total_flagged=0,
            num_days=num_days,
            strict_sentinel_used=False,
        )

    # Walk distinct scores ascending -> find the smallest score whose upper tail <= limit.
    sorted_scores = sorted(counts.items(), key=lambda x: x[0])
    total_items = sum(c for _, c in sorted_scores)
    remaining = total_items
    for score_val, freq in sorted_scores:
        if remaining <= max_total_allowed:
            return BudgetThreshold(
                budget=budget,
                threshold=float(score_val),
                mean_flagged_per_day=remaining / num_days,
                total_flagged=remaining,
                num_days=num_days,
                strict_sentinel_used=False,
            )
        remaining -= freq

    # Even the maximum observed score ties more entries than allowed; pick strictly above max.
    max_score = sorted_scores[-1][0]
    sentinel = float(max_score) + max(1e-9, abs(float(max_score)) * 1e-9)
    return BudgetThreshold(
        budget=budget,
        threshold=sentinel,
        mean_flagged_per_day=0.0,
        total_flagged=0,
        num_days=num_days,
        strict_sentinel_used=True,
    )


def calibrate_all_budgets(
    node_scores_by_day: dict[str, Sequence[float]],
    edge_scores_by_day: dict[str, Sequence[float]],
    budgets: Sequence[int],
    *,
    default_budget: int = 25,
    source: str = "val_days",
) -> CalibrationResult:
    """Calibrate node and edge thresholds for every configured budget.

    Args:
        node_scores_by_day: Benign calibration day -> node score values.
        edge_scores_by_day: Benign calibration day -> edge score values.
        budgets: Ordered false-positive budgets per day.
        default_budget: Primary operating budget.
        source: Provenance label (``val_days`` or ``train_time_folds``).

    Returns:
        :class:`CalibrationResult`.

    Complexity:
        O(|B| * N log N) worst case (small |B| = 6).
    """
    if not node_scores_by_day:
        raise ValueError("node_scores_by_day cannot be empty for calibration")

    days_used = tuple(sorted(node_scores_by_day.keys()))
    node_thresholds = {b: calibrate_threshold_for_budget(node_scores_by_day, b) for b in budgets}
    edge_src: dict[str, Sequence[float]] = (
        edge_scores_by_day if edge_scores_by_day else {d: () for d in days_used}
    )
    edge_thresholds = {b: calibrate_threshold_for_budget(edge_src, b) for b in budgets}

    return CalibrationResult(
        source=source,
        days_used=days_used,
        default_budget=default_budget,
        node_thresholds=node_thresholds,
        edge_thresholds=edge_thresholds,
    )
