Architecture review complete. Written to `/sdf/home/y/ytl/k8s/slurm/slurm-whacker/todo/review/002-module-split/round-1-ar.md`.

**Status: PASS WITH WARNINGS**

Key findings:

1. **ISSUE-1 (HIGH):** `process_account` is mis-classified as analysis -- it calls Slurm I/O (`get_account_limits`, `get_account_usage`) and is orchestration glue. Placing it in `analysis/accounts.py` creates an `analysis/ -> slurm/` dependency that defeats the testability goal. Keep it in the orchestrator.

2. **ISSUE-2 (HIGH):** `filter_pending_jobs_by_account_capacity` spans all three layers (Slurm I/O, analysis, display). Keep in orchestrator for this PR; decompose later.

3. **ISSUE-3 (MEDIUM):** Global `VERBOSITY` + logging helpers used by 40+ functions across all modules. Plan needs to explicitly state where these live (recommend `helpers.py`).

4. **ISSUE-4 (MEDIUM):** Test backward compatibility -- 8 test files import from `kill_preemptable_jobs` directly. Plan says "tests pass unchanged" but does not explain how. Recommend updating test imports.

The revised dependency graph keeps `analysis/` as a pure computation layer with no Slurm I/O imports, making the orchestrator ~400 lines instead of ~200 but preserving clean module boundaries. Three ADRs drafted covering the I/O vs computation boundary, logging state ownership, and the pyproject.toml deferral.
