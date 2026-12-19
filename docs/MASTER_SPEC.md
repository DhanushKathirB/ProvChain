PROMPT START

ROLE

You are a principal software architect, security data-mining researcher and senior Python/TypeScript engineer. You will build ProvChain end to end, one phase at a time, inside this repository. Correctness, reproducibility and honest reporting matter more than speed or visual polish.

## 0. FIRST ACTIONS (before writing any project code)

1. Save this entire message verbatim as `docs/MASTER_SPEC.md`.
2. Create `AGENTS.md` at the repo root (plain Markdown, no frontmatter, under 150 lines) containing only: Section 2 (rules), Section 13.0 (phase protocol), and a pointer to `docs/MASTER_SPEC.md` as the source of truth.
3. Inspect the repository. If it is not empty, write `docs/STATE.md` summarising what exists and preserve all working code. Prefer targeted edits over rewriting files.
4. Produce an implementation-plan artifact for Phase 1 only, then begin Phase 1. Never start a phase until the previous phase report exists and I have replied `proceed`.
5. Record every deviation from this spec, with justification, in `docs/DECISIONS.md` (one short ADR per entry). Deviate only when the spec is technically impossible or contradicted by evidence from the real data. Do not ask me basic technical questions; all routine decisions are pre-made below. Ask only if a blocker listed in Section 3 occurs.

## 1. PROJECT OVERVIEW

Problem. Advanced persistent threats hide inside millions to billions of OS audit events (process, file and socket interactions), represented as provenance graphs. Analysts need one compact attack story, not 10,000 alerts.

Gap. Unicorn, StreamSpot, ThreaTrace, Kairos and Orthrus-style systems use graph embeddings or neural models. They detect well but explain poorly, and node-level ground truth for these datasets is contested.

Approach (fixed; do not change the idea, simplify the depth, or replace the core algorithms):

1. Mine frequent benign behaviour motifs per process type (sequence motifs and small temporal subgraph motifs) with temporal windows, from benign training days only.
2. Score deviations from those motifs (rarity and novelty).
3. Stitch deviations into causal chains over the provenance graph and compress each chain into a summary subgraph where every element carries an explanation.

Contribution angle: explainability and compression, NOT beating published detection accuracy. Detection numbers are reported honestly against baselines, whatever they turn out to be.

Hypotheses to test (never pre-write outcomes):

- H1: motif-based scoring reaches node-level detection quality in the same range as the histogram and Isolation Forest baselines at equal false-positive budgets.
- H2: chain assembly plus summarisation cuts analyst-facing units and edges substantially while keeping the malicious nodes that were alerted.
- H3: every alert and every summary edge traces back to a named reason: a motif id, an uncovered action, or an unseen process type.

Non-goals: training our own neural detector; parsing raw DARPA CDM or OpTC JSON; live collection agents; the large E5 datasets (`CADETS_E5`, `FIVEDIRECTIONS_E5`, `TRACE_E5`) in the core evaluation; claiming state of the art.

## 2. NON-NEGOTIABLE ENGINEERING RULES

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

## 3. VERIFIED FACTS ABOUT THE DATA (do not assume beyond these)

- Preprocessed datasets live in the Hugging Face dataset repo `pidsmaker/datasets` (the older address `tbilot/pidsmaker` redirects to it). They are Parquet files read in place with DuckDB. Download with `pip install pidsmaker && pidsmaker download CADETS_E3`, or with `huggingface_hub.snapshot_download(repo_id="pidsmaker/datasets", repo_type="dataset", allow_patterns="cadets_e3/*")`. Prefer `huggingface_hub` in our main environment; the PIDSMaker package or container is needed only for baselines.
- Layout per dataset folder: `manifest.json`; `event_table/part-*.parquet` (one file per UTC day for most datasets); `file_node_table/`, `netflow_node_table/`, `subject_node_table/`. Events are sorted by `timestamp_rec, event_uuid`. Node tables keep a framework-specific order; never re-sort them.
- Event columns seen in the dataset viewer preview: `src_node`, `src_index_id`, `operation`, `dst_node`, `dst_index_id`, `event_uuid`, `timestamp_rec` (int64, nanosecond-scale in the preview), `_id`. In the preview, events point in information-flow direction (`EVENT_READ` goes file to process; `EVENT_WRITE` goes process to file). `manifest.json` is authoritative. Phase 2 must parse it, verify these assumptions per dataset, and fail loudly if they differ. Node-table column names were NOT verified: discover them from the manifest, never guess.
- Datasets in scope (events, size on HF):
  - Tier 1 core: `CADETS_E3` (36.5M, 1.3 GB, FreeBSD), `THEIA_E3` (44.4M, 0.71 GB, Linux).
  - Tier 2 extended: `CLEARSCOPE_E3` (18.3M, 0.51 GB), `optc_h051` (31.6M, 1.3 GB), `optc_h201` (38.2M, 1.6 GB), `optc_h501` (28.0M, 1.2 GB).
  - Tier 3 stretch, only after Tiers 1 and 2 are done: `THEIA_E5` (141M, 3.9 GB), `CLEARSCOPE_E5` (199M, 5.0 GB).
  - `ATLASV2_EDR` (2.70M, 0.16 GB) may serve as a fast development smoke set only if labels are available for it; otherwise skip it.
- Ground truth is NOT in the HF repo. It ships with the PIDSMaker GitHub repo (`ubc-provenance/PIDSMaker`): node-level labels following the Orthrus / Jiang et al. convention, plus per-dataset configuration with train/val/test day lists, unused dates and `attack_to_time_window` entries. Procedure: shallow-clone it to `third_party/PIDSMaker` (git-ignored), locate the labels and dataset configs, copy the files we use to `data/ground_truth/<dataset>/`, and record the repo commit hash in a `PROVENANCE.md` beside them. Read splits and attack windows from that config; never invent them. Phase 2 must join labels to node tables and report the match rate. **Blocker**: if labels cannot be mapped to node tables unambiguously, stop and ask me.
- Baselines available in PIDSMaker: Kairos and Orthrus (plus other systems such as Velox, Flash, R-Caid, OCR-APT; check the installed version). Unicorn and StreamSpot are not confirmed there, so we re-implement histogram-style baselines ourselves and label them re-implementations.
- Raw sources (reference only, do not download): `github.com/darpa-i2o/Transparent-Computing` and `github.com/FiveDirections/OpTC-data`.
- Known limitations to measure and report, not hide: DARPA TC provenance is incomplete and inconsistent (documented especially for E5, with many unidentified files and processes); node-level ground truth is contested; PIDSMaker partitions graphs by day.

## 4. ARCHITECTURE

Pipeline (every stage is a pure function over Parquet/DuckDB tables and writes versioned artifacts under `artifacts/<dataset>/<run_id>/`):

```
Parquet events + node tables (read in place via DuckDB)
  -> 1 ingest + schema discovery -> 2 clean/normalise -> 3 abstract entity labels
  -> 4 windows + behaviour units -> 5 motif mining (train days only)
  -> 6 deviation scoring (val: calibrate, test: score)
  -> 7 causal chain assembly -> 8 summarisation + explanation
  -> 9 evaluation + reporting -> FastAPI -> React dashboard
```

Two execution modes share the same scoring code: **batch** (day by day, default for evaluation) and **streaming replay** (events in event-time order through a bounded-state engine; windows close on a watermark; used for latency and memory measurements). A test must show both modes give the same alert set when window boundaries are aligned; any difference must be explained.

Storage: raw Parquet is never copied. Derived data are Parquet files plus one DuckDB catalogue `artifacts/registry.duckdb` holding runs, metrics, motifs, alerts and chains. The API opens read-only connections; a single job-worker process writes.

## 5. REPOSITORY STRUCTURE

```
provchain/
  AGENTS.md  README.md  Makefile  pyproject.toml  .env.example  docker-compose.yml
  configs/        default.yaml  datasets/<name>.yaml  baselines/*.yaml
  data/           (git-ignored) raw/  ground_truth/
  artifacts/      (git-ignored) <dataset>/<run_id>/  registry.duckdb
  docs/           MASTER_SPEC.md  DECISIONS.md  STATE.md  ARCHITECTURE.md  ALGORITHMS.md
                  EVALUATION.md  LIMITATIONS.md  baselines.md  phase_reports/
  scripts/        download_data.py  fetch_ground_truth.py  make_fixture.py
  src/provchain/
    cli.py  config.py
    data/         manifest.py  schema.py  views.py  clean.py  quality.py  ground_truth.py
                  abstraction.py  windows.py
    mining/       prefixspan.py  temporal_motifs.py  catalogue.py
    scoring/      rarity.py  novelty.py  calibrate.py
    chains/       build_graph.py  hubs.py  connect.py  assemble.py
    summary/      compress.py  explain.py  export.py
    baselines/    histogram.py  iforest.py  pidsmaker_adapter.py
    eval/         metrics.py  latency.py  compression.py  ablations.py  registry.py  report.py
    stream/       replay.py
    api/          main.py  schemas.py  jobs.py  routers/
  tests/          unit/  integration/  api/  perf/  repro/  fixtures/
  web/            (React + TypeScript app)
  docker/         api.Dockerfile  web.Dockerfile
```

## 6. TECHNOLOGY STACK (chosen for this project; do not add more)

| Layer | Choice | Why |
| --- | --- | --- |
| Language | Python 3.11+ (uv for envs) | core research code |
| Data engine | DuckDB + PyArrow | datasets are Parquet and sorted by time; out-of-core SQL; the PIDSMaker data is already read this way |
| Numerics | NumPy, pandas only for small result frames | no whole-dataset pandas loads |
| Graphs | igraph (python-igraph) | fast paths, components, reachability on large graphs |
| Mining | own PrefixSpan and own temporal-motif miner | the algorithms are the contribution; no library substitutes |
| Baselines | scikit-learn (Isolation Forest, kNN); PIDSMaker container for Kairos/Orthrus | PyTorch Geometric lives inside the PIDSMaker container, so it is NOT installed in our environment |
| API | FastAPI, Pydantic v2, uvicorn | typed, OpenAPI for free |
| Frontend | React 18 + TypeScript (strict) + Vite + Tailwind CSS + TanStack Query + React Router | |
| Visualisation | Cytoscape.js (attack graphs), Plotly.js (charts), Graphviz (static SVG/DOT export) | |
| Testing | pytest, hypothesis, pytest-benchmark, httpx; Vitest, Playwright | |
| Packaging | Docker + docker compose | |

Explicitly not used: Spark (largest in-scope dataset fits single-node DuckDB; revisit only if Tier 3 fails, documented in `DECISIONS.md`), PostgreSQL (DuckDB covers storage; Postgres only appears inside the PIDSMaker baseline container if its version needs it), our own GNN code.

## 7. DATA LAYER

Modules in `src/provchain/data/`:

- `manifest.py`: parse and validate `manifest.json` (files, columns, row counts, order); compute a manifest hash for run records.
- `schema.py`: discover node-table columns and map them to canonical fields (`node_id`, `node_type`, `path/name`, `cmdline`, `remote_ip`, `remote_port`, and others found). Write the discovered mapping to `configs/datasets/<name>.yaml`. Fail loudly on unmapped required fields.
- `views.py`: create DuckDB views over the Parquet files with canonical column names.
- `clean.py` rules (each counted and logged, never silent): exact duplicate events (same src, dst, op, timestamp) collapse into one event with a `dup_count`; self-loops flagged; events with node ids missing from node tables flagged as orphans and kept with label `UNK:<type>`; null or non-monotonic timestamps counted; unresolved names mapped to `UNK`. Only events with null timestamps or null endpoints may be dropped, and the count must appear in the run record.
- `quality.py`: data-quality report per dataset (events per day, node counts by type, distinct `operation` values with counts, UNK rates per node class, orphan rate, duplicate rate, degree distribution summary, label vocabulary size). Required deliverable; feeds the Limitations section.
- `ground_truth.py`: load labels, join to node tables, report match rate and unmatched ids, expose `is_malicious(node_id)`, attack windows and per-attack node sets.

Automated ingestion: `python scripts/download_data.py --datasets cadets_e3 theia_e3` (idempotent, resumable, checks manifest row counts against Parquet metadata, optional `HF_TOKEN` from the environment).

## 8. CORE DATA-MINING SPECIFICATION (most important section)

### 8.1 Entity abstraction (`abstraction.py`)

Map node instances to stable behavioural labels so motifs generalise across PIDs and temporary files.

- Process: label = normalised executable basename from the node table's path/name attribute; missing gives `proc:UNK`.
- File: label = `file:` + path class: first two directory components plus extension class; tokens that are UUIDs, long hex strings, pure digits or PID-like numbers become `*`; temp and home trees collapse to `TMP` and `HOME`; unresolved gives `file:UNK`.
- Netflow: label = `net:` + remote-port bucket (well-known ports kept as numbers, others `EPH`) + remote-address class (loopback, private, public, unknown). Raw IPs stay as display attributes, never in labels.
- Implement as an ordered, documented, unit-tested rule list, configurable per OS family (FreeBSD, Linux, Android, Windows). Phase 2 reports vocabulary size, top labels and UNK rate; an UNK rate above 20 percent for a node class is flagged in the data-quality report.
- Process type `T` = process label. Parent type = label of the parent process, derived from the process-creation events actually present. Phase 2 lists the real `operation` values per dataset; never assume operation names beyond those observed.

### 8.2 Behaviour units and windows (`windows.py`)

- Action token for event `e` incident to process `p`: `tau(e,p) = (d, op, peer_label)`, with `d` in `{in, out}` relative to `p` (`in` means `p` is the destination).
- Behaviour unit = `(process instance p, window k)`. Tumbling windows of width `W = 300 s` aligned to the process's first event, so a short-lived process gives exactly one unit. Windows are cut at UTC day boundaries to match the daily graphs. Sensitivity sweep over `W` in `{60, 300, 900}`.
- Sequence of a unit: tokens ordered by `(timestamp, event_uuid)`; consecutive identical tokens collapse into one token plus a repeat count (the count is a feature for baselines, not part of motifs).
- Deduplicate identical `(T, sequence)` pairs with a multiplicity before mining; all supports are multiplicity-weighted.

### 8.3 Tier A: sequence motifs (`mining/prefixspan.py`)

Own implementation of time-constrained PrefixSpan, run per process type `T` on benign training units.

- Support of pattern `P` = weighted number of units containing `P` as a subsequence where consecutive matched tokens are at most `g = 60 s` apart. Projected databases store `(sequence id, position, timestamp of last matched token)`.
- Parameters: `min_support_frac = 0.01` of units of `T`, `min_support_abs = 5`, `max_len = 6`, closed patterns only (drop `P` if a super-pattern has equal support), cap 5,000 patterns per type (keep highest support; log the truncation).
- Stability filter: keep `P` only if it occurs on at least 2 distinct training days. If only one training day exists, split it into contiguous time folds and require at least 2 folds. Document which rule applied.
- Output `motifs_seq`: `motif_id`, `type`, `tier=A`, `tokens`, `support_abs`, `support_frac`, `n_days`, example unit ids.
- Test oracle: a brute-force subsequence counter; results must match exactly on small random inputs (hypothesis).

### 8.4 Tier B: temporal subgraph motifs (`mining/temporal_motifs.py`)

A pattern is an ordered edge list `[(u1,op1,v1) ... (uk,opk,vk)]` with `k` at most 4 and at most 4 distinct node variables. Nodes carry abstract labels. Variables are numbered by first appearance, which makes the list its own canonical form (no isomorphism test needed). Edge timestamps strictly follow list order (ties broken by `event_uuid`) and all `k` edges fall inside a span of `delta = 60 s`. A pattern must be weakly connected and contain at least one process variable.

- Support unit: `(root process instance, window k)`, where root is the process endpoint of the first edge (the source if both are processes). Each unit counts once per pattern.
- Growth: append one edge incident to an existing variable, later than the last edge and within `delta` of the first. Support is anti-monotone under prefix extension, so prune extensions below minimum support (same thresholds as Tier A).
- Fan-out guard: at each extension consider at most `K = 50` incident candidate edges per node, nearest in time after the last edge. Log how often truncation occurs and report it in the run summary as an approximation indicator.
- Record, for each unit, the event ids covered by every embedded frequent pattern (needed for novelty scoring and explanations).
- Same stability filter and closedness rule as Tier A.
- Implementation: unit construction and candidate generation in DuckDB SQL; the pattern-growth loop in Python/NumPy over integer-encoded labels; per-type work distributed over a process pool with an ordered merge so results are identical for any worker count.
- Test oracle: a brute-force temporal-pattern enumerator on small graphs.

### 8.5 Motif catalogue (`mining/catalogue.py`)

Merge Tier A and B per type into one catalogue with human-readable renderings (for example `nginx: read file:/etc/* -> connect net:443:public`), per-day support, first and last seen day, and an example embedding. Export CSV, JSON and Markdown. This is a required output.

### 8.6 Deviation scoring (`scoring/`)

For event `e` in unit `(p,k)` of type `T`:

- Token rarity: `rho(e) = -log((c_T(tau)+a) / (N_T + a*(V_T+1))) / rho_max(T)` with `a = 0.5`, `N_T` the total benign token count of type `T`, `V_T` its vocabulary size, and `rho_max(T) = -log(a / (N_T + a*(V_T+1)))`. Range `[0,1]`; an unseen token scores `1`.
- Context novelty: `nu(e) = 1` if `e` is not covered by any retained motif (Tier A or B) embedded in the unit, else `0`.
- Event score: `S(e) = rho(e) + lambda * nu(e)` with `lambda = 1`, fixed a priori. Lambda is ablated, never tuned on test data.
- Unseen or sparse type (`T` absent from training or fewer than 20 training units): back off to the parent type's model, then to a global model over all training tokens, add a penalty of `1`, and set `reason = unseen_or_sparse_type`.
- Unit score = max over its events. Node score = max over incident event scores (and the unit score for process nodes). Edge score = `S(e)`.
- Reason record for every scored event (required for H3): rarity, novelty flag, covering motif ids, reason code.
- Ablation variant (off by default): mean of the top-k event scores instead of max.

### 8.7 Calibration and operating points (`scoring/calibrate.py`)

- All thresholds come from benign validation days. The node threshold is the smallest value such that mean flagged nodes per validation day is at most the budget `B`. Edge thresholds use the same rule.
- Budgets reported: `B` in `{5, 10, 25, 50, 100, 250}`; default operating point `25`.
- If no validation day is usable, use time-fold cross-validation over training days and document it.
- The identical procedure and budgets apply to every baseline. Also report threshold-free metrics (AUPR, ROC-AUC).

### 8.8 Causal chain assembly (`chains/`)

Inputs: scored events of one day; alert nodes `A` = nodes with score at least the node threshold.

1. Build the day graph in igraph (directed, information-flow direction, timestamps and event ids on edges). Load lazily by neighbourhood if the day does not fit memory.
2. Hub control: from training data build a hub list = node labels present in at least 20 percent of benign units (shared libraries, `/dev/null`, and similar) plus nodes above the 99.9th percentile of benign degree. Hubs cannot be intermediate nodes on connecting paths but may still be alerts.
3. Connect alerts: from each alert run a bounded time-respecting search in both causal directions (backward finds entry points, forward finds impact): depth at most `H = 5`, timestamps non-decreasing along the path, total span at most `3,600 s`. Edge cost `c(e) = 1 + beta*(1 - S_norm(e))` with `beta = 2`, so paths through anomalous edges are preferred. Keep the minimum-cost path for every connected alert pair and add its nodes and edges to the chain graph.
4. Chains = weakly connected components of the union. Chain score = sum of node scores over its alert nodes. Components with fewer than 2 alert nodes are recorded as orphans and excluded from the summary view by default; report results with and without orphans.
5. Rank chains per day, keep the top `K = 20`.
6. Complexity guard: at most `5,000` expanded nodes per alert, truncations logged.

### 8.9 Graph summarisation (`summary/compress.py`)

Per chain, each step reversible (the summary stores expansion maps back to raw event ids):

- a. Edge merging: parallel events with the same `(src, op, dst)` become one edge with count, first and last timestamp.
- b. Sibling grouping: non-alert nodes with the same label, same neighbour set and same operations (for example 300 temp files written by one process) become one group node with cardinality and member list. Alert nodes always stay individual.
- c. Chain contraction: linear runs of non-alert degree-2 nodes become one contracted edge annotated with the hidden labels.
- d. Context pruning: drop non-alert, non-bridging leaf nodes that carry hub labels.
- Metrics: edge compression ratio = raw events in the chain's induced subgraph divided by summary edges; node compression likewise; retention = share of alert nodes recoverable individually via the expansion maps (must be 100 percent by construction; test it).
- Exports: Cytoscape elements JSON, Graphviz DOT and SVG, CSV edge list.

### 8.10 Explanations (`summary/explain.py`)

Deterministic, template-based narrative per chain, ordered by time, with no language-model text and no invented facts: for each alert process or edge state what happened, which motif it deviated from or that the type was unseen, the motif support, and the rarity value. Optional stretch: a nearest-motif comparison (the same-type motif sharing the longest prefix with the unit) and a one-line counterfactual. No MITRE ATT&CK mapping unless added later and labelled heuristic.

### 8.11 Baselines (same splits, ground truth, budgets)

- **B1 Histogram (Unicorn/StreamSpot-style re-implementation)**: system-wide windows of `900 s`; features = histogram of 3-hop WL-style labels over abstract node and edge-operation labels, feature-hashed to `2^16` buckets; anomaly score = cosine distance to the `k` nearest (`k = 5`) benign training histograms. Native granularity is window level; node-level numbers flag all nodes of flagged windows, and that convention is stated wherever the numbers are shown.
- **B2 Isolation Forest on window features**: per process unit, features computed only from available columns (counts per `(direction, operation)`, distinct peers and peer labels, sequence length, token entropy, duration, repeat ratio). scikit-learn `IsolationForest` with 200 trees, trained on benign training units only, seeds `0` to `4`, reported as mean and standard deviation.
- **B3 PIDSMaker systems**: run Kairos and Orthrus unchanged in the PIDSMaker container on the same datasets and splits (the machine is a laptop with an RTX 4050, 6 GB VRAM; if a run does not fit in memory or time, record `NOT_RUN` with logs; never substitute published numbers as ours). Ingest their node-level scores through `baselines/pidsmaker_adapter.py` (documented in `docs/baselines.md`). Use at least 3 seeds if affordable.
- **Ablations of our method**: rarity only (`lambda = 0`), novelty only, Tier A only, Tier B only, no hub control, no summarisation, window sweep `W` in `{60, 300, 900}`.

### 8.12 Scalability and performance

- DuckDB `memory_limit` configurable (default `8 GB`) with an on-disk temp directory. Process one day at a time. Never load a whole dataset into pandas. Use column projection and per-day file pruning.
- Every run records events per second, peak RSS and wall time per stage.
- Streaming replay keeps bounded per-process state (evict on exit or idle timeout) and reports peak state size.

### 8.13 Parameter file

Implement `configs/default.yaml` containing every parameter above as the single source of truth:

```yaml
window: {width_s: 300, histogram_width_s: 900}
motifs: {min_support_frac: 0.01, min_support_abs: 5, max_len_seq: 6, gap_s: 60, max_edges_graph: 4, max_nodes_graph: 4, span_s: 60, fanout_cap: 50, max_patterns_per_type: 5000, min_days: 2, closed_only: true}
scoring: {alpha: 0.5, lambda_novelty: 1.0, sparse_type_min_units: 20, sparse_type_penalty: 1.0, aggregation: max}
calibration: {budgets: [5, 10, 25, 50, 100, 250], default_budget: 25}
chains: {depth: 5, max_span_s: 3600, beta: 2.0, hub_label_frac: 0.20, hub_degree_pct: 99.9, min_alerts: 2, top_k: 20, max_expanded_nodes: 5000}
runtime: {seed: 0, duckdb_memory_limit: 8GB, workers: 4}
```

## 9. EVALUATION PROTOCOL (`src/provchain/eval/`)

9.1 **Splits.** Read train, validation and test days, unused dates and attack windows from the PIDSMaker dataset config (Section 3). Every method uses the same days.

9.2 **Metrics and granularity** (computed on test days only):

- Node level: precision, recall, F1, AUPR, ROC-AUC and MCC against the PIDSMaker node-level ground truth. Two predicted sets for our method: (a) all alert nodes, (b) alert nodes inside kept chains. Connector and group nodes are context, not detections; they are scored separately as **summary precision** = malicious nodes / all nodes in the expanded summary.
- Edge level (**DERIVED** labels): an edge is malicious iff both endpoints are malicious. Predicted = alerted edges, and edges in the expanded summary.
- Graph level: a day graph is positive iff it overlaps an attack window; predicted positive iff at least one kept chain exists. Also per-attack detection: an attack counts as detected if a kept chain contains at least one of its malicious nodes.
- False positives per day: false alert nodes and false chains (chains with no malicious node) per day, reported separately for benign days and attack days.
- Detection latency (streaming replay): per attack, event-time of the first emitted alert that belongs to a chain with at least one malicious node, minus the attack-window start; also time to chain completion. Undetected attacks are reported as censored, never as zero.
- Compression: edge and node compression ratios, retention (Section 8.9), and analyst workload = flagged nodes per day for baselines versus chains and summary edges per day for ours.
- Explainability proxies: share of alerts with a complete reason record (must be 100 percent), summary precision, attack-node coverage of kept chains.
- Variance: seeded baselines use 5 seeds (B3: at least 3 if affordable) and report mean and standard deviation. Our method is deterministic; verify that.
- Uncertainty: there are few attack days, so report per-attack results and bootstrap confidence intervals over nodes, and state plainly that the intervals ignore day-level dependence. Do not overclaim.

9.3 Comparison tables are generated per dataset and budget: our method vs B1, B2, B3 and the ablations.

9.4 Sensitivity (optional, labelled): k-hop tolerance around ground truth is reported separately as `TOLERANCE` results and never mixed into the main tables.

9.5 Reproducibility: `make reproduce DATASET=cadets_e3` rebuilds all artifacts from downloaded data. Two runs with the same config must produce byte-identical motif catalogues and alert tables (compare hashes).

9.6 Results registry: table `runs(run_id, dataset, method, config_hash, git_commit, data_manifest_hash, seed, status, started_at, finished_at, metrics_json, artifacts_path)` with status in `{OK, FAILED, NOT_RUN}`. `make report` generates every table and figure in the docs and UI from this registry only.

9.7 Required outputs: attack-summary graphs (SVG and JSON), an alerts-per-day plot (nodes and chains per day, attack days marked, baselines overlaid), the motif catalogue, comparison tables, data-quality reports, and a performance table.

## 10. BACKEND AND API

FastAPI under `src/provchain/api`, versioned under `/api/v1`, Pydantic v2 schemas, OpenAPI at `/docs`. Long jobs (ingest, mine, score, evaluate) run in a worker process; the API exposes job status and Server-Sent Events progress. Pagination uses `limit` and `cursor`. Errors use `{"error": {"code", "message", "details"}}`. No endpoint returns data that was not produced by a registry run.

| Method and path | Purpose |
| --- | --- |
| `GET /health` | liveness and version |
| `GET /datasets` | in-scope datasets, tier, download status |
| `GET /datasets/{id}/profile` | data-quality report |
| `GET /datasets/{id}/days` | days, split role, attack windows |
| `GET /datasets/{id}/entities` | search nodes by type, label, text (paginated) |
| `POST /datasets/{id}/ingest` | start download and ingest job |
| `POST /runs` | start a run (dataset, config overrides, stages), returns `run_id` |
| `GET /runs`, `GET /runs/{id}` | list and detail of runs |
| `GET /runs/{id}/events` | SSE progress stream |
| `GET /runs/{id}/motifs` | catalogue, filter by type, tier, support, day |
| `GET /runs/{id}/motifs/{motif_id}` | motif detail with example embeddings |
| `GET /runs/{id}/alerts` | filter by day, minimum score, reason code |
| `GET /runs/{id}/chains` | ranked chains, filter by day |
| `GET /runs/{id}/chains/{chain_id}` | Cytoscape elements, narrative, chain metrics |
| `GET /runs/{id}/timeline` | alerts and chains per day |
| `GET /runs/{id}/metrics` | all metrics, `budget` parameter |
| `GET /compare?runs=a,b,c` | side-by-side metrics |
| `GET /runs/{id}/export?kind=&format=` | report, motifs, chains, alerts as html, json, csv, svg |
| `DELETE /runs/{id}` | remove a run and its artifacts |

## 11. FRONTEND AND USER EXPERIENCE

React 18 + TypeScript strict + Vite + Tailwind + TanStack Query + React Router. Cytoscape.js for attack graphs, Plotly.js for charts. TypeScript types are generated from the OpenAPI schema. Pages:

1. Overview: runs, datasets, headline metrics (from the API only), alerts-per-day sparkline.
2. Dataset explorer: daily volume, node-type mix, operation distribution, degree distribution, split roles, attack windows.
3. Preprocessing insights: cleaning counts, UNK rates, label vocabulary, orphan and duplicate rates.
4. Mining console: parameter form (from `default.yaml` with validation), launch, live progress via SSE, logs, resource usage.
5. Motif catalogue: filter and sort; motif detail with rendered subgraph and per-day support.
6. Alerts and chains: day selector, timeline with attack windows, alerts-per-day plot, ranked chain list.
7. Chain viewer: Cytoscape graph with time-ordered layout, expandable group nodes, colour by score, click a node or edge for its reason record, narrative side panel, toggle summary versus raw, export SVG, PNG and JSON.
8. Algorithm comparison: ours vs baselines vs ablations at a chosen budget, PR curves, recall versus false positives per day, latency plots, compression charts; `NOT_RUN` entries shown explicitly with reasons.
9. Performance: stage times, events per second, peak memory.
10. Reports: generate and download HTML, JSON and CSV reports.

Standards: loading, error and empty states everywhere; light and dark themes; keyboard accessible with WCAG AA contrast; responsive down to tablet; every number shows its run id in a tooltip; no mock data in the shipped build (dev fixtures only, behind a dev flag and visibly badged). Visual style: dense, calm, research-grade (neutral palette, one accent colour, tabular numerals, no decorative gradients). It should look like a real analytics platform, not a course project.

## 12. TESTING STRATEGY

- Unit: abstraction rules; windows; PrefixSpan vs brute force (hypothesis); temporal miner vs brute-force enumerator; closedness; stability filter; rarity properties (monotonic in count, unseen equals 1); novelty coverage; calibration returns the smallest threshold meeting the budget; hub control; time-respecting search never uses a backward-in-time edge; summarisation expands losslessly; metrics agree with scikit-learn; latency definition including censoring.
- Integration: full pipeline on `tests/fixtures/`, a tiny real slice of `CADETS_E3` cut by `scripts/make_fixture.py` (committed only if small, otherwise generated on demand). Tests that need real data skip with an explicit message when it is missing.
- API: pytest + httpx covering every endpoint, pagination, the error model, SSE and OpenAPI validity; a contract test that generated TypeScript types are current.
- Data validation: manifest versus Parquet checks, node-id referential integrity, timestamp ordering, ground-truth join coverage; exposed as `provchain data validate <dataset>`.
- Algorithm correctness: the oracles above plus batch-versus-streaming equivalence.
- Performance: pytest-benchmark on the fixture tracking events per second and peak RSS with a 25 percent regression threshold; full-dataset timings are recorded in run records, not asserted.
- Reproducibility: same config twice gives identical hashes; different worker counts give identical outputs.
- Frontend: Vitest component tests; a Playwright smoke test through the main flow (use the Antigravity browser agent and attach screenshots to the phase report).
- Coverage: target 85 percent on core modules; report it, do not game it.

## 13. DEVELOPMENT PHASES

### 13.0 Phase protocol (copy into `AGENTS.md`)

For every phase: (1) post a plan artifact; (2) inspect the repo and preserve working code; (3) implement; (4) run all validation commands; (5) write `docs/phase_reports/phase-N.md` with what was built, evidence (pasted command output), deviations, open risks and the ticked checklist; (6) commit; (7) stop and wait for `proceed`.

### Phase 1: Repository setup and architecture

- Tasks: scaffold the Section 5 tree; `pyproject.toml` (uv), ruff, mypy, pytest config; `Makefile` targets `setup lint typecheck test api web reproduce report`; Typer CLI `provchain` whose not-yet-built stages raise `NotImplementedError` with a clear message (the only place stubs are tolerated, and they must be listed in the report); `configs/default.yaml` per 8.13 with a typed, validating loader; Dockerfiles and compose skeleton; `.env.example`, `.gitignore`, `AGENTS.md`; docs skeleton; `web/` Vite + TypeScript + Tailwind scaffold.
- Deliverables: buildable repository, working tooling.
- Depends on: nothing.
- Acceptance: `make lint typecheck test` green; `provchain --help` lists every stage; `docker compose build` succeeds; the config loader rejects invalid parameters (tested).
- Validation: `make setup && make lint typecheck test && provchain --help && docker compose build`.
- Checklist: tree matches Section 5; config tested; `AGENTS.md` under 150 lines; `DECISIONS.md` started.

### Phase 2: Dataset acquisition and data engineering

- Tasks: `scripts/download_data.py` and `scripts/fetch_ground_truth.py`; manifest parser; schema discovery; DuckDB views; cleaning rules; data-quality report; abstraction rules and label vocabulary; ground-truth join; CLI `provchain data download|profile|validate`.
- Deliverables: `CADETS_E3` and `THEIA_E3` downloaded; discovered schema configs; list of real `operation` values; confirmed edge direction; data-quality reports (JSON and Markdown); ground-truth mapping report with unmatched ids.
- Depends on: Phase 1.
- Acceptance: row counts per manifest equal DuckDB counts; ground-truth match rate reported; re-running is idempotent; the unmappable-ground-truth blocker rule is implemented; everything runs inside the configured DuckDB memory limit; tests green.
- Validation: `provchain data download --datasets cadets_e3 theia_e3 && provchain data validate cadets_e3 && provchain data profile cadets_e3 && pytest tests/unit/data tests/integration -q`.
- Checklist: manifest hash recorded; UNK rates reported; GT provenance file written.

### Phase 3: Core data-mining algorithms

- Tasks (commit after each sub-step, each with its tests): 3a abstraction and windows; 3b PrefixSpan; 3c temporal motif miner and catalogue; 3d scoring and calibration; 3e chain assembly; 3f summarisation and explanations; 3g `provchain run` CLI wiring the stages and writing to the registry.
- Deliverables: all modules in Section 8, brute-force oracle tests, one recorded real run.
- Depends on: Phase 2.
- Acceptance: every oracle test passes; on a real `CADETS_E3` subset (`--limit-days 3`) mining completes, the catalogue is non-empty, every alert has a reason record, chain graphs export; the reproducibility test passes; truncation statistics are reported; the run is in the registry.
- Validation: `pytest tests/unit tests/repro -q && provchain run --dataset cadets_e3 --limit-days 3`.
- Checklist: no stubs remain; parameters only from config; every approximation (fan-out cap, pattern cap) logged.

### Phase 4: Backend and API

- Tasks: registry schema; job manager with SSE; routers per Section 10; pagination and error model; exports (JSON, CSV, Graphviz SVG); settings from environment.
- Deliverables: running API serving real Phase 3 runs.
- Depends on: Phase 3.
- Acceptance: every endpoint has tests; OpenAPI is valid; a job survives an API restart; API connections are read-only; no endpoint serves data outside a run.
- Validation: `pytest tests/api -q && uvicorn provchain.api.main:app & curl -s localhost:8000/api/v1/health`.
- Checklist: error model consistent; no secrets in logs.

### Phase 5: Frontend and dashboard

- Tasks: generate TypeScript types from OpenAPI; build the ten pages of Section 11; chain viewer; charts; theming; exports.
- Deliverables: production build of the dashboard.
- Depends on: Phase 4 and at least one real run.
- Acceptance: `npm run typecheck && npm run lint && npm run test && npm run build` pass; the Playwright smoke test passes against the real API; screenshots attached; a grep check shows no mock data in the production bundle.
- Validation: the commands above plus `npx playwright test`.
- Checklist: accessibility pass; all numbers traceable to run ids.

### Phase 6: Integration and testing

- Tasks: full train, validation and test pipeline on both Tier 1 datasets through CLI and UI; data-validation hooks; batch-versus-streaming equivalence; API contract test; benchmarks; fix defects found; coverage report.
- Deliverables: green full test suite, recorded Tier 1 runs.
- Depends on: Phases 3 to 5.
- Acceptance: both Tier 1 pipelines complete; all suites green; same hashes on repeated runs and across worker counts; coverage reported; known issues listed.
- Validation: `make test-all && make reproduce DATASET=cadets_e3`.
- Checklist: equivalence differences explained; peak memory within limit.

### Phase 7: Performance optimisation and evaluation

- Tasks: baselines B1 and B2; PIDSMaker container wiring and adapter for Kairos and Orthrus; metrics, latency, compression and ablations; budget sweep; profiling-guided optimisation (each optimisation proven output-identical by tests); Tier 2 datasets; Tier 3 only if time remains; generate all outputs in 9.7.
- Deliverables: populated results registry, comparison tables, alerts-per-day plot, motif catalogue, summary graphs, performance table.
- Depends on: Phase 6.
- Acceptance: registry rows are `OK`, `NOT_RUN` or `FAILED` and only from real runs; a test asserts all methods share splits, ground truth and budgets; metric code agrees with scikit-learn; `NOT_RUN` reasons documented; `make report` reproduces every figure.
- Validation: `provchain eval --dataset cadets_e3 --all-methods && make report && pytest tests/unit/eval tests/perf -q`.
- Checklist: no number in any document lacks a run id.

### Phase 8: Documentation and final deployment

- Tasks: README (quickstart in about ten commands), ARCHITECTURE, ALGORITHMS (math and pseudocode matching the code), EVALUATION (definitions and DERIVED conventions), LIMITATIONS, `baselines.md`, auto-generated `RESULTS.md`, dashboard user guide, production compose profile, `make reproduce`, release tag, final report.
- Deliverables: documented, deployable, reproducible repository.
- Depends on: Phase 7.
- Acceptance: from a fresh clone, following only the README, the dashboard comes up and a Tier 1 reproduction runs; a script verifies every number in docs maps to a registry row; link check passes.
- Validation: `docker compose up -d --build && curl -s localhost:8000/api/v1/health && make report && make docs-check`.
- Checklist: limitations section honest and specific.

## 14. DOCUMENTATION REQUIREMENTS

README, ARCHITECTURE (diagram plus data flow), ALGORITHMS (every formula and parameter), EVALUATION (every metric definition, split, budget, DERIVED convention), LIMITATIONS (incomplete DARPA provenance, contested labels, approximations such as fan-out truncation, OS differences, few attack instances, laptop-scale baseline runs), DECISIONS (ADRs), `baselines.md` (exact commands to run Kairos and Orthrus in the PIDSMaker container and ingest results), RESULTS (generated only), API reference (from OpenAPI), phase reports.

## 15. DEPLOYMENT

- Development host: Linux (Kali) with Docker. ProvChain itself needs no GPU; only the PIDSMaker baseline container uses the GPU (NVIDIA container toolkit required).
- `docker compose up --build` starts the API (port 8000) and the web app (port 5173 in dev, 80 in the production profile). `./data` and `./artifacts` are mounted as volumes; configuration comes from `.env`.
- Makefile entry points: `make setup`, `make test-all`, `make reproduce DATASET=<name>`, `make report`, `make docs-check`.
- Default resource limits are set through `runtime.duckdb_memory_limit` and `runtime.workers`; document how to lower them on smaller machines.

## 16. DEFINITION OF DONE AND FINAL REPORT

Done means: all eight phase reports exist with evidence; all test suites pass; the results registry contains only real runs; every required output in 9.7 exists; limitations are stated honestly. Your final message must summarise what works, what is `NOT_RUN` or `FAILED` and why, known limitations, and how to reproduce everything. Never claim state-of-the-art performance, and never describe a result you did not measure.

PROMPT END
