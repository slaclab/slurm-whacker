# TODO #002 — Module Split

> **Priority:** 🟡 P2 — Medium
> **Status:** ✅ Complete
> **Branch:** main
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** 2026-06-14

---

## Problem Statement

`kill_preemptable_jobs.py` is 4,600+ lines and mixes Slurm command wrappers, resource math, display/table logic, and the CLI entry point in a single file. Adding features or fixing bugs requires reading the whole file for context. The analysis layer cannot be tested in isolation because it's entangled with I/O and logging calls.

### What fails today

| Scenario | Current behaviour | Desired behaviour |
|---|---|---|
| Want to test resource analysis logic | Must import entire 4,600-line module | Import only `analysis` module |
| Want to add a new Slurm query function | No clear home — gets appended anywhere | Clear location in `slurm/` wrappers |
| New contributor onboards | Must read 4,600 lines for context | Reads one 200-line module for their area |

---

## Goals

1. `kill_preemptable_jobs.py` becomes a thin orchestrator (~300 lines).
2. `slurm/` module contains all Slurm command wrappers and account/node queries.
3. `analysis/` module contains pure computation: resource math and job selection.
4. `display/` module contains all table and formatting helpers.
5. `helpers.py` contains all pure parsing utilities (already partially extracted in #001).
6. All existing tests pass unchanged after the split.
7. Zero logic changes — pure structural refactor.

## Non-Goals

- Any behaviour changes or bug fixes (separate PRs).
- Adding new features.
- Making the package installable (pyproject.toml) — not yet needed.

---

## Design

### Architecture

```
kill_preemptable_jobs.py        ← CLI + run_once() orchestration only (~300 lines)
helpers.py                      ← pure parsing utilities (no I/O, no display)
logging_utils.py                ← VERBOSITY global, verbose_log/debug_log/trace_log, setup_logger
slurm/
  __init__.py
  commands.py                   ← SlurmCommandError, run_command(), kill_job()
  accounts.py                   ← get_account_limits, get_account_usage,
                                   check_account_capacity, is_facility_paused,
                                   get_facility_from_account, account_matches_filter
  jobs.py                       ← get_pending_jobs_with_assocgrpnodelimit,
                                   get_preemptable_jobs_on_nodes,
                                   get_nodes_with_only_preemptable_jobs,
                                   get_jobs_reqtres, get_alloc_tres_from_scontrol,
                                   get_alloc_tres_batch, get_nodes_by_account,
                                   get_partition_counts
  nodes.py                      ← expand_nodelist, get_node_memory_info,
                                   get_node_job_statistics, _nodelist_cache
analysis/
  __init__.py
  resources.py                  ← calculate_minimum_jobs_needed,
                                   select_jobs_to_terminate, parse_tres_value,
                                   sort_jobs_by_priority, group_jobs_by_partition
  facilities.py                 ← process_facility_consolidation,
                                   process_facility, analyze_facility_node_distribution,
                                   process_partition
display/
  __init__.py
  tables.py                     ← TableColumn, display_table, display_node_job_statistics,
                                   display_pending_jobs_summary, display_resource_analysis,
                                   display_all_jobs_with_status, display_facility_node_analysis,
                                   display_summary, display_consolidated_preemptable_jobs
  formatting.py                 ← format_job_scope, format_account_user,
                                   format_partition_qos, convert_memory_to_gb
```

### Dependency graph (one-way only, no cycles)

```
helpers.py          ← no internal dependencies
logging_utils.py    ← no internal dependencies
slurm/commands.py   ← no internal dependencies
slurm/accounts.py   ← slurm/commands, helpers, logging_utils
slurm/jobs.py       ← slurm/commands, slurm/nodes, helpers, logging_utils
slurm/nodes.py      ← slurm/commands, helpers, logging_utils
analysis/resources.py  ← helpers, logging_utils
analysis/facilities.py ← slurm/nodes, analysis/resources, display/tables,
                         display/formatting, helpers, logging_utils
display/tables.py      ← helpers, logging_utils
display/formatting.py  ← helpers
kill_preemptable_jobs.py ← everything (orchestrator)
```

### Complete function-to-module assignment

| Function / Class | Line | Module | Tested? |
|---|---|---|---|
| `SlurmCommandError` | 37 | `slurm/commands.py` | ✅ |
| `verbose_log` | 41 | `logging_utils.py` | — |
| `format_job_scope` | 52 | `display/formatting.py` | ✅ |
| `format_account_user` | 77 | `display/formatting.py` | ✅ |
| `format_partition_qos` | 98 | `display/formatting.py` | ✅ |
| `debug_log` | 112 | `logging_utils.py` | — |
| `trace_log` | 123 | `logging_utils.py` | — |
| `setup_logger` | 134 | `logging_utils.py` | — |
| `run_command` | 202 | `slurm/commands.py` | ✅ |
| `convert_memory_to_gb` | 223 | `display/formatting.py` | ✅ |
| `parse_memory_to_gb` | 244 | `helpers.py` | ✅ |
| `parse_gpu_count_from_tres` | 271 | `helpers.py` | ✅ |
| `parse_account` | 309 | `helpers.py` | ✅ |
| `parse_job_array_count` | 336 | `helpers.py` | ✅ |
| `TableColumn` | 386 | `display/tables.py` | — |
| `display_table` | 427 | `display/tables.py` | — |
| `get_account_limits` | 486 | `slurm/accounts.py` | mocked |
| `get_account_usage` | 601 | `slurm/accounts.py` | mocked |
| `check_account_capacity` | 771 | `slurm/accounts.py` | ❌ **HIGH** |
| `get_facility_from_account` | 898 | `slurm/accounts.py` | ✅ |
| `is_facility_paused` | 906 | `slurm/accounts.py` | ❌ MEDIUM |
| `account_matches_filter` | 949 | `helpers.py` | ✅ |
| `get_jobs_reqtres` | 983 | `slurm/jobs.py` | mocked |
| `get_pending_jobs_with_assocgrpnodelimit` | 1054 | `slurm/jobs.py` | mocked |
| `get_nodes_by_account` | 1191 | `slurm/jobs.py` | — |
| `expand_nodelist` | 1258 | `slurm/nodes.py` | — |
| `get_node_memory_info` | 1295 | `slurm/nodes.py` | — |
| `get_alloc_tres_from_scontrol` | 1389 | `slurm/jobs.py` | — |
| `get_alloc_tres_batch` | 1407 | `slurm/jobs.py` | mocked |
| `get_preemptable_jobs_on_nodes` | 1473 | `slurm/jobs.py` | mocked |
| `get_nodes_with_only_preemptable_jobs` | 1608 | `slurm/jobs.py` | ❌ **HIGH** |
| `process_exclusive_pending_jobs` | 1705 | `kill_preemptable_jobs.py` | ❌ **HIGH** |
| `get_node_job_statistics` | 1810 | `slurm/nodes.py` | — |
| `display_node_job_statistics` | 2078 | `display/tables.py` | — |
| `parse_tres_value` | 2182 | `analysis/resources.py` | ✅ |
| `calculate_minimum_jobs_needed` | 2209 | `analysis/resources.py` | ✅ |
| `sort_jobs_by_priority` | 2543 | `analysis/resources.py` | ✅ |
| `kill_job` | 2567 | `slurm/commands.py` | ❌ MEDIUM |
| `get_partition_counts` | 2579 | `slurm/jobs.py` | — |
| `display_pending_jobs_summary` | 2609 | `display/tables.py` | — |
| `display_resource_analysis` | 2746 | `display/tables.py` | — |
| `select_jobs_to_terminate` | 2802 | `analysis/resources.py` | ✅ |
| `display_all_jobs_with_status` | 2991 | `display/tables.py` | — |
| `execute_job_termination` | 3053 | `kill_preemptable_jobs.py` | ❌ MEDIUM |
| `group_jobs_by_partition` | 3092 | `analysis/resources.py` | ✅ |
| `process_partition` | 3109 | `kill_preemptable_jobs.py` | — |
| `process_facility_consolidation` | 3160 | `analysis/facilities.py` | — |
| `process_facility` | 3192 | `analysis/facilities.py` | — |
| `analyze_facility_node_distribution` | 3281 | `analysis/facilities.py` | — |
| `display_facility_node_analysis` | 3337 | `display/tables.py` | — |
| `display_summary` | 3378 | `display/tables.py` | — |
| `display_consolidated_preemptable_jobs` | 3449 | `display/tables.py` | — |
| `execute_account_terminations` | 3538 | `kill_preemptable_jobs.py` | ❌ **HIGH** |
| `filter_pending_jobs_by_account_capacity` | 3665 | `kill_preemptable_jobs.py` | ✅ (indirect) |
| `get_nodes_for_pending_jobs` | 3888 | `kill_preemptable_jobs.py` | — |
| `get_and_filter_preemptable_jobs` | 3944 | `kill_preemptable_jobs.py` | — |
| `process_account` | 3993 | `kill_preemptable_jobs.py` | ✅ |
| `process_accounts` | 4190 | `kill_preemptable_jobs.py` | — |
| `run_once` | 4233 | `kill_preemptable_jobs.py` | ✅ (error path) |
| `_run_once_inner` | 4250 | `kill_preemptable_jobs.py` | — |
| `main` | 4423 | `kill_preemptable_jobs.py` | — |
| `VERBOSITY` global | 34 | `logging_utils.py` | — |
| `_nodelist_cache` global | ~1259 | `slurm/nodes.py` | — |
| `HAS_HOSTLIST` global | ~28 | `slurm/nodes.py` | — |

### Key decisions

- **`process_account` stays in orchestrator** — it coordinates slurm I/O + analysis + helpers. Moving it to `analysis/accounts.py` would force that layer to import from `slurm/`, making it an orchestration module dressed as analysis. It and its callers (`process_accounts`, `filter_pending_jobs_by_account_capacity`, `get_nodes_for_pending_jobs`, `get_and_filter_preemptable_jobs`, `process_exclusive_pending_jobs`, `execute_account_terminations`, `execute_job_termination`, `process_partition`) all stay in the orchestrator.
- **`analysis/facilities.py` may call `display/`** — `process_facility` calls display functions directly. This is an accepted one-way dependency (`analysis/ → display/`); it does not create a cycle. Document explicitly.
- **New `logging_utils.py`** — `VERBOSITY`, `verbose_log`, `debug_log`, `trace_log`, `setup_logger` all move here. Every module needs these, so they can't live in any one layer module.
- **`convert_memory_to_gb` goes to `display/formatting.py`** — it returns a formatted string, not a float. It is a display helper, not a parser.
- **`account_matches_filter` goes to `helpers.py`** — pure function with no I/O, despite needing `parse_account`. No slurm dependency.

---

## Pre-implementation safety reviews

### Opus review (2026-06-14)

Full function audit against the original plan. Four issues found:

1. **`process_account` mis-classified** in original plan (`analysis/accounts.py`). It orchestrates across layers — corrected to stay in `kill_preemptable_jobs.py`.
2. **~20 functions unassigned** in original plan. Full assignment table now in Design section above.
3. **`analysis/ → display/` dependency** in `process_facility` and `process_accounts`. Accepted as one-way; documented explicitly in dependency graph.
4. **`conftest.py` will need updating** after split — `reset_global_state()` references `kjp.VERBOSITY` and `kjp._nodelist_cache` which will move to `logging_utils` and `slurm/nodes` respectively.

### Coverage gaps — must add tests BEFORE split

These are high-risk functions with no coverage that will be harder to test in isolation once they move:

| Function | Risk | Why |
|---|---|---|
| `check_account_capacity` (line 771) | **HIGH** | Decides whether any jobs get processed; currently zero direct tests |
| `process_exclusive_pending_jobs` (line 1705) | **HIGH** | Entire exclusive job path has zero coverage |
| `get_nodes_with_only_preemptable_jobs` (line 1608) | **HIGH** | Feeds the exclusive path; zero coverage |
| `execute_account_terminations` (line 3538) | **HIGH** | The actual kill path — only tested via broader mocked flow |
| `is_facility_paused` (line 906) | MEDIUM | Only mocked indirectly in test_business_logic.py |
| `kill_job` (line 2567) | MEDIUM | Side-effecting; no unit test |

---

## Implementation Plan

### Step 0 — Add missing tests (prerequisite)
Before moving a single function, add tests for the HIGH-risk untested paths listed above. These are the functions most likely to silently break during a mechanical refactor. See Test Plan below.

### Step 1 — Create directory structure and empty `__init__.py` files
No code moved yet. Just scaffolding.

### Step 2 — Create `logging_utils.py`
Move `VERBOSITY`, `verbose_log`, `debug_log`, `trace_log`, `setup_logger`. Update all callers. Update `conftest.py` fixture to reference `logging_utils.VERBOSITY`.

### Step 3 — Move `helpers.py` additions
`convert_memory_to_gb` stays in `display/formatting.py` (Step 5). `account_matches_filter` moves to `helpers.py`. `parse_tres_value` moves to `analysis/resources.py` (Step 6).

### Step 4 — Move `slurm/` layer
`slurm/commands.py` first (no deps), then `slurm/nodes.py`, then `slurm/accounts.py`, then `slurm/jobs.py`. Run tests after each file.

### Step 5 — Move `display/` layer
`display/formatting.py` first (no logic deps), then `display/tables.py`. Run tests.

### Step 6 — Move `analysis/` layer
`analysis/resources.py` first (pure), then `analysis/facilities.py`. Run tests.

### Step 7 — Thin `kill_preemptable_jobs.py`
Only orchestration functions remain (see assignment table). Run full suite.

### Step 8 — Update `conftest.py`
Fix `reset_global_state` to reference `logging_utils.VERBOSITY` and `slurm.nodes._nodelist_cache`.

---

## Implementation Checklist

- [ ] Tests added for `check_account_capacity`, `process_exclusive_pending_jobs`, `get_nodes_with_only_preemptable_jobs`, `execute_account_terminations`, `is_facility_paused`, `kill_job`
- [ ] `logging_utils.py` created, all callers updated, conftest.py updated
- [ ] `slurm/` layer extracted (commands → nodes → accounts → jobs)
- [ ] `display/` layer extracted (formatting → tables)
- [ ] `analysis/` layer extracted (resources → facilities)
- [ ] `kill_preemptable_jobs.py` thinned to orchestrator only
- [ ] `make test` passes — all 120 tests green
- [ ] `git diff` reviewed: zero logic changes, only moves and import updates

---

## Test Plan

### Tests to add before split (Step 0)

**`check_account_capacity` (slurm/accounts.py)**
- CPU over-limit → returns `{"has_capacity": False, ...}`
- GPU over-limit → returns `{"has_capacity": False, ...}`
- Within limits → returns `{"has_capacity": True, ...}`
- At exact limit → returns `{"has_capacity": False, ...}` (GrpNodeLimit = no headroom)

**`is_facility_paused` (slurm/accounts.py)**
- Mock `get_account_limits` returning a paused flag → assert `(True, reason)`
- Mock `get_account_limits` returning not paused → assert `(False, None)`

**`get_nodes_with_only_preemptable_jobs` (slurm/jobs.py)**
- Mock `run_command` returning squeue output with mixed preemptable/non-preemptable jobs
- Assert nodes with non-preemptable jobs are excluded
- Assert nodes with only preemptable jobs are returned with their job list

**`process_exclusive_pending_jobs` (orchestrator)**
- Mock `get_nodes_with_only_preemptable_jobs` returning nodes → assert returns jobs to terminate
- Empty nodes returned → assert returns empty dict

**`execute_account_terminations` (orchestrator)**
- Mock `kill_job` → assert called for correct job IDs
- `dry_run=True` → assert `kill_job` NOT called

**`kill_job` (slurm/commands.py)**
- Mock `run_command` success → assert returns True
- Mock `run_command` raising `SlurmCommandError` → assert returns False

---

## Problems & Solutions

*(Add entries as encountered during implementation.)*

---

## Open Questions

1. **Should the package be installable (setup.py / pyproject.toml)?** — Recommendation: not yet; keep it as a script with local imports until there's a clear need.

---

## Relationship to Other Tasks

- **#001 (helper-extraction):** ✅ Complete — prerequisites met.
- **#003 (slurm-command-error):** ✅ Complete — `SlurmCommandError` exists and will move cleanly to `slurm/commands.py`.
- **#005 (metrics-export):** Should be done after this split so log call sites are stable in their final locations.
