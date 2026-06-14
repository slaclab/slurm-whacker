# TODO #011 — Reuse jobs_by_node between calculate and select

> **Priority:** 🟢 P3 — Low
> **Status:** 📋 Preparing
> **Branch:** —
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** —

---

## Problem Statement

`jobs_by_node` (a `defaultdict(list)` mapping node names to the preemptable jobs on each node) is built **twice** per partition per account:

1. `calculate_minimum_jobs_needed()` (`analysis/resources.py`, line ~127) — builds it for memory analysis.
2. `select_jobs_to_terminate()` (`analysis/resources.py`, line ~487) — rebuilds it for the single-node CPU/GPU optimisation.

Both iterate the same `terminatable_jobs` list over the same `.nodes` values. On a large cluster with hundreds of preemptable jobs each spanning multiple nodes, this is redundant Python iteration.

---

## Goals

1. `jobs_by_node` built **once** per `(partition, account)` analysis.
2. Reused in `select_jobs_to_terminate` without rebuilding.
3. No behaviour change.

## Non-Goals

- Caching across partitions or accounts.
- Changing the public signatures of `calculate_minimum_jobs_needed` or `select_jobs_to_terminate`.

---

## Design

### Architecture

Return `jobs_by_node` as part of the analysis dict from `calculate_minimum_jobs_needed`, and use it in `select_jobs_to_terminate`:

```python
# calculate_minimum_jobs_needed — add to return dict
return {
    ...existing keys...,
    "jobs_by_node": dict(jobs_by_node),   ← NEW
}

# select_jobs_to_terminate — use from analysis
jobs_by_node = analysis.get("jobs_by_node")
if jobs_by_node is None:
    # fallback: rebuild (handles callers that don't pass it)
    jobs_by_node = defaultdict(list)
    for job in sorted_jobs:
        for node in job.get("nodes", []):
            if node in viable_nodes:
                jobs_by_node[node].append(job)
```

---

## Implementation Plan

### Step 1 — Add `jobs_by_node` to `calculate_minimum_jobs_needed` return dict
### Step 2 — Update `select_jobs_to_terminate` to use `analysis["jobs_by_node"]` when present

---

## Implementation Checklist

- [ ] `jobs_by_node` added to analysis return dict
- [ ] `select_jobs_to_terminate` uses it when present, rebuilds if absent
- [ ] Existing tests pass unchanged

---

## Relationship to Other Tasks

- Independent. Can be bundled with #010 in one PR.
