"""Command-line interface for ProvChain.

In Phase 1, ``version`` and ``config validate`` are fully implemented.
Pipeline stage commands scheduled for Phases 2-8 intentionally raise
``NotImplementedError`` with a clear message per Section 13 (Phase 1).
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from provchain import __version__
from provchain.config import ConfigError, config_hash, load_config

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


@data_app.command("download")
def data_download_cmd(
    datasets: Annotated[
        list[str],
        typer.Option("--datasets", help="Dataset names to download from pidsmaker/datasets."),
    ],
) -> None:
    """Download datasets and ground-truth metadata (Phase 2)."""
    del datasets
    _not_implemented("data download", "Phase 2")


@data_app.command("profile")
def data_profile_cmd(
    dataset: Annotated[str, typer.Argument(help="Dataset name to profile.")],
) -> None:
    """Generate JSON and Markdown data-quality reports (Phase 2)."""
    del dataset
    _not_implemented("data profile", "Phase 2")


@data_app.command("validate")
def data_validate_cmd(
    dataset: Annotated[str, typer.Argument(help="Dataset name to validate.")],
) -> None:
    """Validate manifest, Parquet counts, ordering, and ground-truth join (Phase 2)."""
    del dataset
    _not_implemented("data validate", "Phase 2")


@app.command("run")
def run_cmd(
    dataset: Annotated[str, typer.Option("--dataset", help="Dataset name to process.")],
    config: Annotated[
        Path,
        typer.Option("--config", help="Path to YAML configuration file."),
    ] = Path("configs/default.yaml"),
    limit_days: Annotated[
        int | None,
        typer.Option("--limit-days", help="Optional limit on number of days to process."),
    ] = None,
) -> None:
    """Run the end-to-end mining, scoring, chaining, and summarisation pipeline (Phase 3)."""
    del dataset, config, limit_days
    _not_implemented("run", "Phase 3")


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
