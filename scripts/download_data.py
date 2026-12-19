"""Idempotent, resumable dataset downloader from pidsmaker/datasets (Phase 2).

Downloads requested dataset folders using ``huggingface_hub.snapshot_download``
and verifies every table's Parquet metadata row count against ``manifest.json``.
Supports an optional ``HF_TOKEN`` environment variable.

Usage:
    python scripts/download_data.py --datasets cadets_e3 theia_e3
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
from huggingface_hub import snapshot_download

REPO_ID = "pidsmaker/datasets"

# HF folder names differ from PIDSMaker logical names for OpTC hosts.
HF_FOLDER_ALIASES: dict[str, str] = {
    "cadets_e3": "cadets_e3",
    "theia_e3": "theia_e3",
    "clearscope_e3": "clearscope_e3",
    "optc_h051": "optc_051",
    "optc_h201": "optc_201",
    "optc_h501": "optc_501",
    "optc_051": "optc_051",
    "optc_201": "optc_201",
    "optc_501": "optc_501",
    "theia_e5": "theia_e5",
    "clearscope_e5": "clearscope_e5",
    "atlasv2_edr": "atlasv2_edr",
}


def resolve_hf_folder(dataset: str) -> str:
    """Resolve a dataset name to its Hugging Face repository folder name.

    Args:
        dataset: Case-insensitive logical dataset name.

    Returns:
        Folder name inside ``pidsmaker/datasets``.

    Raises:
        ValueError: If the dataset name is not in the allowed scope.

    Complexity:
        O(1) time and space.
    """
    key = dataset.lower()
    if key not in HF_FOLDER_ALIASES:
        allowed = ", ".join(sorted(HF_FOLDER_ALIASES))
        raise ValueError(f"Unsupported dataset {dataset!r}. Allowed: {allowed}")
    return HF_FOLDER_ALIASES[key]


def verify_manifest_row_counts(dataset_dir: Path) -> dict[str, Any]:
    """Verify Parquet footer row counts match ``manifest.json`` for every table.

    Args:
        dataset_dir: Path to downloaded dataset directory containing ``manifest.json``.

    Returns:
        Dictionary mapping table name to manifest and Parquet row counts.

    Raises:
        FileNotFoundError: If ``manifest.json`` or any listed Parquet file is missing.
        ValueError: If row counts do not match.

    Complexity:
        O(F) time where F is the number of Parquet files (reads metadata footers only).
    """
    manifest_path = dataset_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing manifest.json at {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    tables = manifest.get("tables")
    if not isinstance(tables, dict):
        raise ValueError(f"manifest.json missing 'tables' object in {manifest_path}")

    summary: dict[str, Any] = {}
    for table_name, table_meta in tables.items():
        expected_rows = int(table_meta["num_rows"])
        actual_rows = 0
        files: list[str] = list(table_meta["files"])
        for filename in files:
            parquet_path = dataset_dir / table_name / filename
            if not parquet_path.is_file():
                raise FileNotFoundError(f"Missing Parquet file: {parquet_path}")
            actual_rows += pq.read_metadata(parquet_path).num_rows

        summary[table_name] = {
            "manifest_rows": expected_rows,
            "parquet_rows": actual_rows,
            "num_files": len(files),
        }
        if actual_rows != expected_rows:
            raise ValueError(
                f"Row count mismatch for {dataset_dir.name}.{table_name}: "
                f"manifest={expected_rows}, parquet={actual_rows}"
            )
    return summary


def download_datasets(
    datasets: list[str],
    data_dir: Path,
    *,
    token: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Download datasets idempotently into ``<data_dir>/raw/<hf_folder>``.

    Args:
        datasets: Explicit list of dataset names to download.
        data_dir: Base data directory (default ``data``).
        token: Optional Hugging Face token; falls back to ``HF_TOKEN`` env var.

    Returns:
        Mapping of dataset name to row-count verification summary.

    Complexity:
        O(D) network transfers plus O(F) Parquet footer metadata checks.
    """
    resolved_token = token if token is not None else (os.environ.get("HF_TOKEN") or None)
    raw_dir = data_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    results: dict[str, dict[str, Any]] = {}
    for name in datasets:
        folder = resolve_hf_folder(name)
        print(f"[download] {name} -> {raw_dir / folder} (repo={REPO_ID})", flush=True)
        snapshot_download(
            repo_id=REPO_ID,
            repo_type="dataset",
            local_dir=str(raw_dir),
            allow_patterns=[f"{folder}/*"],
            token=resolved_token,
        )
        summary = verify_manifest_row_counts(raw_dir / folder)
        results[folder] = summary
        print(f"[verified] {folder}: {json.dumps(summary)}", flush=True)
    return results


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download preprocessed provenance datasets from pidsmaker/datasets."
    )
    parser.add_argument(
        "--datasets",
        nargs="+",
        required=True,
        help="Explicit dataset names (e.g., cadets_e3 theia_e3).",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path("data"),
        help="Target data root directory (default: data).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for dataset downloading and manifest row-count verification."""
    args = _parse_args(argv)
    try:
        download_datasets(args.datasets, args.data_dir)
    except Exception as exc:
        print(f"[error] {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
