# Phase 1 Report — Repository Setup and Architecture

- **Date**: 2026-12-19
- **Spec**: [docs/MASTER_SPEC.md](../MASTER_SPEC.md) (Section 0 and Phase 1)
- **Branch**: `main`

## What Was Built

1. **Governance and Spec Files (Section 0)**
   - `docs/MASTER_SPEC.md`: verbatim master prompt saved (cross-checked against all 22 PDF pages).
   - `AGENTS.md`: plain Markdown, no frontmatter, **34 lines** (under 150-line limit), containing only Section 2 rules, Section 13.0 phase protocol, and a pointer to `docs/MASTER_SPEC.md`.
   - `docs/STATE.md`: initial empty repository inspection and Phase 1 status.
   - `docs/DECISIONS.md`: ADR-001 through ADR-005.
   - Documentation skeletons: `docs/ARCHITECTURE.md`, `docs/ALGORITHMS.md`, `docs/EVALUATION.md`, `docs/LIMITATIONS.md`, `docs/baselines.md`.
2. **Section 5 Repository Structure**
   - `configs/` (`default.yaml`, `datasets/`, `baselines/`), `data/` (`raw/`, `ground_truth/` — git-ignored), `artifacts/` (git-ignored), `scripts/`, `src/provchain/` (47 module files across `data`, `mining`, `scoring`, `chains`, `summary`, `baselines`, `eval`, `stream`, `api`, `api/routers`), `tests/` (`unit`, `integration`, `api`, `perf`, `repro`, `fixtures`), `web/`, `docker/`.
   - Module files for Phases 2-8 contain module-level docstrings only (no stub functions, constants, or TODOs; see ADR-002).
3. **Tooling & Packaging**
   - `pyproject.toml` + `uv.lock` (Python `>=3.11,<3.14`, synced on CPython `3.13.15` via `uv 0.14.0`).
   - `Makefile` with `setup`, `lint`, `typecheck`, `test`, `test-all`, `api`, `web`, `web-check`, `reproduce`, `report`, `docs-check`.
   - `.gitignore`, `.env.example`, `README.md`.
   - `docker/api.Dockerfile`, `docker/web.Dockerfile`, `docker-compose.yml` (API on `8000`, dev web on `5173`, `prod` profile nginx on `80`, bind-mounting `./data` and `./artifacts`).
4. **Core Phase 1 Python Modules & Tests**
   - `src/provchain/config.py`: immutable strict Pydantic v2 config models matching Section 8.13, `load_config`, `config_hash` (canonical SHA-256), `parse_memory_limit_bytes`.
   - `src/provchain/cli.py`: Typer CLI `provchain` with working `version` and `config validate`, plus explicit `NotImplementedError` stage commands (listed below).
   - `tests/unit/test_config.py` and `tests/unit/test_cli.py` (51 tests passing).
5. **Frontend Scaffold (`web/`)**
   - React 18 + TypeScript (strict, `noUncheckedIndexedAccess`) + Vite 6 + Tailwind CSS 3 + TanStack Query 5 + React Router 6 + ESLint 9 + Vitest 3.2, with `package-lock.json`.
   - Neutral research-grade shell with dark-mode toggle and honest empty-state notice (zero mock metrics or fake data).

## CLI Stubs Raising `NotImplementedError` (Permitted Only in Phase 1 CLI)

| Command | Target Phase | Behavior |
| --- | --- | --- |
| `provchain data download --datasets ...` | Phase 2 | Raises `NotImplementedError` naming Phase 2 |
| `provchain data profile <dataset>` | Phase 2 | Raises `NotImplementedError` naming Phase 2 |
| `provchain data validate <dataset>` | Phase 2 | Raises `NotImplementedError` naming Phase 2 |
| `provchain run --dataset ...` | Phase 3 | Raises `NotImplementedError` naming Phase 3 |
| `provchain api` | Phase 4 | Raises `NotImplementedError` naming Phase 4 |
| `provchain stream --dataset ...` | Phase 6 | Raises `NotImplementedError` naming Phase 6 |
| `provchain eval --dataset ...` | Phase 7 | Raises `NotImplementedError` naming Phase 7 |
| `provchain report` | Phase 7/8 | Raises `NotImplementedError` naming Phase 7/8 |

No other files in `src/` or `scripts/` contain stub functions or `TODO`/`FIXME` markers (`grep -rn "TODO\|FIXME\|XXX" src scripts` returned `NO_TODO_FOUND`).

## Validation Evidence (Pasted Command Output)

### `make lint typecheck test`

```text
/home/dk5/.local/bin/uv run ruff check src tests scripts
All checks passed!
/home/dk5/.local/bin/uv run ruff format --check src tests scripts
43 files already formatted
/home/dk5/.local/bin/uv run mypy src/provchain
Success: no issues found in 47 source files
/home/dk5/.local/bin/uv run pytest tests/unit -q
...................................................                      [100%]
51 passed in 3.02s
```

### `uv run provchain --help`

```text
 Usage: provchain [OPTIONS] COMMAND [ARGS]...

 Explainable attack-chain mining on whole-system provenance graphs.

 Commands:
   version  Print the installed ProvChain version.
   run      Run the end-to-end mining, scoring, chaining, and summarisation pipeline (Phase 3).
   api      Start the FastAPI backend server (Phase 4).
   stream   Replay events in event-time order through the bounded-state engine (Phase 6).
   eval     Run evaluation protocols, baselines, and ablations (Phase 7).
   report   Generate tables, figures, and reports from the results registry (Phase 7/8).
   config   Validate and inspect configuration files.
   data     Dataset acquisition, profiling, and validation (Phase 2).
```

### `make web-check`

```text
npm --prefix web run typecheck  -> tsc -b --noEmit (exit 0)
npm --prefix web run lint       -> eslint src (exit 0)
npm --prefix web run test       -> Test Files 1 passed (1), Tests 1 passed (1) (2.46s)
npm --prefix web run build      -> vite v6.4.6 built in 2.88s
  dist/index.html                   0.51 kB | gzip:  0.34 kB
  dist/assets/index-CVBjS2Bs.css    7.80 kB | gzip:  2.06 kB
  dist/assets/index-DKHJU-aZ.js   196.86 kB | gzip: 63.62 kB
```

### `docker compose config` and `docker compose build`

```text
docker compose config                           -> exit 0 (services: api, web)
docker compose --profile prod config --services -> api, web, web-prod

docker compose build
permission denied while trying to connect to the docker API at unix:///var/run/docker.sock
EXIT_DOCKER=1
```

### `AGENTS.md` and `TODO` Check

```text
34 AGENTS.md
NO_TODO_FOUND
```

## Deviations & Decisions

- **ADR-001**: Pinned `requires-python = ">=3.11,<3.14"` using CPython 3.13.15 (installed `uv 0.14.0` to `~/.local/bin/uv` with `UV_NO_MODIFY_PATH=1`).
- **ADR-002**: Created Section 5 module paths with module-level docstrings only (no stub functions).
- **ADR-003**: `docker compose build` is blocked locally because user `dk5` cannot access `/var/run/docker.sock` (`root:docker`, `0660`).
- **ADR-004**: Host has no `nvidia-smi` GPU; CPU-only development proceeds normally, with PIDSMaker GPU baselines revisited in Phase 7.
- **ADR-005**: Included `test-all`, `web-check`, and `docs-check` targets in `Makefile`.
- Aligned `vitest` from `^2.1.8` to `^3.2.4` in `web/package.json` to remove nested `vite@5` TypeScript type conflicts with Vite 6.

## Open Risks

1. **Docker socket permission (`EXIT_DOCKER=1`)**: `docker compose build` has not been executed against a live image build on this host. Once `dk5` is added to the `docker` group (or run with elevated privileges), verify both `docker compose build` and `docker compose --profile prod build`.
2. **npm advisory / install-scripts notice**: `npm install` reported 5 audit vulnerabilities (2 moderate, 1 high, 2 critical) across transitive dev tooling and blocked `esbuild@0.25.12` postinstall script under npm 12 `allowScripts` (Vite build and Vitest still succeeded via prebuilt binaries). Audit before production deployment in Phase 8.
3. **Graphviz `dot` binary**: Not yet installed on the host (installed inside `docker/api.Dockerfile`, needed locally for SVG export in Phase 3/4).
4. **React Router v7 future-flag warnings**: Harmless stderr warnings appeared in Vitest output; opt into v7 future flags during Phase 5 router setup.
5. **CPU-only host**: PIDSMaker GPU baselines (Kairos/Orthrus) may require recording as `NOT_RUN` in Phase 7 unless a GPU environment is available.
6. **Disk budget**: `38 GiB` free on `/`, sufficient for Tier 1 (`~2.0 GB` compressed) and Tier 2 (`~4.6 GB` compressed), tight if Tier 3 (`~8.9 GB`) plus Docker images and derived artifacts accumulate.

## Phase 1 Checklist

- [x] Repository tree matches Section 5
- [x] `pyproject.toml` + `uv.lock` and `web/package.json` + `web/package-lock.json` present
- [x] `configs/default.yaml` matches Section 8.13 and config validation is tested (51 unit tests pass)
- [x] `make lint typecheck test` green
- [x] `provchain --help` lists every stage
- [x] `AGENTS.md` plain Markdown, no frontmatter, under 150 lines (34 lines)
- [x] `docs/DECISIONS.md` started (ADR-001 through ADR-005)
- [x] `web/` scaffold passes `typecheck`, `lint`, `test`, and `build`
- [ ] `docker compose build` succeeds (blocked on host: `/var/run/docker.sock` permission denied; `docker compose config` passes)
