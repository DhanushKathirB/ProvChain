# Architecture & Engineering Decisions (ADRs)

Every deviation from `docs/MASTER_SPEC.md` and every major architectural decision is recorded here.

## ADR-001: Python 3.13 virtual environment baseline (`requires-python = ">=3.11,<3.14"`)

- **Date**: 2026-12-19 (Phase 1)
- **Context**: The host provides `python3.13` and `python3.14` (default). `uv` was not preinstalled and was installed to `~/.local/bin/uv` (`UV_NO_MODIFY_PATH=1`).
- **Decision**: Pin the project virtual environment to Python 3.13 via `uv` (`requires-python = ">=3.11,<3.14"`) to maintain compatibility with Python 3.11+ while avoiding immature wheel support on Python 3.14 for numerical and graph dependencies (`duckdb`, `pyarrow`, `python-igraph`, `scikit-learn`).
- **Consequences**: `uv` manages `.venv` cleanly and generates a reproducible `uv.lock`.

## ADR-002: Docstring-only module placeholders vs. stub functions in Phase 1

- **Date**: 2026-12-19 (Phase 1)
- **Context**: Section 5 defines the full repository file layout while Rule 1 forbids placeholder/TODO stub functions and Phase 1 states that the Typer CLI (`src/provchain/cli.py`) is the only place `NotImplementedError` stubs are tolerated.
- **Decision**: Create the full Section 5 module paths under `src/provchain/` and `scripts/` containing module-level docstrings only (stating spec responsibility and scheduled phase), with zero functions or TODO markers. Only `src/provchain/cli.py` defines stage commands raising `NotImplementedError` for unbuilt phases.
- **Consequences**: Repository matches Section 5 cleanly, passes `mypy --strict` and `ruff`, and strictly respects Rule 1.

## ADR-003: Unprivileged Docker socket access blocks local `docker compose build`

- **Date**: 2026-12-19 (Phase 1)
- **Context**: On `dk-kali`, `/var/run/docker.sock` is owned by `root:docker` (`0660`) and user `dk5` is not a member of the `docker` group.
- **Decision**: Author valid `docker/api.Dockerfile`, `docker/web.Dockerfile`, and `docker-compose.yml`, validate syntax with `docker compose config`, attempt `docker compose build`, and record the exact permission failure honestly in `docs/phase_reports/phase-1.md`. Do not alter system group membership or escalate privileges automatically.
- **Consequences**: `docker compose build` remains blocked until the user adds `dk5` to the `docker` group (or runs the command with appropriate privileges).

## ADR-004: CPU-only development host noted for Phase 7 PIDSMaker baselines

- **Date**: 2026-12-19 (Phase 1)
- **Context**: `nvidia-smi` is not installed/available on `dk-kali`. Section 15 states ProvChain itself needs no GPU; only the PIDSMaker baseline container uses a GPU.
- **Decision**: Proceed normally with CPU-based ProvChain core development. Re-check GPU availability in Phase 7; if unavailable, record GPU-dependent PIDSMaker runs as `NOT_RUN` with explicit rationale per Rule 2 and Section 8.11.
- **Consequences**: No impact on Phases 1–6 or B1/B2 baselines.

## ADR-005: `Makefile` includes Phase 6/8 target names and `web` toolchain details

- **Date**: 2026-12-19 (Phase 1)
- **Context**: Section 13 (Phase 1) lists `setup lint typecheck test api web reproduce report`; Section 15 and Phases 6/8 also reference `test-all` and `docs-check`. The `web/` package uses Vite, TypeScript strict, React 18, Tailwind CSS, TanStack Query, React Router, ESLint, and Vitest.
- **Decision**: Define all requested targets in `Makefile`. Unbuilt lifecycle targets (`api`, `reproduce`, `report`, `docs-check`) delegate to the CLI or fail loudly with an explicit non-zero exit message naming their target phase rather than pretending to succeed.
- **Consequences**: Avoids false green validations while keeping the top-level entry points stable across phases.

## ADR-006: `hash_id` is the event join key; `node_uuid` is the ground-truth join key

- **Date**: 2026-12-19 (Phase 2)
- **Context**: Inspection of the downloaded `pidsmaker/datasets` Parquet files for `cadets_e3` and `theia_e3` proved that `event_table.src_node` and `event_table.dst_node` contain SHA-256 `hash_id` values (10,000/10,000 `EVENT_READ` sample match on `hash_id` and `index_id`, 0/10,000 match on `node_uuid`), whereas the Orthrus ground-truth CSVs ship `node_uuid` (plus `index_id`). Across all three node tables, `hash_id`, `node_uuid`, and `index_id` are 100% unique (2,682,632/2,682,632 in `cadets_e3`; 1,258,362/1,258,362 in `theia_e3`).
- **Decision**: Map canonical `node_id` to `hash_id` for event/graph joins while projecting `node_uuid` separately in `all_nodes`. `load_and_join_ground_truth` joins CSV UUIDs against `all_nodes.node_uuid`, verifies `node_type` and `index_id` agreement (raising `GroundTruthAmbiguityError` on any mismatch or duplicate), and returns canonical `hash_id` values in `malicious_nodes` alongside `malicious_uuids`.
- **Consequences**: Unambiguous 1:1 mapping between raw events, node tables, and read-only Orthrus ground truth.

## ADR-007: `subject.cmd` argv[0] fallback when `subject.path` is null

- **Date**: 2026-12-19 (Phase 2)
- **Context**: Empirical scan of `cadets_e3/subject_node_table` showed `path` is null on **224,146 / 224,146 rows (100%)**, while `cmd` is populated on 100% of rows (e.g., `python2.7`, `master`, `nginx`). In `theia_e3`, both `path` and `cmd` are 0% null. Meanwhile, `cadets_e3/file_node_table` has `path` null on 2,260,767 / 2,303,164 rows (98.16%), which has no fallback column and stays `file:UNK`.
- **Decision**: Update `abstract_process` to fall back to the first whitespace-delimited token (`argv[0]`) of `cmdline` only when `path_name` is missing/null (consistent with PIDSMaker's `auto_label` precedence). Never fabricate missing file paths; leave null file paths as `file:UNK` and flag the >20% UNK rate in the data-quality report and `docs/LIMITATIONS.md`.
- **Consequences**: Process types remain informative on `CADETS_E3` (`FreeBSD`) while file-path incompleteness is measured and reported honestly.

