"""Benign hub-list construction for causal chain assembly (Section 8.8, Phase 3e).

A node is considered a hub during path search if either:
  1. its abstract label appears in at least ``hub_label_frac`` (default 0.20) of
     benign training behaviour units, OR
  2. its total degree on benign training days strictly exceeds the
     ``hub_degree_pct`` (default 99.9) percentile of active benign nodes.

Hubs cannot act as intermediate relay nodes on connecting paths, though they may
still be alert endpoints.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from provchain.config import ChainsConfig
from provchain.data.windows import BehaviourUnit, CleanedEvent


@dataclass(frozen=True)
class HubList:
    """Immutable benign training hub registry."""

    hub_labels: frozenset[str]
    hub_node_ids: frozenset[str]
    degree_threshold: float
    total_training_units: int

    def is_hub(self, node_id: str, label: str) -> bool:
        """Return True if the node matches either hub criterion."""
        return node_id in self.hub_node_ids or label in self.hub_labels


def build_hub_list(
    training_units: Sequence[BehaviourUnit],
    training_events: Sequence[CleanedEvent],
    cfg: ChainsConfig,
) -> HubList:
    """Compute the benign hub list strictly from benign training days.

    Args:
        training_units: Behaviour units from benign training days only.
        training_events: Cleaned unique events from benign training days only.
        cfg: Validated chains configuration section.

    Returns:
        :class:`HubList` used by chain path search and hub-leaf pruning.

    Complexity:
        O(U * L + E + N log N) where U is units, E is training events, N active nodes.
    """
    total_units = len(training_units)
    hub_labels: set[str] = set()
    if total_units > 0:
        label_unit_freq: Counter[str] = Counter()
        for unit in training_units:
            seen_in_unit: set[str] = {unit.process_type}
            for item in unit.items:
                seen_in_unit.add(item.token[2])
            for lbl in seen_in_unit:
                label_unit_freq[lbl] += 1
        min_units = cfg.hub_label_frac * total_units
        hub_labels = {lbl for lbl, cnt in label_unit_freq.items() if cnt >= min_units}

    degree_counts: Counter[str] = Counter()
    for ev in training_events:
        degree_counts[ev.src_node] += 1
        degree_counts[ev.dst_node] += 1

    hub_node_ids: set[str] = set()
    deg_threshold = 0.0
    if degree_counts:
        degrees = np.fromiter(degree_counts.values(), dtype=np.float64)
        deg_threshold = float(np.percentile(degrees, cfg.hub_degree_pct))
        hub_node_ids = {nid for nid, deg in degree_counts.items() if float(deg) > deg_threshold}

    return HubList(
        hub_labels=frozenset(hub_labels),
        hub_node_ids=frozenset(hub_node_ids),
        degree_threshold=deg_threshold,
        total_training_units=total_units,
    )
