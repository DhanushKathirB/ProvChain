"""Command-line interface for ProvChain.

Implements ``version``, ``config validate``, and Phase 2 ``data`` commands
(``download``, ``validate``, ``profile``). Stage commands scheduled for
Phases 3-8 raise ``NotImplementedError`` with a clear phase reference.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Annotated

import typer

from provchain import __version__
from provchain.config import ConfigError, config_hash, load_config
from provchain.data.ground_truth import GroundTruthAmbiguityError, load_and_join_ground_truth
from provchain.data.manifest import ManifestError, load_manifest, validate_manifest
from provchain.data.quality import build_quality_report, write_quality_report
from provchain.data.schema import (
    SchemaError,
    discover_schema,
    verify_edge_direction,
    write_schema_config,
)
from provchain.data.views import open_duckdb, register_dataset_views

app = typer.Typer(
    name="provchain",
    help="Explainable attack-chain mining on whole-system provenance graphs.",
    no_args_is_help=True,
)
config_app = typer.Typer(help="Validate and inspect configuration files.", no_args_is_help=True)
data_app = typer.Typer(
    help="Dataset acquisition, profiling, and validation (Phase 2).",
    no_args_is_help=True,
)

app.add_typer(config_app, name="config")
app.add_typer(data_app, name="data")

_HF_FOLDER_MAP: dict[str, str] = {
    "optc_h051": "optc_051",
    "optc_h201": "optc_201",
    "optc_h501": "optc_501",
}


def _resolve_dataset_folder(dataset: str) -> str:
    key = dataset.lower()
    return _HF_FOLDER_MAP.get(key, key)


def _not_implemented(stage: str, phase: str) -> None:
    """Raise a consistent NotImplementedError for stages not yet implemented.

    Args:
        stage: Human-readable CLI stage name.
        phase: Target implementation phase from docs/MASTER_SPEC.md.

    Raises:
        NotImplementedError: Always raised with an explicit phase reference.

    Complexity:
        O(1) time and space.
    """
    raise NotImplementedError(
        f"Stage '{stage}' is not yet implemented (scheduled for {phase} of docs/MASTER_SPEC.md)."
    )


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


@app.command("version")
def version_cmd() -> None:
    """Print the installed ProvChain version."""
    typer.echo(f"provchain {__version__}")


@config_app.command("validate")
def config_validate_cmd(
    path: Annotated[
        Path,
        typer.Argument(help="Path to a YAML configuration file."),
    ] = Path("configs/default.yaml"),
) -> None:
    """Validate a YAML configuration file and print its canonical SHA-256 hash."""
    try:
        cfg = load_config(path)
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"OK config_hash={config_hash(cfg)}")


@data_app.command(
    "download",
    context_settings={"allow_extra_args": False, "ignore_unknown_options": False},
)
def data_download_cmd(
    datasets: Annotated[
        list[str] | None,
        typer.Option(
            "--datasets",
            help="First dataset name (additional names may follow as positional args).",
        ),
    ] = None,
    extra_datasets: Annotated[
        list[str] | None,
        typer.Argument(help="Additional dataset names to download from pidsmaker/datasets."),
    ] = None,
    data_dir: Annotated[
        Path,
        typer.Option("--data-dir", help="Base data directory."),
    ] = Path("data"),
    fetch_gt: Annotated[
        bool,
        typer.Option("--fetch-gt/--no-fetch-gt", help="Also fetch PIDSMaker ground truth."),
    ] = True,
) -> None:
    """Download datasets and ground-truth metadata (idempotent, resumable)."""
    all_datasets: list[str] = []
    if datasets:
        all_datasets.extend(datasets)
    if extra_datasets:
        all_datasets.extend(extra_datasets)
    if not all_datasets:
        typer.echo("ERROR: provide at least one dataset name via --datasets.", err=True)
        raise typer.Exit(code=2)

    repo_root = Path(__file__).resolve().parents[2]
    download_script = repo_root / "scripts" / "download_data.py"
    gt_script = repo_root / "scripts" / "fetch_ground_truth.py"

    cmd_dl = [sys.executable, str(download_script), "--data-dir", str(data_dir), "--datasets"]
    cmd_dl.extend(all_datasets)
    proc_dl = subprocess.run(cmd_dl, check=False)
    if proc_dl.returncode != 0:
        raise typer.Exit(code=proc_dl.returncode)

    if fetch_gt:
        cmd_gt = [sys.executable, str(gt_script), "--data-dir", str(data_dir), "--datasets"]
        cmd_gt.extend(all_datasets)
        proc_gt = subprocess.run(cmd_gt, check=False)
        if proc_gt.returncode != 0:
            raise typer.Exit(code=proc_gt.returncode)


@data_app.command("validate")
def data_validate_cmd(
    dataset: Annotated[str, typer.Argument(help="Dataset name to validate.")],
    data_dir: Annotated[Path, typer.Option("--data-dir")] = Path("data"),
    config: Annotated[Path, typer.Option("--config")] = Path("configs/default.yaml"),
    schema_out_dir: Annotated[Path, typer.Option("--schema-out-dir")] = Path("configs/datasets"),
    skip_order: Annotated[
        bool,
        typer.Option("--skip-order", help="Skip full event sort-order scan."),
    ] = False,
) -> None:
    """Validate manifest, Parquet counts, ordering, schema, edge direction, and GT join."""
    _configure_logging()
    folder = _resolve_dataset_folder(dataset)
    dataset_dir = data_dir / "raw" / folder
    gt_dir = data_dir / "ground_truth" / folder
    cfg = load_config(config)

    tmp_dir = Path("artifacts") / folder / ".duckdb_tmp"
    con = open_duckdb(
        memory_limit=cfg.runtime.duckdb_memory_limit,
        temp_dir=tmp_dir,
        threads=cfg.runtime.workers,
    )
    try:
        manifest = load_manifest(dataset_dir)
        schema_cfg = discover_schema(manifest)
        val_report = validate_manifest(dataset_dir, con, check_order=not skip_order)
        register_dataset_views(con, dataset_dir, manifest, schema_cfg)
        dir_checks = verify_edge_direction(con)

        schema_path = write_schema_config(schema_cfg, schema_out_dir / f"{folder}.yaml")
        gt_summary: dict[str, object] | None = None
        if (gt_dir / "config.json").is_file():
            gt = load_and_join_ground_truth(gt_dir, con, fail_on_ambiguity=True)
            gt_summary = gt.join_report.to_dict()

        payload = {
            "dataset": val_report.dataset,
            "manifest_hash": val_report.manifest_hash,
            "ok": val_report.ok,
            "schema_config": schema_path.as_posix(),
            "tables": {
                name: {
                    "manifest_rows": t.manifest_rows,
                    "parquet_rows": t.parquet_rows,
                    "num_files": t.num_files,
                    "columns_match": t.columns_match,
                    "missing_columns": list(t.missing_columns),
                    "extra_columns": list(t.extra_columns),
                }
                for name, t in val_report.tables.items()
            },
            "order": {
                "declared_order": val_report.order.declared_order,
                "declared_tie_order": val_report.order.declared_tie_order,
                "checked_files": val_report.order.checked_files,
                "out_of_order_timestamps": val_report.order.out_of_order_timestamps,
                "cross_file_timestamp_inversions": val_report.order.cross_file_timestamp_inversions,
                "out_of_order_tie_uuids": val_report.order.out_of_order_tie_uuids,
            },
            "edge_direction_checks": [
                {
                    "operation": c.operation,
                    "expected": f"{c.expected_src_type}->{c.expected_dst_type}",
                    "total_checked": c.total_checked,
                    "matching_count": c.matching_count,
                    "reversed_count": c.reversed_count,
                    "other_count": c.other_count,
                    "confirmed": c.confirmed,
                }
                for c in dir_checks
            ],
            "ground_truth": gt_summary,
        }
        typer.echo(json.dumps(payload, indent=2))
        if not val_report.ok:
            raise typer.Exit(code=1)
    except (ManifestError, SchemaError, GroundTruthAmbiguityError, ConfigError) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    finally:
        con.close()


@data_app.command("profile")
def data_profile_cmd(
    dataset: Annotated[str, typer.Argument(help="Dataset name to profile.")],
    data_dir: Annotated[Path, typer.Option("--data-dir")] = Path("data"),
    config: Annotated[Path, typer.Option("--config")] = Path("configs/default.yaml"),
    output_dir: Annotated[Path | None, typer.Option("--output-dir")] = None,
) -> None:
    """Generate JSON and Markdown data-quality reports for a downloaded dataset."""
    _configure_logging()
    folder = _resolve_dataset_folder(dataset)
    dataset_dir = data_dir / "raw" / folder
    gt_dir = data_dir / "ground_truth" / folder
    cfg = load_config(config)
    target_out = output_dir if output_dir is not None else Path("artifacts") / folder / "profile"

    tmp_dir = Path("artifacts") / folder / ".duckdb_tmp"
    con = open_duckdb(
        memory_limit=cfg.runtime.duckdb_memory_limit,
        temp_dir=tmp_dir,
        threads=cfg.runtime.workers,
    )
    try:
        manifest = load_manifest(dataset_dir)
        schema_cfg = discover_schema(manifest)
        write_schema_config(schema_cfg, Path("configs/datasets") / f"{folder}.yaml")
        report = build_quality_report(
            con,
            dataset_dir,
            gt_dir=gt_dir if (gt_dir / "config.json").is_file() else None,
            manifest=manifest,
            schema_cfg=schema_cfg,
            fail_on_gt_ambiguity=True,
        )
        json_path, md_path = write_quality_report(report, target_out)
        typer.echo(
            json.dumps(
                {
                    "dataset": report.dataset,
                    "manifest_hash": report.manifest_hash,
                    "report_json": json_path.as_posix(),
                    "report_md": md_path.as_posix(),
                    "unk_rates": {
                        cls_name: {
                            "unk_rate": report.abstraction[cls_name]["unk_rate"],
                            "unk_flagged": report.abstraction[cls_name]["unk_flagged"],
                            "vocabulary_size": report.abstraction[cls_name]["vocabulary_size"],
                        }
                        for cls_name in ("subject", "file", "netflow")
                    },
                    "orphan_rate": report.orphan_rate,
                    "duplicate_rate": report.duplicate_rate,
                    "gt_match_rate": (
                        report.ground_truth["match_rate"] if report.ground_truth else None
                    ),
                },
                indent=2,
            )
        )
    except (ManifestError, SchemaError, GroundTruthAmbiguityError, ConfigError) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    finally:
        con.close()


@app.command("run")
def run_cmd(
    dataset: Annotated[str, typer.Option("--dataset", help="Dataset name to process.")],
    config: Annotated[
        Path,
        typer.Option("--config", help="Path to YAML configuration file."),
    ] = Path("configs/default.yaml"),
    limit_days: Annotated[
        int | None,
        typer.Option(
            "--limit-days",
            help="Cap training days to N (calibrates on 1 val day, scores 1 test day).",
        ),
    ] = None,
    data_dir: Annotated[Path, typer.Option("--data-dir", help="Base data directory.")] = Path(
        "data"
    ),
    artifacts_dir: Annotated[
        Path,
        typer.Option("--artifacts-dir", help="Output artifacts directory."),
    ] = Path("artifacts"),
    run_id: Annotated[
        str | None,
        typer.Option("--run-id", help="Optional explicit run identifier."),
    ] = None,
) -> None:
    """Run the end-to-end mining, scoring, chaining, and summarisation pipeline."""
    from provchain.pipeline import run_pipeline

    _configure_logging()
    folder = _resolve_dataset_folder(dataset)
    dataset_dir = data_dir / "raw" / folder
    gt_dir = data_dir / "ground_truth" / folder
    registry_path = artifacts_dir / "registry.duckdb"
    try:
        cfg = load_config(config)
        out = run_pipeline(
            folder,
            cfg,
            dataset_dir=dataset_dir,
            gt_dir=gt_dir,
            artifacts_dir=artifacts_dir,
            registry_path=registry_path,
            run_id=run_id,
            limit_days=limit_days,
        )
    except (ConfigError, ManifestError, SchemaError, FileNotFoundError, ValueError) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(
        json.dumps(
            {
                "run_id": out.run_id,
                "dataset": out.dataset,
                "artifacts_dir": out.artifacts_dir.as_posix(),
                "registry_path": out.registry_path.as_posix(),
                "config_hash": out.config_hash,
                "data_manifest_hash": out.data_manifest_hash,
                "motif_catalogue_sha256": out.motif_catalogue_sha256,
                "alerts_json_sha256": out.alerts_json_sha256,
                "total_motifs": out.total_motifs,
                "total_alerts": out.total_alerts,
                "total_chains": out.total_chains,
                "reason_completeness": out.reason_completeness,
            },
            indent=2,
        )
    )


@app.command("api")
def api_cmd(
    host: Annotated[str, typer.Option("--host", help="Bind host address.")] = "0.0.0.0",
    port: Annotated[int, typer.Option("--port", help="Bind port.")] = 8000,
) -> None:
    """Start the FastAPI backend server (Phase 4)."""
    del host, port
    _not_implemented("api", "Phase 4")


@app.command("stream")
def stream_cmd(
    dataset: Annotated[str, typer.Option("--dataset", help="Dataset name to replay.")],
    config: Annotated[
        Path,
        typer.Option("--config", help="Path to YAML configuration file."),
    ] = Path("configs/default.yaml"),
) -> None:
    """Replay events in event-time order through the bounded-state engine (Phase 6)."""
    del dataset, config
    _not_implemented("stream", "Phase 6")


@app.command("eval")
def eval_cmd(
    dataset: Annotated[str, typer.Option("--dataset", help="Dataset name to evaluate.")],
    all_methods: Annotated[
        bool,
        typer.Option("--all-methods", help="Evaluate ProvChain, baselines, and ablations."),
    ] = False,
) -> None:
    """Run evaluation protocols, baselines, and ablations (Phase 7)."""
    del dataset, all_methods
    _not_implemented("eval", "Phase 7")


@app.command("report")
def report_cmd(
    output_dir: Annotated[
        Path,
        typer.Option("--output-dir", help="Directory for generated reports and figures."),
    ] = Path("docs"),
) -> None:
    """Generate tables, figures, and reports from the results registry (Phase 7/8)."""
    del output_dir
    _not_implemented("report", "Phase 7/8")


if __name__ == "__main__":
    app()
