# Phase 2 Report — Dataset Acquisition and Data Engineering

- **Date**: 2026-12-19
- **Spec**: [docs/MASTER_SPEC.md](../MASTER_SPEC.md) (Sections 3, 7, 8.1, Phase 2)
- **Branch**: `main`

## What Was Built

1. **Acquisition & Fixture Scripts (`scripts/`)**
   - `scripts/download_data.py`: idempotent, resumable `huggingface_hub.snapshot_download` downloader for `pidsmaker/datasets` (optional `HF_TOKEN` env var) with Parquet footer row-count verification against `manifest.json`.
   - `scripts/fetch_ground_truth.py`: shallow-clones `ubc-provenance/PIDSMaker` into git-ignored `third_party/PIDSMaker`, extracts dataset split/attack-window metadata safely via `ast` (zero code execution), copies Orthrus CSVs to `data/ground_truth/<dataset>/`, and writes `config.json` + `PROVENANCE.md` with commit hash and SHA-256 checksums.
   - `scripts/make_fixture.py`: extracts a real slice of `CADETS_E3` (`20,000` events + referenced nodes, `1.2 MB`) into `tests/fixtures/cadets_e3_slice/` joining on `hash_id`.
2. **Data Layer (`src/provchain/data/`)**
   - `manifest.py`: manifest parser, canonical SHA-256 `manifest_hash`, Parquet column/row-count validator, DuckDB timestamp & tie-break UUID ordering checker.
   - `schema.py`: manifest-driven canonical column discovery (ADR-006: `node_id -> hash_id`, `node_uuid` preserved separately), strict missing-field errors, empirical `EVENT_READ`/`EVENT_WRITE` edge-direction verification, YAML export (`configs/datasets/<name>.yaml`).
   - `views.py`: in-place DuckDB views (`raw_events`, `file_nodes`, `subject_nodes`, `netflow_nodes`, `all_nodes`) with configured `memory_limit`, spill `temp_directory`, column projection, and per-day file pruning.
   - `clean.py`: explicitly counted cleaning rules (drops only null timestamps or null endpoints; collapses exact duplicates with `dup_count`; flags self-loops, orphans, non-monotonic timestamps, and unresolved names; zero silent drops).
   - `abstraction.py`: ordered, configurable OS-family (`freebsd`, `linux`, `android`, `windows`) entity abstraction rules with `cmd` `argv[0]` fallback for missing `subject.path` (ADR-007). Raw IPs are never embedded in labels.
   - `ground_truth.py`: read-only Orthrus ground-truth loader, `zoneinfo` local-to-UTC nanosecond attack-window conversion, unambiguous `node_uuid -> hash_id` join with `GroundTruthAmbiguityError` blocker check.
   - `quality.py`: generates JSON and Markdown data-quality reports (events/day, split roles, missing split dates, node counts, cleaning counts, edge direction, observed operations, degree quantiles, abstraction vocab & UNK rates flagging `>20%`, ground-truth match coverage).
3. **CLI & Tests**
   - Wired `provchain data download`, `provchain data validate`, and `provchain data profile` in `src/provchain/cli.py` (supporting `--datasets cadets_e3 theia_e3`).
   - Added unit tests under `tests/unit/data/` (`test_abstraction.py`, `test_manifest_and_schema.py`, `test_clean_and_quality.py`, `test_ground_truth.py`, marked `# TOY DATA`) and real-data integration test `tests/integration/test_real_data.py`.

## Key Real-Data Findings

| Metric | `cadets_e3` (FreeBSD) | `theia_e3` (Linux) |
| --- | --- | --- |
| Manifest SHA-256 | `f48ff29c82b2c885d48c3d44848bd56189ef8fc0e79dcde9650fcb0f5579a680` | `eb141949d6f27aece354ec879d8340187715d05d89e45cb15fa652faa3a577c9` |
| Raw events (manifest == Parquet) | `36,484,667` (12 files) | `44,366,117` (8 files) |
| Available days / missing train days | 12 / none | 8 / `2018-04-02, 06, 07, 08` missing on HF |
| Nodes (`file` / `netflow` / `subject`) | `2,303,164` / `155,322` / `224,146` | `793,899` / `186,100` / `278,363` |
| Order violations (ts / cross-file / tie) | `0 / 0 / 0` | `0 / 0 / 0` |
| Edge direction (`EVENT_READ`) | `200,000 / 200,000` `file->subject` (0 rev) | `200,000 / 200,000` `file->subject` (0 rev) |
| Edge direction (`EVENT_WRITE`) | `166,249` `subject->file`, `33,751` other (0 rev) | `200,000 / 200,000` `subject->file` (0 rev) |
| Dropped (null ts / null endpoint) | `0 / 0` | `0 / 0` |
| Exact duplicate extra rows | `19,981,880` (`54.77%`) | `4,593` (`0.01%`) |
| Self-loops / orphan events | `565,389` / `0` (`0.00%`) | `3` / `0` (`0.00%`) |
| Subject UNK (vocab) | `0.00%` (`130`; raw `path` null on 100%, `cmd` fallback used) | `0.00%` (`166`) |
| File UNK (vocab) | **`98.16%`** (`274`, **FLAGGED >20%**) | `0.00%` (`151,969`) |
| Netflow UNK (vocab) | `0.00%` (`24`) | `15.18%` (`13`, below 20% flag) |
| Degree p50 / p99.9 / max | `2.0 / 948.0 / 7,353,245` | `4.0 / 3,765.6 / 14,924,392` |
| Distinct operations | 25 (incl. `EVENT_FORK`: `223,311`) | 15 (incl. `EVENT_CLONE`: `238,489`, `EVENT_BOOT`: `3`) |
| GT match rate (PIDSMaker `bf446441...`) | **`72 / 72` (`100.00%`)**, 0 ambiguities | **`118 / 118` (`100.00%`)**, 0 ambiguities |

Additional diagnostic: on `cadets_e3` day `2018-04-06`, **67.90%** (`2,203,969 / 3,245,811`) of file-endpoint event references point to `file:UNK`.

### Real `operation` Values Observed
- **`cadets_e3` (25)**: `EVENT_READ` (`12,527,239`), `EVENT_CLOSE` (`6,124,156`), `EVENT_MMAP` (`4,648,096`), `EVENT_LSEEK` (`4,016,402`), `EVENT_OPEN` (`3,843,324`), `EVENT_WRITE` (`1,602,681`), `EVENT_MODIFY_PROCESS` (`1,099,007`), `EVENT_CREATE_OBJECT` (`940,967`), `EVENT_CHANGE_PRINCIPAL` (`304,919`), `EVENT_FORK` (`223,311`), `EVENT_EXIT` (`215,741`), `EVENT_EXECUTE` (`210,914`), `EVENT_SENDTO` (`190,380`), `EVENT_RECVFROM` (`189,215`), `EVENT_CONNECT` (`128,594`), `EVENT_ACCEPT` (`66,887`), `EVENT_UNLINK` (`52,308`), `EVENT_MODIFY_FILE_ATTRIBUTES` (`51,065`), `EVENT_RENAME` (`16,547`), `EVENT_LINK` (`15,253`), `EVENT_TRUNCATE` (`7,913`), `EVENT_RECVMSG` (`4,647`), `EVENT_SIGNAL` (`2,614`), `EVENT_SENDMSG` (`2,416`), `EVENT_BIND` (`71`).
- **`theia_e3` (15)**: `EVENT_RECVFROM` (`14,216,098`), `EVENT_READ` (`8,363,322`), `EVENT_OPEN` (`6,606,629`), `EVENT_READ_SOCKET_PARAMS` (`3,894,694`), `EVENT_WRITE` (`3,678,040`), `EVENT_RECVMSG` (`3,030,523`), `EVENT_SENDMSG` (`2,407,595`), `EVENT_SENDTO` (`635,486`), `EVENT_CONNECT` (`591,943`), `EVENT_UNLINK` (`410,061`), `EVENT_CLONE` (`238,489`), `EVENT_WRITE_SOCKET_PARAMS` (`176,455`), `EVENT_EXECUTE` (`116,621`), `EVENT_MODIFY_FILE_ATTRIBUTES` (`158`), `EVENT_BOOT` (`3`).

## Validation Evidence (Pasted Command Output)

### `make lint typecheck`

```text
/home/dk5/.local/bin/uv run ruff check src tests scripts
All checks passed!
/home/dk5/.local/bin/uv run ruff format --check src tests scripts
57 files already formatted
/home/dk5/.local/bin/uv run mypy src/provchain
Success: no issues found in 47 source files
```

### `provchain data download --datasets cadets_e3 theia_e3` (idempotency re-run)

```text
[download] cadets_e3 -> data/raw/cadets_e3 (repo=pidsmaker/datasets)
Fetching 16 files: 100% 16/16 [00:00<00:00, 236.65it/s]
[verified] cadets_e3: {"event_table": {"manifest_rows": 36484667, "parquet_rows": 36484667, "num_files": 12}, "file_node_table": {"manifest_rows": 2303164, "parquet_rows": 2303164, "num_files": 1}, "netflow_node_table": {"manifest_rows": 155322, "parquet_rows": 155322, "num_files": 1}, "subject_node_table": {"manifest_rows": 224146, "parquet_rows": 224146, "num_files": 1}}
[download] theia_e3 -> data/raw/theia_e3 (repo=pidsmaker/datasets)
Fetching 12 files: 100% 12/12 [00:00<00:00, 235.97it/s]
[verified] theia_e3: {"event_table": {"manifest_rows": 44366117, "parquet_rows": 44366117, "num_files": 8}, "file_node_table": {"manifest_rows": 793899, "parquet_rows": 793899, "num_files": 1}, "netflow_node_table": {"manifest_rows": 186100, "parquet_rows": 186100, "num_files": 1}, "subject_node_table": {"manifest_rows": 278363, "parquet_rows": 278363, "num_files": 1}}
[ground-truth] cadets_e3: copied 3 files -> data/ground_truth/cadets_e3
[ground-truth] theia_e3: copied 2 files -> data/ground_truth/theia_e3
```

### `provchain data validate cadets_e3` and `theia_e3`

```text
cadets_e3: ok=true, manifest_hash=f48ff29c82b2c885d48c3d44848bd56189ef8fc0e79dcde9650fcb0f5579a680,
  order: checked_files=12, out_of_order_timestamps=0, cross_file_timestamp_inversions=0, out_of_order_tie_uuids=0,
  direction: EVENT_READ matching=200000/200000 reversed=0; EVENT_WRITE matching=166249/200000 reversed=0 other=33751,
  ground_truth: 72/72 matched (100.0%), unmatched=[], ambiguity_issues=[]

theia_e3: ok=true, manifest_hash=eb141949d6f27aece354ec879d8340187715d05d89e45cb15fa652faa3a577c9,
  order: checked_files=8, out_of_order_timestamps=0, cross_file_timestamp_inversions=0, out_of_order_tie_uuids=0,
  direction: EVENT_READ matching=200000/200000 reversed=0; EVENT_WRITE matching=200000/200000 reversed=0,
  ground_truth: 118/118 matched (100.0%), unmatched=[], ambiguity_issues=[]
```

### `provchain data profile cadets_e3` and `theia_e3`

```text
cadets_e3:
  report_json: artifacts/cadets_e3/profile/report.json
  report_md:   artifacts/cadets_e3/profile/report.md
  cleaning:    raw=36484667 dropped_ts=0 dropped_ep=0 dup_extra=19981880 non_monotonic=0 self_loops=565389 orphans=0
  unk_rates:   subject=0.0 (vocab=130), file=0.9815918449576322 (flagged=true, vocab=274), netflow=0.0 (vocab=24)
  orphan_rate: 0.0, duplicate_rate: 0.5476788372496315, gt_match_rate: 1.0

theia_e3:
  report_json: artifacts/cadets_e3/profile/report.json
  report_md:   artifacts/theia_e3/profile/report.md
  cleaning:    raw=44366117 dropped_ts=0 dropped_ep=0 dup_extra=4593 non_monotonic=0 self_loops=3 orphans=0
  unk_rates:   subject=0.0 (vocab=166), file=1.26e-06 (vocab=151969), netflow=0.15175174637291777 (vocab=13)
  orphan_rate: 0.0, duplicate_rate: 0.00010352494900556656, gt_match_rate: 1.0
```

### `make_fixture.py` and `pytest`

```text
[fixture] wrote tests/fixtures/cadets_e3_slice (20000 events)
fixture manifest rows: {'event_table': 20000, 'file_node_table': 1314, 'netflow_node_table': 30, 'subject_node_table': 150}
fixture validate ok: True
1.2M tests/fixtures/cadets_e3_slice

uv run pytest tests/unit/data tests/integration -q -> 63 passed in 7.29s
uv run pytest tests/unit -q                        -> 109 passed in 3.70s
```

## Deviations & Decisions

- **ADR-006**: Canonical `node_id` maps to `hash_id` (real event endpoint join key) while `node_uuid` is preserved separately for ground-truth CSV joins; all three keys (`hash_id`, `node_uuid`, `index_id`) are 100% unique across node tables.
- **ADR-007**: `abstract_process` falls back to `argv[0]` of `cmdline` when `path_name` is missing/null (`cadets_e3` has 100% null `subject.path`).
- Added `[[tool.mypy.overrides]]` ignoring missing stubs for `pyarrow` in `pyproject.toml`.
- `make_fixture.py` initially joined on `node_uuid` and produced empty node tables; fixed to join on `hash_id` and verified `1,314` / `30` / `150` rows with `validate_manifest` returning `ok=True`.

## Open Risks

1. **`cadets_e3` file path sparsity (98.16% UNK, 67.90% event-weighted)**: Will increase collision of file-related action tokens onto `file:UNK` during Phase 3 motif mining; evaluate honestly and note in paper/report.
2. **Missing `theia_e3` training days on HF**: Only 3 training days (`2018-04-03, 04, 05`) exist on `pidsmaker/datasets`, which still satisfies the `min_days = 2` stability filter, though fewer benign samples exist than PIDSMaker's 7-day config lists.
3. **Profiling throughput**: `compute_cleaning_stats` filtered `raw_events WHERE event_day = ?` inside a Python loop, causing ~3.5 min per full dataset. In Phase 3+, register only the single day's Parquet file directly per iteration for faster per-day pruning.
4. **High `theia_e3` file vocab (`151,969`)**: Probably due to diverse `/home/...` or `/run/...` directory/extension combinations; review top non-collapsed patterns if Phase 3 memory/runtime warrants (without breaking rule fidelity).
5. **Phase 1 open items carry over**: Unprivileged Docker socket (`ADR-003`) and CPU-only host (`ADR-004`).

## Phase 2 Checklist

- [x] `CADETS_E3` and `THEIA_E3` downloaded idempotently with manifest == Parquet row counts
- [x] `PROVENANCE.md` and `config.json` written with PIDSMaker commit `bf446441070288bf3cfe86f4e70ffbdc6d5ae911` and SHA-256 digests
- [x] Discovered schema configs written (`configs/datasets/cadets_e3.yaml`, `configs/datasets/theia_e3.yaml`)
- [x] Real `operation` values listed and edge direction confirmed empirically
- [x] Manifest hashes recorded
- [x] Data-quality reports exported (JSON and Markdown) with UNK rates reported and `>20%` flagged
- [x] Ground-truth join match rates reported (`100%` both datasets) with ambiguity blocker implemented & tested
- [x] Real `CADETS_E3` slice fixture extracted (`tests/fixtures/cadets_e3_slice`, `1.2 MB`, `validate_manifest` OK)
- [x] `make lint typecheck` and `pytest tests/unit/data tests/integration -q` green (`63 passed`)
