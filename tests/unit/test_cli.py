"""Unit tests for the ProvChain Typer CLI (Phase 2)."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from provchain.cli import app

runner = CliRunner()
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "configs" / "default.yaml"


def test_help_lists_all_stages() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for token in ("version", "config", "data", "run", "api", "stream", "eval", "report"):
        assert token in result.output


def test_data_help_lists_subcommands() -> None:
    result = runner.invoke(app, ["data", "--help"])
    assert result.exit_code == 0
    for token in ("download", "profile", "validate"):
        assert token in result.output


def test_version_command() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.output.strip().startswith("provchain ")


def test_config_validate_succeeds_for_default() -> None:
    result = runner.invoke(app, ["config", "validate", str(DEFAULT_CONFIG_PATH)])
    assert result.exit_code == 0
    assert "OK config_hash=" in result.output


def test_config_validate_fails_for_missing_file(tmp_path: Path) -> None:
    result = runner.invoke(app, ["config", "validate", str(tmp_path / "missing.yaml")])
    assert result.exit_code == 1
    assert "not found" in result.output


@pytest.mark.parametrize(
    ("args", "expected_phase"),
    [
        (["api"], "Phase 4"),
        (["stream", "--dataset", "cadets_e3"], "Phase 6"),
        (["eval", "--dataset", "cadets_e3"], "Phase 7"),
        (["report"], "Phase 7/8"),
    ],
)
def test_unbuilt_stages_raise_not_implemented(args: list[str], expected_phase: str) -> None:
    result = runner.invoke(app, args)
    assert isinstance(result.exception, NotImplementedError)
    assert expected_phase in str(result.exception)


def test_run_fails_cleanly_for_missing_dataset(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "run",
            "--dataset",
            "missing_ds",
            "--data-dir",
            str(tmp_path / "data"),
            "--artifacts-dir",
            str(tmp_path / "artifacts"),
        ],
    )
    assert result.exit_code == 1
    assert "ERROR:" in result.output
