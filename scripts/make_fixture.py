"""Extract a compact real slice of CADETS_E3 into ``tests/fixtures/`` (Phase 2/3).

Creates a small, valid dataset folder (with ``manifest.json``, event partition(s),
referenced node-table subsets, and matching ground-truth subset if present) purely
from downloaded real data (never synthetic/toy data, Rule 15).

Usage:
    python scripts/make_fixture.py --dataset cadets_e3 --day 2018-04-06 --max-events 20000
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from provchain.data.manifest import load_manifest
from provchain.data.views import open_duckdb


def make_fixture(
    dataset: str,
    day: str,
    max_events: int,
    *,
    data_dir: Path,
    output_dir: Path,
    memory_limit: str = "4GB",
) -> Path:
    """Slice ``max_events`` from one real day partition plus all referenced nodes."""
    dataset_dir = data_dir / "raw" / dataset
    manifest = load_manifest(dataset_dir)
    event_file = dataset_dir / "event_table" / f"part-{day}.parquet"
    if not event_file.is_file():
        raise FileNotFoundError(f"Event partition not found: {event_file}")

    target_dir = output_dir / f"{dataset}_slice"
    for sub in ("event_table", "file_node_table", "netflow_node_table", "subject_node_table"):
        (target_dir / sub).mkdir(parents=True, exist_ok=True)

    con = open_duckdb(memory_limit=memory_limit, temp_dir=target_dir / ".duckdb_tmp")
    try:
        out_event = target_dir / "event_table" / f"part-{day}.parquet"
        con.execute(
            f"""
            COPY (
                SELECT * FROM read_parquet('{event_file.as_posix()}')
                LIMIT {int(max_events)}
            ) TO '{out_event.as_posix()}' (FORMAT PARQUET)
            """
        )
        event_count_row = con.execute(
            f"SELECT count(*)::BIGINT FROM read_parquet('{out_event.as_posix()}')"
        ).fetchone()
        event_count = int(event_count_row[0]) if event_count_row else 0

        con.execute(
            f"""
            CREATE TEMP TABLE fixture_node_ids AS
            SELECT DISTINCT src_node AS node_id FROM read_parquet('{out_event.as_posix()}')
            WHERE src_node IS NOT NULL
            UNION
            SELECT DISTINCT dst_node AS node_id FROM read_parquet('{out_event.as_posix()}')
            WHERE dst_node IS NOT NULL
            """
        )

        tables_meta: dict[str, Any] = {
            "event_table": {
                "files": [f"part-{day}.parquet"],
                "order": manifest.tables["event_table"].order,
                "tie_order": manifest.tables["event_table"].tie_order,
                "num_rows": event_count,
                "columns": [list(c) for c in manifest.tables["event_table"].columns],
            }
        }

        for table_name in ("file_node_table", "netflow_node_table", "subject_node_table"):
            tmeta = manifest.tables[table_name]
            join_col = "hash_id" if "hash_id" in tmeta.column_names else "node_uuid"
            src_paths = [
                f"'{(dataset_dir / table_name / fname).as_posix()}'" for fname in tmeta.files
            ]
            out_node = target_dir / table_name / "part-00000.parquet"
            con.execute(
                f"""
                COPY (
                    SELECT n.*
                    FROM read_parquet([{", ".join(src_paths)}]) n
                    INNER JOIN fixture_node_ids u ON n.{join_col} = u.node_id
                ) TO '{out_node.as_posix()}' (FORMAT PARQUET)
                """
            )
            node_count_row = con.execute(
                f"SELECT count(*)::BIGINT FROM read_parquet('{out_node.as_posix()}')"
            ).fetchone()
            node_count = int(node_count_row[0]) if node_count_row else 0
            tables_meta[table_name] = {
                "files": ["part-00000.parquet"],
                "order": tmeta.order,
                "num_rows": node_count,
                "columns": [list(c) for c in tmeta.columns],
            }
    finally:
        con.close()
        tmp_dir = target_dir / ".duckdb_tmp"
        if tmp_dir.is_dir():
            for child in tmp_dir.iterdir():
                if child.is_file():
                    child.unlink()
            tmp_dir.rmdir()

    fixture_manifest = {
        "format_version": manifest.format_version,
        "database": f"{dataset}",
        "source": f"real_slice:{dataset}:{day}:limit={max_events}",
        "collation": manifest.collation,
        "exported_at": manifest.exported_at,
        "tables": tables_meta,
    }
    (target_dir / "manifest.json").write_text(
        json.dumps(fixture_manifest, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"[fixture] wrote {target_dir} ({event_count} events)", flush=True)
    return target_dir


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Extract a real dataset slice fixture.")
    parser.add_argument("--dataset", default="cadets_e3", help="Dataset folder name.")
    parser.add_argument("--day", default="2018-04-06", help="UTC partition day (YYYY-MM-DD).")
    parser.add_argument("--max-events", type=int, default=20000, help="Max events to copy.")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--output-dir", type=Path, default=Path("tests/fixtures"))
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        make_fixture(
            args.dataset,
            args.day,
            args.max_events,
            data_dir=args.data_dir,
            output_dir=args.output_dir,
        )
    except Exception as exc:
        print(f"[error] {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
