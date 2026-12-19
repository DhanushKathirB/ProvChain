# Repository State

## Initial Inspection (2026-12-19)

The repository directory `/home/dk5/academics/projects/provchain` was empty (no files, no `.git` history).

## Current Status (after Phase 2)

- **Active Phase**: Phase 2 complete (Dataset acquisition and data engineering)
- **Implemented**:
  - Phase 1 governance, layout, `pyproject.toml` + `uv.lock`, `config.py`, `Makefile`, Dockerfiles/compose, `web/` scaffold
  - `scripts/download_data.py`, `scripts/fetch_ground_truth.py`, `scripts/make_fixture.py`
  - `src/provchain/data/`: `manifest.py`, `schema.py`, `views.py`, `clean.py`, `abstraction.py`, `ground_truth.py`, `quality.py`
  - Discovered schema configs: `configs/datasets/cadets_e3.yaml`, `configs/datasets/theia_e3.yaml`
  - Real downloaded Tier 1 datasets (git-ignored under `data/raw/`): `cadets_e3` (`36,484,667` events), `theia_e3` (`44,366,117` events)
  - Read-only Orthrus ground truth (git-ignored under `data/ground_truth/`): PIDSMaker commit `bf446441070288bf3cfe86f4e70ffbdc6d5ae911`, 100% matched (`72/72`, `118/118`)
  - Data-quality reports (git-ignored under `artifacts/<dataset>/profile/report.{json,md}`)
  - Real fixture slice: `tests/fixtures/cadets_e3_slice` (`20,000` real events, `1.2 MB`)
  - CLI wired: `provchain data download|validate|profile`
  - Unit & integration tests: `109` unit tests + `2` real-data integration tests passing
- **Not Yet Implemented**: Phases 3 through 8 (`windows.py`, motif mining, scoring, chains, summarisation, API, dashboard pages, streaming replay, baselines/evaluation, final docs/deployment).
- **Host Blockers Recorded**: See `docs/DECISIONS.md` (ADR-003 Docker socket permission denied; ADR-004 CPU-only host).
