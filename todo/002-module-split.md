# TODO #002 — Module Split

> **Priority:** 🟡 P2 — Medium
> **Status:** ⬜ Open
> **Branch:** —
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** —

---

## Problem Statement

`kill_preemptable_jobs.py` is 4,626 lines and mixes Slurm command wrappers, resource math, display/table logic, and the CLI entry point in a single file. Adding features or fixing bugs requires reading the whole file for context. The analysis layer cannot be tested in isolation because it's entangled with I/O and logging calls.

### What fails today

| Scenario | Current behaviour | Desired behaviour |
|---|---|---|
| Want to test resource analysis logic | Must import entire 4,626-line module | Import only `analysis` module |
| Want to add a new Slurm query function | No clear home — gets appended anywhere | Clear location in `slurm/` wrappers |
| New contributor onboards | Must read 4,626 lines to understand structure | Reads one 200-line module for their area |

---

## Goals

1. `kill_preemptable_jobs.py` becomes a thin orchestrator (~200 lines).
2. `slurm/` module contains all squeue/scontrol/sacctmgr command wrappers.
3. `analysis/` module contains `calculate_minimum_jobs_needed`, `select_jobs_to_terminate`, `sort_jobs_by_priority`.
4. `display/` module contains all table and log helpers.
5. All existing tests pass unchanged after the split.
6. Zero logic changes — pure structural refactor.

## Non-Goals

- Any behaviour changes or bug fixes (do those in separate PRs).
- Adding new features.

---

## Design

### Architecture

```
kill_preemptable_jobs.py   ← CLI entry point + run_once() orchestration only
slurm/
  __init__.py
  commands.py              ← run_command(), SlurmCommandError
  jobs.py                  ← get_pending_jobs*, get_preemptable_jobs*, get_account_usage/limits
  nodes.py                 ← get_node_memory_info, get_node_job_statistics, expand_nodelist
analysis/
  __init__.py
  resources.py             ← calculate_minimum_jobs_needed, select_jobs_to_terminate
  accounts.py              ← process_account, process_accounts, filter_pending_jobs_by_account_capacity
  facilities.py            ← process_facility_consolidation, analyze_facility_node_distribution
display/
  __init__.py
  tables.py                ← TableColumn, display_table, display_*
  formatting.py            ← format_job_scope, format_account_user, format_partition_qos
```

### Key Decisions

- Split is purely structural — no logic changes allowed in this PR.
- `parse_account`, `parse_memory_to_gb`, `parse_gpu_count_from_tres`, `parse_job_array_count` go into a top-level `helpers.py` (shared by all layers).

---

## Implementation Plan

### Step 1 — Create directory structure and empty `__init__.py` files
No code moved yet. Just scaffolding.

### Step 2 — Move helpers to `helpers.py`
Pure functions with no imports from the main file. Tests pass immediately.

### Step 3 — Move `slurm/` layer
Command wrappers only. Depends on `helpers.py`.

### Step 4 — Move `display/` layer
No logic dependencies on `analysis/` or `slurm/`.

### Step 5 — Move `analysis/` layer
Depends on `slurm/` and `helpers/`.

### Step 6 — Thin out `kill_preemptable_jobs.py`
Only `run_once()`, `main()`, and the CLI option definitions remain.

### Step 7 — Run full test suite
All tests must pass unchanged.

---

## Implementation Checklist

- [ ] Directory structure created
- [ ] `helpers.py` extracted and tested
- [ ] `slurm/` layer extracted
- [ ] `display/` layer extracted
- [ ] `analysis/` layer extracted
- [ ] `kill_preemptable_jobs.py` thinned to orchestrator
- [ ] `make test` passes
- [ ] No logic changes (verified by diff review)

---

## Problems & Solutions

*(Add entries as encountered during implementation.)*

---

## Open Questions

1. **Should the package be installable (setup.py / pyproject.toml)?** — Recommendation: not yet; keep it as a script with local imports until there's a clear need.

---

## Relationship to Other Tasks

- **#001 (helper-extraction):** Must be complete before this task — the helpers need to exist and be tested before the split is mechanical.
- **#003 (slurm-command-error):** Should also be done before this split so error handling lives cleanly in `slurm/commands.py`.
