# Known Limitations

Empirical limitations observed directly from downloaded datasets and toolchains. Updated as phases progress.

## Data-Layer Findings (Phase 2)

1. **Extreme missing file paths in `CADETS_E3`**: `file_node_table.path` is null on **2,260,767 / 2,303,164 rows (98.16%)**, flagged above the 20% UNK threshold. On `2018-04-06`, **67.90%** (`2,203,969 / 3,245,811`) of file-endpoint event references point to `file:UNK`. Missing paths are never fabricated.
2. **All `subject.path` rows null in `CADETS_E3`**: `subject_node_table.path` is null on **224,146 / 224,146 rows (100%)** while `subject_node_table.cmd` is populated on 100%. ProvChain falls back to `argv[0]` of `cmd` (ADR-007), yielding `0.00%` process UNK.
3. **High exact-duplicate event rate in `CADETS_E3`**: **19,981,880 / 36,484,667 raw events (54.77%)** share identical `(event_day, src_node, dst_node, operation, timestamp_rec)` and collapse with `dup_count`. By contrast, `THEIA_E3` has only `4,593 / 44,366,117` (`0.01%`) exact duplicates.
4. **Missing training partitions in HF `theia_e3`**: PIDSMaker's `config.py` lists `train_dates = 2018-04-02..2018-04-08`, whereas `pidsmaker/datasets/theia_e3` only provides `2018-04-03, 2018-04-04, 2018-04-05` (`2018-04-02, 2018-04-06, 2018-04-07, 2018-04-08` are absent). Validation (`2018-04-09`), unused (`2018-04-11`), and test (`2018-04-10, 2018-04-12, 2018-04-13`) days are all present.
5. **Cross-OS operation vocabulary divergence**: `CADETS_E3` (FreeBSD) observes 25 operations including `EVENT_FORK` (`223,311`), whereas `THEIA_E3` (Linux) observes 15 operations including `EVENT_CLONE` (`238,489`) and `EVENT_BOOT` (`3`). Parent-process tracking must use observed creation events per dataset rather than assuming one universal operation name.
6. **Netflow UNK rate in `THEIA_E3`**: `netflow_node_table` yields `28,241 / 186,100` (`15.18%`) `net:UNK` nodes (below the 20% flag threshold).
7. **Huge node degree skew**: Max raw node degree reaches **7,353,245** in `CADETS_E3` (p99.9 = `948.0`) and **14,924,392** in `THEIA_E3` (p99.9 = `3,765.6`), confirming hub control and fan-out caps are essential.
8. **Contested, small-sample ground truth**: Only 3 active attacks (`72` unique UUIDs) exist in `CADETS_E3` and 2 active attacks (`118` unique UUIDs) exist in `THEIA_E3` under the read-only Orthrus convention (`bf446441070288bf3cfe86f4e70ffbdc6d5ae911`). Evaluation intervals will remain limited by small attack count.
9. **Host environment constraints**: No `nvidia-smi` GPU is available (see ADR-004); Docker socket permissions block unprivileged `docker compose build` locally (see ADR-003).
