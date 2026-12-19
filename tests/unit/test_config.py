"""Unit tests for ProvChain configuration loading, validation, and hashing."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml

from provchain.config import (
    ConfigError,
    config_hash,
    load_config,
    parse_memory_limit_bytes,
)

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "configs" / "default.yaml"


def _write_yaml(tmp_path: Path, payload: dict[str, Any], name: str = "cfg.yaml") -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return path


def _load_default_dict() -> dict[str, Any]:
    raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def test_load_default_config_matches_spec() -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH)

    assert cfg.window.width_s == 300
    assert cfg.window.histogram_width_s == 900
    assert cfg.motifs.min_support_frac == 0.01
    assert cfg.motifs.min_support_abs == 5
    assert cfg.motifs.max_len_seq == 6
    assert cfg.motifs.gap_s == 60
    assert cfg.motifs.max_edges_graph == 4
    assert cfg.motifs.max_nodes_graph == 4
    assert cfg.motifs.span_s == 60
    assert cfg.motifs.fanout_cap == 50
    assert cfg.motifs.max_patterns_per_type == 5000
    assert cfg.motifs.min_days == 2
    assert cfg.motifs.closed_only is True
    assert cfg.scoring.alpha == 0.5
    assert cfg.scoring.lambda_novelty == 1.0
    assert cfg.scoring.sparse_type_min_units == 20
    assert cfg.scoring.sparse_type_penalty == 1.0
    assert cfg.scoring.aggregation == "max"
    assert cfg.calibration.budgets == [5, 10, 25, 50, 100, 250]
    assert cfg.calibration.default_budget == 25
    assert cfg.chains.depth == 5
    assert cfg.chains.max_span_s == 3600
    assert cfg.chains.beta == 2.0
    assert cfg.chains.hub_label_frac == 0.20
    assert cfg.chains.hub_degree_pct == 99.9
    assert cfg.chains.min_alerts == 2
    assert cfg.chains.top_k == 20
    assert cfg.chains.max_expanded_nodes == 5000
    assert cfg.runtime.seed == 0
    assert cfg.runtime.duckdb_memory_limit == "8GB"
    assert cfg.runtime.workers == 4


def test_config_hash_is_deterministic_and_sensitive(tmp_path: Path) -> None:
    cfg_a = load_config(DEFAULT_CONFIG_PATH)
    cfg_b = load_config(DEFAULT_CONFIG_PATH)
    assert config_hash(cfg_a) == config_hash(cfg_b)
    assert len(config_hash(cfg_a)) == 64

    modified = deepcopy(_load_default_dict())
    modified["runtime"]["seed"] = 1
    cfg_c = load_config(_write_yaml(tmp_path, modified))
    assert config_hash(cfg_c) != config_hash(cfg_a)


def test_missing_file_raises_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "does_not_exist.yaml")


def test_invalid_yaml_syntax_raises_config_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("window: [unclosed\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="Invalid YAML"):
        load_config(bad)


def test_non_mapping_root_raises_config_error(tmp_path: Path) -> None:
    bad = tmp_path / "list.yaml"
    bad.write_text("- 1\n- 2\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="YAML mapping"):
        load_config(bad)


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        ("window", "width_s", 0),
        ("window", "width_s", -10),
        ("window", "width_s", True),
        ("window", "extra_field", 1),
        ("motifs", "min_support_frac", 0.0),
        ("motifs", "min_support_frac", 1.5),
        ("motifs", "min_support_abs", 0),
        ("motifs", "max_nodes_graph", 1),
        ("motifs", "max_nodes_graph", 6),
        ("motifs", "fanout_cap", 0),
        ("scoring", "alpha", 0.0),
        ("scoring", "lambda_novelty", -0.1),
        ("scoring", "aggregation", "median"),
        ("calibration", "budgets", []),
        ("calibration", "budgets", [10, 5]),
        ("calibration", "budgets", [5, 5, 10]),
        ("calibration", "budgets", [0, 5]),
        ("calibration", "default_budget", 99),
        ("chains", "hub_label_frac", 0.0),
        ("chains", "hub_label_frac", 1.2),
        ("chains", "hub_degree_pct", 100.1),
        ("chains", "depth", 0),
        ("runtime", "seed", -1),
        ("runtime", "workers", 0),
        ("runtime", "duckdb_memory_limit", "8G"),
        ("runtime", "duckdb_memory_limit", "0GB"),
        ("runtime", "duckdb_memory_limit", "fast"),
    ],
)
def test_invalid_parameters_rejected(
    tmp_path: Path,
    section: str,
    key: str,
    value: Any,
) -> None:
    payload = deepcopy(_load_default_dict())
    payload[section][key] = value
    with pytest.raises(ConfigError, match="Invalid configuration"):
        load_config(_write_yaml(tmp_path, payload))


def test_unknown_top_level_section_rejected(tmp_path: Path) -> None:
    payload = deepcopy(_load_default_dict())
    payload["unknown"] = {"x": 1}
    with pytest.raises(ConfigError, match="Invalid configuration"):
        load_config(_write_yaml(tmp_path, payload))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("512B", 512),
        ("4KB", 4_000),
        ("8GB", 8_000_000_000),
        ("2GiB", 2 * 1024**3),
    ],
)
def test_parse_memory_limit_bytes(raw: str, expected: int) -> None:
    assert parse_memory_limit_bytes(raw) == expected


def test_parse_memory_limit_bytes_rejects_invalid() -> None:
    with pytest.raises(ConfigError, match="Invalid memory limit"):
        parse_memory_limit_bytes("8gb")
