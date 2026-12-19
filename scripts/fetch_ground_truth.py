"""Fetch ground-truth labels and split configs from ubc-provenance/PIDSMaker (Phase 2).

Shallow-clones ``ubc-provenance/PIDSMaker`` into ``third_party/PIDSMaker`` (git-ignored),
extracts dataset split/attack-window metadata safely via ``ast`` (without executing
third-party code), copies the active Orthrus ground-truth CSV files into
``data/ground_truth/<dataset>/``, and writes ``PROVENANCE.md`` recording the exact
commit hash and file SHA-256 digests.

Usage:
    python scripts/fetch_ground_truth.py --datasets cadets_e3 theia_e3
"""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

PIDSMAKER_REPO_URL = "https://github.com/ubc-provenance/PIDSMaker.git"

# Map lowercase ProvChain names to PIDSMaker DATASET_DEFAULT_CONFIG keys.
PIDSMAKER_KEYS: dict[str, str] = {
    "cadets_e3": "CADETS_E3",
    "theia_e3": "THEIA_E3",
    "clearscope_e3": "CLEARSCOPE_E3",
    "optc_h051": "optc_h051",
    "optc_h201": "optc_h201",
    "optc_h501": "optc_h501",
    "optc_051": "optc_h051",
    "optc_201": "optc_h201",
    "optc_501": "optc_h501",
    "theia_e5": "THEIA_E5",
    "clearscope_e5": "CLEARSCOPE_E5",
    "atlasv2_edr": "ATLASV2_EDR",
}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_pidsmaker_clone(clone_dir: Path) -> str:
    """Ensure ``third_party/PIDSMaker`` exists as a shallow clone and return HEAD commit."""
    if not (clone_dir / ".git").exists():
        clone_dir.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", "--depth", "1", PIDSMAKER_REPO_URL, str(clone_dir)],
            check=True,
        )
    proc = subprocess.run(
        ["git", "-C", str(clone_dir), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _safe_eval_node(node: ast.AST) -> Any:
    """Safely evaluate constant expressions and ``_date_range(start, end)`` calls."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_safe_eval_node(elt) for elt in node.elts]
    if isinstance(node, ast.Dict):
        return {
            _safe_eval_node(k): _safe_eval_node(v)
            for k, v in zip(node.keys, node.values, strict=True)
            if k is not None
        }
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_date_range"
        and len(node.args) == 2
    ):
        start = dt.date.fromisoformat(str(_safe_eval_node(node.args[0])))
        end = dt.date.fromisoformat(str(_safe_eval_node(node.args[1])))
        return [str(start + dt.timedelta(days=i)) for i in range((end - start).days + 1)]
    raise ValueError(f"Unsupported AST expression in PIDSMaker config: {ast.dump(node)}")


def load_pidsmaker_dataset_config(config_py: Path, dataset_key: str) -> dict[str, Any]:
    """Parse ``DATASET_DEFAULT_CONFIG[dataset_key]`` from PIDSMaker's ``config.py`` via AST.

    Args:
        config_py: Path to ``third_party/PIDSMaker/pidsmaker/config/config.py``.
        dataset_key: Exact key inside ``DATASET_DEFAULT_CONFIG``.

    Returns:
        Dictionary with split dates, timezone, ground-truth paths, and attack windows.

    Complexity:
        O(S) in the AST size of ``config.py``.
    """
    tree = ast.parse(config_py.read_text(encoding="utf-8"), filename=str(config_py))
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and any(
                isinstance(t, ast.Name) and t.id == "DATASET_DEFAULT_CONFIG" for t in stmt.targets
            )
            and isinstance(stmt.value, ast.Dict)
        ):
            for key_node, val_node in zip(stmt.value.keys, stmt.value.values, strict=True):
                if key_node is not None and _safe_eval_node(key_node) == dataset_key:
                    result = _safe_eval_node(val_node)
                    if not isinstance(result, dict):
                        raise ValueError(f"Expected dict for {dataset_key} in {config_py}")
                    return result
    raise KeyError(f"Dataset key {dataset_key!r} not found in {config_py}")


def fetch_ground_truth_for_dataset(
    dataset: str,
    *,
    clone_dir: Path,
    data_dir: Path,
    commit_hash: str,
) -> Path:
    """Copy Orthrus ground-truth CSVs and write ``config.json`` + ``PROVENANCE.md``."""
    ds_lower = dataset.lower()
    if ds_lower not in PIDSMAKER_KEYS:
        allowed = ", ".join(sorted(PIDSMAKER_KEYS))
        raise ValueError(f"Unsupported dataset {dataset!r}. Allowed: {allowed}")

    pidsmaker_key = PIDSMAKER_KEYS[ds_lower]
    cfg_py = clone_dir / "pidsmaker" / "config" / "config.py"
    raw_cfg = load_pidsmaker_dataset_config(cfg_py, pidsmaker_key)

    gt_source_root = clone_dir / "ground_truth" / "orthrus"
    dest_dir = data_dir / "ground_truth" / str(raw_cfg["database"])
    dest_dir.mkdir(parents=True, exist_ok=True)

    rel_paths: list[str] = list(raw_cfg.get("ground_truth_relative_path", []))
    copied_files: list[dict[str, str]] = []
    for rel in rel_paths:
        src = gt_source_root / rel
        if not src.is_file():
            raise FileNotFoundError(f"Missing ground-truth file in PIDSMaker clone: {src}")
        dst = dest_dir / Path(rel).name
        shutil.copy2(src, dst)
        copied_files.append(
            {
                "source_relative_path": f"ground_truth/orthrus/{rel}",
                "local_filename": dst.name,
                "sha256": _sha256_file(dst),
            }
        )

    # Also copy orthrus readme for audit context if present.
    readme_src = gt_source_root / "readme.md"
    if readme_src.is_file():
        shutil.copy2(readme_src, dest_dir / "orthrus_readme.md")

    extracted_cfg: dict[str, Any] = {
        "dataset": str(raw_cfg["database"]),
        "pidsmaker_key": pidsmaker_key,
        "pidsmaker_repo": PIDSMAKER_REPO_URL,
        "pidsmaker_commit": commit_hash,
        "ground_truth_convention": "orthrus",
        "schema": raw_cfg.get("schema"),
        "timezone": raw_cfg.get("timezone"),
        "start_date": raw_cfg.get("start_date"),
        "end_date": raw_cfg.get("end_date"),
        "train_dates": list(raw_cfg.get("train_dates", [])),
        "val_dates": list(raw_cfg.get("val_dates", [])),
        "test_dates": list(raw_cfg.get("test_dates", [])),
        "unused_dates": list(raw_cfg.get("unused_dates", [])),
        "ground_truth_files": copied_files,
        "attack_to_time_window": [
            {
                "source_relative_path": f"ground_truth/orthrus/{entry[0]}",
                "local_filename": Path(entry[0]).name,
                "start_local": entry[1],
                "end_local": entry[2],
                "timezone": raw_cfg.get("timezone"),
            }
            for entry in raw_cfg.get("attack_to_time_window", [])
        ],
    }

    (dest_dir / "config.json").write_text(
        json.dumps(extracted_cfg, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    fetched_at = dt.datetime.now(dt.UTC).isoformat()
    lines = [
        f"# Ground-Truth Provenance: `{extracted_cfg['dataset']}`",
        "",
        f"- **Source Repository**: `{PIDSMAKER_REPO_URL}`",
        f"- **Commit Hash**: `{commit_hash}`",
        f"- **PIDSMaker Dataset Key**: `{pidsmaker_key}`",
        "- **Label Convention**: `orthrus` (read-only node-level labels; Jiang et al. / Orthrus)",
        f"- **Config Source**: `pidsmaker/config/config.py` (SHA-256: `{_sha256_file(cfg_py)}`)",
        f"- **Fetched At (UTC)**: `{fetched_at}`",
        f"- **Window Timezone**: `{extracted_cfg['timezone']}`",
        "",
        "## Copied Ground-Truth Files",
        "",
        "| Local File | Source Path | SHA-256 |",
        "| --- | --- | --- |",
    ]
    for item in copied_files:
        lines.append(
            f"| `{item['local_filename']}` | `{item['source_relative_path']}` "
            f"| `{item['sha256']}` |"
        )
    lines.extend(
        [
            "",
            "> Note: Ground truth is read-only (Rule 14). Any edge-level labels derived from these "
            "node sets must be explicitly marked `DERIVED`.",
            "",
        ]
    )
    (dest_dir / "PROVENANCE.md").write_text("\n".join(lines), encoding="utf-8")
    ds_name = extracted_cfg["dataset"]
    print(
        f"[ground-truth] {ds_name}: copied {len(copied_files)} files -> {dest_dir}",
        flush=True,
    )
    return dest_dir


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch ground-truth labels and split metadata from ubc-provenance/PIDSMaker."
    )
    parser.add_argument(
        "--datasets",
        nargs="+",
        required=True,
        help="Explicit dataset names (e.g., cadets_e3 theia_e3).",
    )
    parser.add_argument(
        "--clone-dir",
        type=Path,
        default=Path("third_party/PIDSMaker"),
        help="Local git-ignored clone directory for PIDSMaker.",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path("data"),
        help="Base data directory (default: data).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for fetching ground-truth labels and provenance metadata."""
    args = _parse_args(argv)
    try:
        commit_hash = ensure_pidsmaker_clone(args.clone_dir)
        for name in args.datasets:
            fetch_ground_truth_for_dataset(
                name,
                clone_dir=args.clone_dir,
                data_dir=args.data_dir,
                commit_hash=commit_hash,
            )
    except Exception as exc:
        print(f"[error] {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
