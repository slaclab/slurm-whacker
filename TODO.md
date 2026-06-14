# Project Tasks

| # | Title | Priority | Status | Branch | PR |
|---|---|---|---|---|---|
| [001](todo/001-helper-extraction.md) | Extract shared parsing helpers | 🟠 P1 | ✅ Complete | main | — |
| [002](todo/002-module-split.md) | Module split | 🟡 P2 | ✅ Complete | main | — |
| [003](todo/003-slurm-command-error.md) | SlurmCommandError + subprocess timeout | 🟠 P1 | ✅ Complete | main | — |
| [004](todo/004-test-suite.md) | Automated test suite (pytest) | 🟠 P1 | ✅ Complete | main | — |
| [005](todo/005-metrics-export.md) | Structured metrics / observability export | 🟡 P2 | ⬜ Open | — | — |
| [006](todo/006-scontrol-cache.md) | Cache `scontrol show job -o` per cycle | 🟠 P1 | ✅ Complete | main | — |
| [007](todo/007-cache-limits-usage.md) | Pass cached account limits/usage into process_account | 🟠 P1 | ✅ Complete | main | — |
| [008](todo/008-batch-account-usage.md) | Batch account usage into one squeue call | 🟡 P2 | ✅ Complete | main | — |
| [009](todo/009-batch-sacctmgr.md) | Batch sacctmgr account limits into one call | 🟡 P2 | ✅ Complete | main | — |
| [010](todo/010-precompute-parse-account.md) | Precompute parse_account in sort key functions | 🟢 P3 | ✅ Complete | main | — |
| [011](todo/011-reuse-jobs-by-node.md) | Reuse jobs_by_node between calculate and select | 🟢 P3 | ✅ Complete | main | — |

**Summary:** 10 complete · 1 open

---

## Suggested sequencing

1. **#001 + #003** in parallel (independent, both P1) — extract helpers and add error handling
2. **#004** after #001 (test_helpers.py covers the new helpers)
3. **#002** after #001 and #003 (module split is mechanical once helpers and error class exist)
4. **#005** after #002 (metrics export benefits from stable log call sites)
5. **#006 + #007** in parallel (independent, both P1 efficiency) — biggest Slurm call reduction
6. **#008 + #009** after #006+#007 land (build on the same cache infrastructure)
7. **#010 + #011** together (trivial P3 Python cleanup, bundle in one PR)
