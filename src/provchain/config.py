"""Typed, validating configuration loader for ProvChain (Section 8.13).

Provides immutable Pydantic v2 models matching ``configs/default.yaml``,
strict rejection of unknown or invalid parameters, and deterministic
SHA-256 config hashing for run reproducibility records.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

_MEMORY_LIMIT_RE = re.compile(r"^(?P<value>[1-9]\d*)(?P<unit>B|KB|MB|GB|TB|KiB|MiB|GiB|TiB)$")


class ConfigError(ValueError):
    """Raised when a configuration file cannot be read, parsed, or validated."""


class _StrictModel(BaseModel):
    """Base configuration model forbidding unknown fields and mutation."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class WindowConfig(_StrictModel):
    """Windowing durations in seconds."""

    width_s: int = Field(gt=0)
    histogram_width_s: int = Field(gt=0)


class MotifsConfig(_StrictModel):
    """Tier A sequence and Tier B temporal subgraph motif mining parameters."""

    min_support_frac: float = Field(gt=0.0, le=1.0)
    min_support_abs: int = Field(ge=1)
    max_len_seq: int = Field(ge=1)
    gap_s: int = Field(gt=0)
    max_edges_graph: int = Field(ge=1)
    max_nodes_graph: int = Field(ge=2)
    span_s: int = Field(gt=0)
    fanout_cap: int = Field(ge=1)
    max_patterns_per_type: int = Field(ge=1)
    min_days: int = Field(ge=1)
    closed_only: bool

    @model_validator(mode="after")
    def _validate_graph_connectivity(self) -> MotifsConfig:
        # A weakly connected graph of k edges can have at most k + 1 nodes.
        if self.max_nodes_graph > self.max_edges_graph + 1:
            msg = "max_nodes_graph cannot exceed max_edges_graph + 1 for weakly connected motifs"
            raise ValueError(msg)
        return self


class ScoringConfig(_StrictModel):
    """Deviation scoring parameters (rarity, novelty, sparse-type backoff)."""

    alpha: float = Field(gt=0.0)
    lambda_novelty: float = Field(ge=0.0)
    sparse_type_min_units: int = Field(ge=1)
    sparse_type_penalty: float = Field(ge=0.0)
    aggregation: Literal["max", "top_k_mean"]


class CalibrationConfig(_StrictModel):
    """Validation-day false-positive budget calibration settings."""

    budgets: list[int] = Field(min_length=1)
    default_budget: int = Field(gt=0)

    @field_validator("budgets")
    @classmethod
    def _validate_budgets(cls, value: list[int]) -> list[int]:
        if any(budget <= 0 for budget in value):
            msg = "all calibration budgets must be positive integers"
            raise ValueError(msg)
        if len(set(value)) != len(value):
            msg = "calibration budgets must be unique"
            raise ValueError(msg)
        if value != sorted(value):
            msg = "calibration budgets must be sorted in ascending order"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def _validate_default_budget(self) -> CalibrationConfig:
        if self.default_budget not in self.budgets:
            msg = f"default_budget ({self.default_budget}) must be included in budgets"
            raise ValueError(msg)
        return self


class ChainsConfig(_StrictModel):
    """Causal chain assembly and hub-control parameters."""

    depth: int = Field(ge=1)
    max_span_s: int = Field(gt=0)
    beta: float = Field(ge=0.0)
    hub_label_frac: float = Field(gt=0.0, le=1.0)
    hub_degree_pct: float = Field(gt=0.0, le=100.0)
    min_alerts: int = Field(ge=1)
    top_k: int = Field(ge=1)
    max_expanded_nodes: int = Field(ge=1)


class RuntimeConfig(_StrictModel):
    """Determinism and execution resource limits."""

    seed: int = Field(ge=0)
    duckdb_memory_limit: str
    workers: int = Field(ge=1)

    @field_validator("duckdb_memory_limit")
    @classmethod
    def _validate_memory_limit(cls, value: str) -> str:
        if not _MEMORY_LIMIT_RE.match(value):
            msg = (
                "duckdb_memory_limit must be a positive integer followed by a size unit "
                "(B, KB, MB, GB, TB, KiB, MiB, GiB, TiB), e.g. '8GB'"
            )
            raise ValueError(msg)
        return value


class ProvChainConfig(_StrictModel):
    """Complete immutable configuration for a ProvChain run."""

    window: WindowConfig
    motifs: MotifsConfig
    scoring: ScoringConfig
    calibration: CalibrationConfig
    chains: ChainsConfig
    runtime: RuntimeConfig


def _coerce_yaml_numbers(data: Any) -> Any:
    """Reject booleans where YAML parsers preserve ints/floats and validate mapping keys."""
    if isinstance(data, dict):
        return {str(key): _coerce_yaml_numbers(val) for key, val in data.items()}
    if isinstance(data, list):
        return [_coerce_yaml_numbers(item) for item in data]
    return data


def load_config(path: Path) -> ProvChainConfig:
    """Load and strictly validate a YAML configuration file.

    Args:
        path: Filesystem path to a YAML configuration file.

    Returns:
        A validated, immutable :class:`ProvChainConfig`.

    Raises:
        ConfigError: If the file is missing, unreadable, malformed YAML,
            not a top-level mapping, or fails schema validation.

    Complexity:
        O(S) time and space in the serialized size S of the YAML document.
    """
    if not path.is_file():
        raise ConfigError(f"Configuration file not found: {path}")

    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Failed to read configuration file {path}: {exc}") from exc

    try:
        parsed = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML syntax in {path}: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ConfigError(f"Configuration root must be a YAML mapping in {path}")

    # Normalize mapping keys and delegate strict type checks to Pydantic.
    normalized = _coerce_yaml_numbers(parsed)

    try:
        return ProvChainConfig.model_validate(normalized)
    except ValidationError as exc:
        raise ConfigError(f"Invalid configuration in {path}:\n{exc}") from exc


def config_hash(config: ProvChainConfig) -> str:
    """Compute a deterministic SHA-256 digest of a validated configuration.

    Args:
        config: Validated :class:`ProvChainConfig` instance.

    Returns:
        Lowercase 64-character hexadecimal SHA-256 digest of canonical JSON.

    Complexity:
        O(S) time and space in the serialized size S of the configuration.
    """
    canonical = json.dumps(config.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_memory_limit_bytes(limit: str) -> int:
    """Convert a validated DuckDB memory limit string into bytes.

    Args:
        limit: Memory size string matching ``RuntimeConfig.duckdb_memory_limit``.

    Returns:
        Positive integer byte count using base-1000 for SI units and base-1024 for IEC units.

    Raises:
        ConfigError: If ``limit`` does not match the supported format.

    Complexity:
        O(1) time and space.
    """
    match = _MEMORY_LIMIT_RE.match(limit)
    if match is None:
        raise ConfigError(f"Invalid memory limit format: {limit!r}")
    value = int(match.group("value"))
    unit = match.group("unit")
    multipliers = {
        "B": 1,
        "KB": 1000,
        "MB": 1000**2,
        "GB": 1000**3,
        "TB": 1000**4,
        "KiB": 1024,
        "MiB": 1024**2,
        "GiB": 1024**3,
        "TiB": 1024**4,
    }
    return value * multipliers[unit]
