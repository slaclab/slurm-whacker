# TODO #010 — Precompute parse_account in sort key functions

> **Priority:** 🟢 P3 — Low
> **Status:** 📋 Preparing
> **Branch:** —
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** —

---

## Problem Statement

`parse_account()` is called inside sort comparator key functions, causing it to be invoked multiple times per job during sorting:

1. `sort_jobs_by_priority()` (`analysis/resources.py`) — key function calls `parse_account(job.get("account", ""))` per element. Python's `sorted()` calls the key function once per element (not per comparison), so this is O(N) — acceptable but wasteful when called repeatedly on the same jobs across multiple partitions.

2. `select_jobs_to_terminate()` — an inner sort inside a per-node loop calls `parse_account(j.get("account", ""))` for each job on each node it appears on. A multi-node job is parsed multiple times.

`parse_account` uses a regex and dict construction — not expensive, but unnecessary when the same account string appears hundreds of times in a large cluster.

---

## Goals

1. `parse_account()` called **at most once per unique account string** per function invocation.
2. Sort key functions use a precomputed dict for repo lookups.
3. No behaviour change.

## Non-Goals

- Module-level account parse caching (overkill; account strings don't repeat across iterations meaningfully).
- Changing `parse_account` signature.

---

## Design

### Architecture

```python
# sort_jobs_by_priority — before
def get_sort_key(job):
    parsed = parse_account(job.get("account", ""))  # called per element
    ...

# sort_jobs_by_priority — after
account_cache = {job.get("account", ""): parse_account(job.get("account", ""))
                 for job in jobs}
def get_sort_key(job):
    parsed = account_cache[job.get("account", "")]  # O(1) dict lookup
    ...
```

Same pattern for the inner sort in `select_jobs_to_terminate`.

---

## Implementation Plan

### Step 1 — Update `sort_jobs_by_priority` in `analysis/resources.py`
Precompute `{account: parse_account(account)}` dict before the sort; use in key function.

### Step 2 — Update inner sort in `select_jobs_to_terminate`
Same treatment for the per-node sort loop.

---

## Implementation Checklist

- [ ] `sort_jobs_by_priority` precomputes account parse dict
- [ ] `select_jobs_to_terminate` inner sort precomputes account parse dict
- [ ] Existing tests pass unchanged

---

## Relationship to Other Tasks

- Independent of all other efficiency tasks.
- Trivial implementation — can be bundled with #011 in one PR.
