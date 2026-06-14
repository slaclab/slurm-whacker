# TODO #006 — Cache `scontrol show job -o` per cycle

> **Priority:** 🟠 P1 — High
> **Status:** 📋 Preparing
> **Branch:** —
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** —

---

## Problem Statement

`scontrol show job -o` dumps every job on the cluster — it is the most expensive Slurm query (O(all jobs), typically 2-10s on a loaded cluster). It is called **3-5 times per iteration** by three different functions that each need different fields from the same output:

| Caller | File | What it reads |
|---|---|---|
| `get_jobs_reqtres()` | `slurm/jobs.py` | `ReqTRES`, `OverSubscribe` |
| `get_alloc_tres_batch()` | `slurm/jobs.py` | `AllocTRES` |
| `get_node_job_statistics()` | `slurm/nodes.py` | `AllocTRES`, `JobState` |

Each call independently fetches and parses the entire cluster job list, extracting only the fields it needs and discarding the rest.

### What fails today

| Scenario | Current behaviour | Desired behaviour |
|---|---|---|
| 5-account run | 3 `scontrol` calls (~9s on busy cluster) | 1 `scontrol` call (~3s) |
| 100 pending jobs | Each batch of job IDs triggers a fresh full dump | One dump, shared across all callers |

---

## Goals

1. `scontrol show job -o` is called **exactly once per `_run_once_inner` invocation**.
2. All three current callers parse the same cached output without re-fetching.
3. Cache is strictly cycle-scoped — never persists across iterations (no stale data).
4. Existing function signatures unchanged (callers pass job_id lists; internal implementation uses cache).

## Non-Goals

- Caching `scontrol show node -o` (separate query, separate cadence).
- Persistent cross-iteration caching (risky — jobs finish between cycles).
- Changing caller interfaces.

---

## Design

### Architecture

Introduce a cycle-scoped cache in `slurm/jobs.py`. The simplest correct implementation is a module-level `_scontrol_jobs_cache` dict that is populated on first call within a cycle and cleared at the start of each `_run_once_inner`:

```
_run_once_inner()
    └── slurm.jobs.clear_scontrol_cache()   ← called once at entry

get_jobs_reqtres(job_ids)
    └── _get_scontrol_jobs()                ← populates cache on first call
        └── if cache empty: run_command(["scontrol", "show", "job", "-o"])
            parse → Dict[job_id → raw_fields_dict]
            store in _scontrol_jobs_cache

get_alloc_tres_batch(job_ids)
    └── _get_scontrol_jobs()                ← returns cached result

get_node_job_statistics()                   (slurm/nodes.py)
    └── import and call _get_scontrol_jobs()
```

### Key Decisions

- **Module-level dict, cleared explicitly** — simpler than a TTL timer; the orchestrator knows exactly when a cycle starts.
- **Parse once into `Dict[job_id → dict_of_fields]`** — each caller extracts its own fields from the shared dict rather than re-parsing raw lines.
- `clear_scontrol_cache()` called at the top of `_run_once_inner` (not at the end) — ensures a fresh start even if the previous iteration crashed mid-way.

---

## Implementation Plan

### Step 1 — Add `_scontrol_jobs_cache` and helpers in `slurm/jobs.py`
Add `_scontrol_jobs_cache: Dict[str, Dict] = {}` and two functions:
- `clear_scontrol_cache()` — clears the dict
- `_get_scontrol_jobs() -> Dict[str, Dict]` — populates on first call, returns cached on subsequent calls. Parses each `scontrol` line into a field dict keyed by job_id.

### Step 2 — Update `get_jobs_reqtres` to use `_get_scontrol_jobs()`
Replace the inline `run_command(["scontrol", "show", "job", "-o"])` + line-parsing with a lookup into the shared dict.

### Step 3 — Update `get_alloc_tres_batch` to use `_get_scontrol_jobs()`
Same replacement.

### Step 4 — Update `get_node_job_statistics` in `slurm/nodes.py`
The inline `scontrol` re-query in the AllocTRES lookup loop replaces with `_get_scontrol_jobs()`.

### Step 5 — Call `clear_scontrol_cache()` at top of `_run_once_inner`
One line at the start of `_run_once_inner` in `kill_preemptable_jobs.py`.

### Step 6 — Update `conftest.py` fixture
Clear the cache in `reset_global_state()` alongside `_nodelist_cache`.

---

## Implementation Checklist

- [ ] `_scontrol_jobs_cache` and helpers added to `slurm/jobs.py`
- [ ] `get_jobs_reqtres` uses cache
- [ ] `get_alloc_tres_batch` uses cache
- [ ] `get_node_job_statistics` uses cache
- [ ] `clear_scontrol_cache()` called in `_run_once_inner`
- [ ] `conftest.py` fixture clears cache
- [ ] Existing tests pass unchanged
- [ ] New test: calling `get_jobs_reqtres` + `get_alloc_tres_batch` in sequence only triggers one `scontrol` subprocess

---

## Problems & Solutions

*(Add entries as encountered during implementation.)*

---

## Open Questions

1. **Should `_get_scontrol_jobs` accept a subset of job_ids or always fetch all?** — Recommendation: always fetch all (that's what scontrol does; filtering by job_id requires multiple calls or `show job <id> <id> ...` which has ARG_MAX limits).

---

## Relationship to Other Tasks

- **#007 (cache account limits/usage):** Independent — different Slurm commands.
- **#002 (module split):** ✅ Complete — this lands cleanly in `slurm/jobs.py`.
