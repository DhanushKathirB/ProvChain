# ProvChain Agent Instructions

Source of truth: [docs/MASTER_SPEC.md](docs/MASTER_SPEC.md).

## Non-Negotiable Engineering Rules

1. Never write fake implementations or placeholder algorithms. A function that returns constants, random values or TODO stubs is a defect. Optimisations must reproduce the reference implementation output exactly (proved by tests).
2. Never fabricate experimental results or metrics. Every number in docs, UI or reports must come from a recorded run in the results registry (Section 9.6). A run that was not done or failed is reported as `NOT_RUN` or `FAILED` with the reason.
3. Never hardcode dataset results, test-derived thresholds or dataset-specific expected values in source code. Parameters live in config only.
4. Modular, maintainable architecture: a pure-function core in `src/provchain` with no web or UI imports; type hints (mypy strict on the core), ruff formatting, small functions, docstrings stating inputs, outputs and complexity.
5. Meaningful names and documentation; comments explain why, not what.
6. Handle errors and edge cases explicitly (empty windows, unseen process types, missing attributes, null or out-of-order timestamps, huge fan-out). Log counts for every dropped or truncated record. Never drop silently.
7. Secrets (for example a Hugging Face token) only via environment variables. Provide `.env.example`. Never commit `.env` or data.
8. Maintain pinned dependency files (`pyproject.toml` plus lockfile; `package.json` plus lockfile).
9. Git-friendly: conventional commits, one logical change per commit, `.gitignore` for `data/`, `artifacts/`, `node_modules`, `.venv`. Large files are never committed.
10. Verify each phase (all its validation commands pass) before starting the next.
11. Do not claim a feature is complete until it is implemented and tested. Tick checklist items only with evidence (command output pasted into the phase report).
12. Explain major architectural and algorithmic decisions in `docs/DECISIONS.md`.
13. Scientific hygiene: mine and learn on benign training days only; select thresholds on benign validation days only; touch test days and labels only in the evaluation stage; fixed seeds everywhere; every run records config hash, git commit, data manifest hash and package versions.
14. Ground truth is read-only. Any derived label convention (for example edge-level labels) is marked `DERIVED` in code, docs and UI.
15. Toy graphs are allowed only in unit tests, under `tests/`, with a header comment `TOY DATA`. Toy or synthetic data must never appear in evaluation, result figures or UI demos of results.
16. No destructive commands (recursive deletes outside build dirs, force pushes, dropping data). Downloads over 2 GB happen only through `scripts/download_data.py` with explicit dataset names, never inside tests.

## Phase Protocol

For every phase:

1. Post a plan artifact.
2. Inspect the repo and preserve working code.
3. Implement.
4. Run all validation commands.
5. Write `docs/phase_reports/phase-N.md` with what was built, evidence (pasted command output), deviations, open risks and the ticked checklist.
6. Commit.
7. Stop and wait for `proceed`.
