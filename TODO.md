# Project Tasks

| # | Title | Priority | Status | Branch | PR |
|---|---|---|---|---|---|
| [001](todo/001-helper-extraction.md) | Extract shared parsing helpers | 🟠 P1 | ✅ Complete | main | — |
| [002](todo/002-module-split.md) | Module split | 🟡 P2 | ✅ Complete | main | — |
| [003](todo/003-slurm-command-error.md) | SlurmCommandError + subprocess timeout | 🟠 P1 | ✅ Complete | main | — |
| [004](todo/004-test-suite.md) | Automated test suite (pytest) | 🟠 P1 | ✅ Complete | main | — |
| [005](todo/005-metrics-export.md) | Structured metrics / observability export | 🟡 P2 | ⬜ Open | — | — |

**Summary:** 4 complete · 1 open

---

## Suggested sequencing

1. **#001 + #003** in parallel (independent, both P1) — extract helpers and add error handling
2. **#004** after #001 (test_helpers.py covers the new helpers)
3. **#002** after #001 and #003 (module split is mechanical once helpers and error class exist)
4. **#005** after #002 (metrics export benefits from stable log call sites)
