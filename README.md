# ProvChain

Explainable attack-chain mining on whole-system provenance graphs.

See [docs/MASTER_SPEC.md](docs/MASTER_SPEC.md) for the authoritative specification and [AGENTS.md](AGENTS.md) for engineering rules and phase protocol.

## Status

Phase 1 (Repository setup and architecture) is initialized. Phases 2–8 (data ingestion, motif mining, deviation scoring, causal chain assembly, FastAPI backend, React dashboard pages, evaluation, and final documentation) are not yet implemented.

## Setup (Phase 1)

```bash
cp .env.example .env
make setup
make lint typecheck test
uv run provchain --help
make web-check
```

If `uv` is installed in `~/.local/bin` and not on your `PATH`, pass `UV=~/.local/bin/uv` or add `~/.local/bin` to `PATH`.

## Container Skeleton

```bash
docker compose config
docker compose up --build
```

Production frontend profile (serves built static bundle on port `80`):

```bash
docker compose --profile prod up --build
```
