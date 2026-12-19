"""Unified motif catalogue merging Tier A and Tier B motifs (Section 8.5, Phase 3c).

Exports deterministic CSV, JSON, and Markdown renderings containing human-readable
descriptions, per-day support, first/last seen day, and example embeddings.
"""

from __future__ import annotations

import csv
import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from provchain.mining.prefixspan import SequenceMotif
from provchain.mining.temporal_motifs import TemporalMotif


@dataclass(frozen=True)
class CatalogueEntry:
    """Unified catalogue entry for a retained Tier A or Tier B benign motif."""

    motif_id: str
    process_type: str
    tier: str
    rendered: str
    length: int
    support_abs: int
    support_frac: float
    n_days: int
    first_seen_day: str
    last_seen_day: str
    day_counts: dict[str, int]
    example_unit_ids: tuple[str, ...]
    example_event_ids: tuple[str, ...]
    stability_rule: str
    raw_pattern: list[Any]

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["example_unit_ids"] = list(self.example_unit_ids)
        payload["example_event_ids"] = list(self.example_event_ids)
        return payload


def build_motif_catalogue(
    tier_a_motifs: Sequence[SequenceMotif],
    tier_b_motifs: Sequence[TemporalMotif],
) -> list[CatalogueEntry]:
    """Merge Tier A and Tier B motifs into a deterministically sorted catalogue.

    Args:
        tier_a_motifs: Retained Tier A sequence motifs.
        tier_b_motifs: Retained Tier B temporal subgraph motifs.

    Returns:
        List of :class:`CatalogueEntry` sorted by ``(process_type, tier, -support_abs, motif_id)``.

    Complexity:
        O(M log M) time and O(M) space in total motif count M.
    """
    entries: list[CatalogueEntry] = []

    for m_a in tier_a_motifs:
        days = sorted(m_a.day_counts.keys())
        entries.append(
            CatalogueEntry(
                motif_id=m_a.motif_id,
                process_type=m_a.process_type,
                tier="A",
                rendered=m_a.render(),
                length=len(m_a.tokens),
                support_abs=m_a.support_abs,
                support_frac=m_a.support_frac,
                n_days=m_a.n_days,
                first_seen_day=days[0] if days else "",
                last_seen_day=days[-1] if days else "",
                day_counts=dict(sorted(m_a.day_counts.items())),
                example_unit_ids=m_a.example_unit_ids,
                example_event_ids=(),
                stability_rule=m_a.stability_rule,
                raw_pattern=[
                    {"direction": d, "operation": op, "peer": p} for d, op, p in m_a.tokens
                ],
            )
        )

    for m_b in tier_b_motifs:
        days = sorted(m_b.day_counts.keys())
        entries.append(
            CatalogueEntry(
                motif_id=m_b.motif_id,
                process_type=m_b.process_type,
                tier="B",
                rendered=m_b.render(),
                length=len(m_b.edges),
                support_abs=m_b.support_abs,
                support_frac=m_b.support_frac,
                n_days=m_b.n_days,
                first_seen_day=days[0] if days else "",
                last_seen_day=days[-1] if days else "",
                day_counts=dict(sorted(m_b.day_counts.items())),
                example_unit_ids=m_b.example_unit_ids,
                example_event_ids=m_b.example_event_ids,
                stability_rule=m_b.stability_rule,
                raw_pattern=[
                    {
                        "u": u,
                        "u_label": ul,
                        "operation": op,
                        "v": v,
                        "v_label": vl,
                    }
                    for u, ul, op, v, vl in m_b.edges
                ],
            )
        )

    entries.sort(key=lambda e: (e.process_type, e.tier, -e.support_abs, e.motif_id))
    return entries


def export_motif_catalogue(
    entries: Sequence[CatalogueEntry],
    output_dir: Path,
) -> dict[str, str]:
    """Export the motif catalogue deterministically as JSON, CSV, and Markdown.

    Returns paths and SHA-256 hash of ``motif_catalogue.json`` for reproducibility checks.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "motif_catalogue.json"
    csv_path = output_dir / "motif_catalogue.csv"
    md_path = output_dir / "motif_catalogue.md"

    json_bytes = (
        json.dumps([e.to_dict() for e in entries], indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    json_path.write_bytes(json_bytes)
    sha256_json = hashlib.sha256(json_bytes).hexdigest()

    fieldnames = [
        "motif_id",
        "process_type",
        "tier",
        "length",
        "support_abs",
        "support_frac",
        "n_days",
        "first_seen_day",
        "last_seen_day",
        "stability_rule",
        "rendered",
        "day_counts_json",
        "example_unit_ids",
        "example_event_ids",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for entry in entries:
            writer.writerow(
                {
                    "motif_id": entry.motif_id,
                    "process_type": entry.process_type,
                    "tier": entry.tier,
                    "length": entry.length,
                    "support_abs": entry.support_abs,
                    "support_frac": f"{entry.support_frac:.8f}",
                    "n_days": entry.n_days,
                    "first_seen_day": entry.first_seen_day,
                    "last_seen_day": entry.last_seen_day,
                    "stability_rule": entry.stability_rule,
                    "rendered": entry.rendered,
                    "day_counts_json": json.dumps(entry.day_counts, sort_keys=True),
                    "example_unit_ids": ";".join(entry.example_unit_ids),
                    "example_event_ids": ";".join(entry.example_event_ids),
                }
            )

    lines = [
        "# Benign Motif Catalogue",
        "",
        f"- **Total Retained Motifs**: {len(entries)}",
        f"- **Tier A (Sequence)**: {sum(1 for e in entries if e.tier == 'A')}",
        f"- **Tier B (Temporal Subgraph)**: {sum(1 for e in entries if e.tier == 'B')}",
        f"- **JSON SHA-256**: `{sha256_json}`",
        "",
        "| Motif ID | Type | Tier | Sup | Frac | Days | Span | Pattern |",
        "| --- | --- | --- | ---: | ---: | ---: | --- | --- |",
    ]
    for entry in entries:
        span = f"{entry.first_seen_day}..{entry.last_seen_day}" if entry.first_seen_day else "n/a"
        safe_rendered = entry.rendered.replace("|", "\\|")
        lines.append(
            f"| `{entry.motif_id}` | `{entry.process_type}` | `{entry.tier}` "
            f"| {entry.support_abs} | {entry.support_frac:.4f} | {entry.n_days} "
            f"| `{span}` | `{safe_rendered}` |"
        )
    lines.append("")
    md_path.write_text("\n".join(lines), encoding="utf-8")

    return {
        "json_path": json_path.as_posix(),
        "csv_path": csv_path.as_posix(),
        "md_path": md_path.as_posix(),
        "json_sha256": sha256_json,
    }
