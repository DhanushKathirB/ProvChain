"""Export chain summaries as Cytoscape JSON, Graphviz DOT, SVG, and CSV (Section 8.9).

Uses system Graphviz ``dot -Tsvg`` when available on ``PATH``. If ``dot`` is not
installed (documented in ``docs/DECISIONS.md`` ADR-008), falls back to a clean,
deterministic pure-Python layered SVG renderer and records ``renderer="builtin_svg"``
explicitly in the output metadata.
"""

from __future__ import annotations

import csv
import html
import json
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

from provchain.scoring.novelty import DayScoringResult
from provchain.summary.compress import ChainSummary, SummaryNode
from provchain.summary.explain import ChainNarrative


def _safe_filename(chain_id: str) -> str:
    return chain_id.replace(":", "_").replace("/", "_")


def _dot_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def to_cytoscape_elements(
    summary: ChainSummary,
    scoring: DayScoringResult,
) -> dict[str, Any]:
    """Convert a :class:`ChainSummary` to Cytoscape.js ``elements`` JSON."""
    nodes_out: list[dict[str, Any]] = []
    for node in summary.nodes:
        nodes_out.append(
            {
                "data": {
                    "id": node.node_id,
                    "label": node.label,
                    "display_name": node.display_name,
                    "node_type": node.node_type,
                    "score": node.score,
                    "is_alert": node.is_alert,
                    "is_hub": node.is_hub,
                    "is_group": node.is_group,
                    "cardinality": node.cardinality,
                    "member_node_ids": list(node.member_node_ids),
                    "reason_code": node.reason_code,
                }
            }
        )

    edges_out: list[dict[str, Any]] = []
    for edge in summary.edges:
        rep_reason = None
        best_sc = -1.0
        for eid in edge.event_ids:
            rec = scoring.event_scores.get(eid)
            if rec is not None and rec.score > best_sc:
                best_sc = rec.score
                rep_reason = rec.to_dict()
        edges_out.append(
            {
                "data": {
                    "id": edge.edge_id,
                    "source": edge.src,
                    "target": edge.dst,
                    "operation": edge.operation,
                    "count": edge.count,
                    "first_ts_ns": edge.first_ts_ns,
                    "last_ts_ns": edge.last_ts_ns,
                    "max_score": edge.max_score,
                    "is_contracted": edge.is_contracted,
                    "hidden_labels": list(edge.hidden_labels),
                    "hidden_node_ids": list(edge.hidden_node_ids),
                    "event_ids": list(edge.event_ids),
                    "reason_code": edge.reason_code,
                    "reason_record": rep_reason,
                }
            }
        )

    return {"elements": {"nodes": nodes_out, "edges": edges_out}}


def to_graphviz_dot(summary: ChainSummary) -> str:
    """Render a :class:`ChainSummary` as a valid Graphviz DOT digraph."""
    lines = [
        f'digraph "{_dot_escape(summary.chain_id)}" {{',
        "  rankdir=LR;",
        '  node [fontname="Helvetica", fontsize=10, style=filled];',
        '  edge [fontname="Helvetica", fontsize=9];',
    ]
    for node in summary.nodes:
        nid = _dot_escape(node.node_id)
        if node.is_alert:
            fill = "#fee2e2"
            color = "#b91c1c"
            shape = "ellipse"
        elif node.is_group:
            fill = "#e0f2fe"
            color = "#0369a1"
            shape = "box3d"
        else:
            fill = "#f3f4f6"
            color = "#4b5563"
            shape = "box"
        tag = f" x{node.cardinality}" if node.is_group else ""
        lbl = f"{node.label}{tag}\\n(score={node.score:.2f})"
        lines.append(
            f'  "{nid}" [label="{_dot_escape(lbl)}", shape={shape}, '
            f'fillcolor="{fill}", color="{color}"];'
        )
    for edge in summary.edges:
        src = _dot_escape(edge.src)
        dst = _dot_escape(edge.dst)
        lbl = (
            f"{edge.operation} (n={edge.count}, hidden={len(edge.hidden_labels)})"
            if edge.is_contracted
            else f"{edge.operation} (n={edge.count})"
        )
        style = "dashed" if edge.is_contracted else "solid"
        lines.append(f'  "{src}" -> "{dst}" [label="{_dot_escape(lbl)}", style={style}];')
    lines.append("}")
    return "\n".join(lines) + "\n"


def _render_builtin_svg(summary: ChainSummary) -> str:
    """Deterministic time-ordered SVG fallback used when Graphviz ``dot`` is absent."""
    if not summary.nodes:
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="80" '
            'viewBox="0 0 320 80">'
            '<text x="16" y="44" font-family="sans-serif" font-size="12" fill="#374151">'
            "Empty chain summary</text></svg>\n"
        )

    # Order nodes chronologically by earliest incident edge timestamp, then node_id.
    node_time: dict[str, int] = {}
    for edge in summary.edges:
        node_time[edge.src] = min(node_time.get(edge.src, edge.first_ts_ns), edge.first_ts_ns)
        node_time[edge.dst] = min(node_time.get(edge.dst, edge.first_ts_ns), edge.first_ts_ns)

    ordered_times = sorted(set(node_time.values()))
    time_to_col = {t: idx for idx, t in enumerate(ordered_times)}
    col_buckets: dict[int, list[SummaryNode]] = defaultdict(list)
    for node in summary.nodes:
        col = time_to_col.get(node_time.get(node.node_id, 0), 0)
        col_buckets[col].append(node)

    col_width = 230
    row_height = 88
    box_w = 180
    box_h = 48
    pad_x = 30
    pad_y = 48

    max_col = max(col_buckets.keys(), default=0)
    max_rows = max((len(v) for v in col_buckets.values()), default=1)
    width = pad_x * 2 + (max_col + 1) * col_width
    height = pad_y * 2 + max_rows * row_height + 24

    coords: dict[str, tuple[float, float]] = {}
    for col in sorted(col_buckets):
        bucket = sorted(col_buckets[col], key=lambda n: (-n.score, n.node_id))
        for row, node in enumerate(bucket):
            cx = pad_x + col * col_width + box_w / 2
            cy = pad_y + row * row_height + box_h / 2
            coords[node.node_id] = (cx, cy)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        "<defs>",
        '  <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="6" markerHeight="6" orient="auto-start-reverse">',
        '    <path d="M 0 0 L 10 5 L 0 10 z" fill="#4b5563"/>',
        "  </marker>",
        "</defs>",
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        '<text x="16" y="24" font-family="sans-serif" font-size="12" fill="#111827">'
        f"{html.escape(summary.chain_id)} (score={summary.chain_score:.2f}, renderer=builtin_svg)"
        "</text>",
    ]

    for edge in summary.edges:
        x1, y1 = coords[edge.src]
        x2, y2 = coords[edge.dst]
        dash = ' stroke-dasharray="5,4"' if edge.is_contracted else ""
        stroke = "#b91c1c" if edge.max_score >= 1.5 else "#6b7280"
        parts.append(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="{stroke}" stroke-width="1.5"{dash} marker-end="url(#arrow)"/>'
        )
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2 - 4
        lbl = f"{edge.operation} (n={edge.count})"
        parts.append(
            f'<text x="{mx:.1f}" y="{my:.1f}" text-anchor="middle" '
            'font-family="sans-serif" font-size="9" fill="#374151">'
            f"{html.escape(lbl[:32])}</text>"
        )

    for node in summary.nodes:
        cx, cy = coords[node.node_id]
        x0, y0 = cx - box_w / 2, cy - box_h / 2
        if node.is_alert:
            fill, stroke = "#fee2e2", "#b91c1c"
        elif node.is_group:
            fill, stroke = "#e0f2fe", "#0369a1"
        else:
            fill, stroke = "#f3f4f6", "#4b5563"
        tag = f" x{node.cardinality}" if node.is_group else ""
        title = f"{node.label}{tag}"
        parts.append(
            f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{box_w}" height="{box_h}" '
            f'rx="6" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>'
        )
        parts.append(
            f'<text x="{cx:.1f}" y="{cy - 4:.1f}" text-anchor="middle" '
            'font-family="sans-serif" font-size="10" fill="#111827">'
            f"{html.escape(title[:26])}</text>"
        )
        parts.append(
            f'<text x="{cx:.1f}" y="{cy + 12:.1f}" text-anchor="middle" '
            'font-family="sans-serif" font-size="9" fill="#4b5563">'
            f"score={node.score:.2f} [{html.escape(node.reason_code)}]</text>"
        )

    parts.append("</svg>\n")
    return "\n".join(parts)


def render_svg(dot_source: str, summary: ChainSummary) -> tuple[str, str]:
    """Render SVG via Graphviz ``dot`` when installed, else deterministic builtin SVG."""
    dot_bin = shutil.which("dot")
    if dot_bin is not None:
        proc = subprocess.run(
            [dot_bin, "-Tsvg"],
            input=dot_source,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout, "graphviz_dot"
    return _render_builtin_svg(summary), "builtin_svg"


def to_csv_edge_rows(summary: ChainSummary) -> list[dict[str, Any]]:
    """Flatten summary edges to deterministic CSV-ready dictionaries."""
    return [
        {
            "chain_id": summary.chain_id,
            "edge_id": edge.edge_id,
            "src": edge.src,
            "dst": edge.dst,
            "operation": edge.operation,
            "count": edge.count,
            "first_ts_ns": edge.first_ts_ns,
            "last_ts_ns": edge.last_ts_ns,
            "max_score": f"{edge.max_score:.6f}",
            "is_contracted": edge.is_contracted,
            "hidden_labels": ";".join(edge.hidden_labels),
            "event_ids": ";".join(edge.event_ids),
            "reason_code": edge.reason_code,
        }
        for edge in summary.edges
    ]


def export_chain_summary(
    summary: ChainSummary,
    scoring: DayScoringResult,
    narrative: ChainNarrative,
    output_dir: Path,
) -> dict[str, str]:
    """Write Cytoscape JSON, DOT, SVG, CSV edges, and full summary JSON for one chain."""
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = _safe_filename(summary.chain_id)

    cyto_path = output_dir / f"{stem}.cytoscape.json"
    dot_path = output_dir / f"{stem}.dot"
    svg_path = output_dir / f"{stem}.svg"
    csv_path = output_dir / f"{stem}.edges.csv"
    summary_path = output_dir / f"{stem}.summary.json"

    cyto_payload = to_cytoscape_elements(summary, scoring)
    cyto_path.write_text(
        json.dumps(cyto_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    dot_src = to_graphviz_dot(summary)
    dot_path.write_text(dot_src, encoding="utf-8")

    svg_src, svg_renderer = render_svg(dot_src, summary)
    svg_path.write_text(svg_src, encoding="utf-8")

    rows = to_csv_edge_rows(summary)
    fieldnames = [
        "chain_id",
        "edge_id",
        "src",
        "dst",
        "operation",
        "count",
        "first_ts_ns",
        "last_ts_ns",
        "max_score",
        "is_contracted",
        "hidden_labels",
        "event_ids",
        "reason_code",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    full_payload = {
        "summary": summary.to_dict(),
        "narrative": narrative.to_dict(),
        "cytoscape": cyto_payload,
        "svg_renderer": svg_renderer,
    }
    summary_path.write_text(
        json.dumps(full_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    return {
        "cytoscape_json": cyto_path.as_posix(),
        "dot": dot_path.as_posix(),
        "svg": svg_path.as_posix(),
        "csv": csv_path.as_posix(),
        "summary_json": summary_path.as_posix(),
        "svg_renderer": svg_renderer,
    }
