# TODO #008 — Batch account usage into one squeue call

> **Priority:** 🟡 P2 — Medium
> **Status:** 📋 Preparing
> **Branch:** —
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** —

---

## Problem Statement

`get_account_usage()` issues one `squeue --states=RUNNING --account=X` call **per account**. With N accounts having pending jobs, this is N separate subprocess calls to Slurm — each taking 1-3s on a loaded cluster.

The same running-job data is already implicitly available: `get_nodes_by_account()` fetches `squeue --states=RUNNING` (no account filter) in the same iteration, so the cluster-wide running job list is being queried at least twice.

### What fails today

| Accounts | squeue calls for usage | Batched equivalent |
|---|---|---|
| 5 | 5 | 1 |
| 10 | 10 | 1 |

---

## Goals

1. Running job data is fetched **once** with a single `squeue --states=RUNNING` call.
2. Per-account usage is computed by filtering the single result set in Python.
3. `get_account_usage(account)` interface preserved (returns same dict shape).
4. If called standalone (e.g. manual scripts), still works correctly.

## Non-Goals

- Merging this with `get_nodes_by_account` (separate concern — different fields).
- Changing `get_account_usage` return format.

---

## Design

### Architecture

```
get_account_usage_batch(accounts: Set[str]) -> Dict[str, Dict]
    └── squeue --states=RUNNING --format=... (no account filter)
        parse → per-account aggregation
        return {account: usage_dict, ...}

get_account_usage(account: str) -> Optional[Dict]
    └── get_account_usage_batch({account}).get(account)   ← thin wrapper
        (preserves single-account interface for tests and manual use)
```

`process_accounts` or the cache-threading from #007 can call `get_account_usage_batch` for all accounts at once.

### Key Decisions

- **New `get_account_usage_batch` function** — additive, doesn't break existing callers.
- **Single squeue format string** must include all fields currently fetched per-account: `%i|%u|%a|%q|%N|%Q|%t|%C|%m|%b|%P`.
- **Depends on #007 landing first** — once cache-threading is in place, the batch function replaces the individual calls naturally.

---

## Implementation Plan

### Step 1 — Add `get_account_usage_batch(accounts)` in `slurm/accounts.py`
Single squeue call; parse into per-account aggregation using the same logic as `get_account_usage`.

### Step 2 — Update `get_account_usage` as thin wrapper
`get_account_usage(account)` calls `get_account_usage_batch({account})`.

### Step 3 — Update `filter_pending_jobs_by_account_capacity` or cache-threading (#007)
Call `get_account_usage_batch(all_accounts)` once; distribute per-account results into the cache.

---

## Implementation Checklist

- [ ] `get_account_usage_batch` implemented and tested
- [ ] `get_account_usage` delegates to batch function
- [ ] Called once per cycle for all accounts, not per-account
- [ ] Existing tests pass unchanged
- [ ] New test: mock squeue; verify single call for 3-account batch

---

## Relationship to Other Tasks

- **#007 (cache limits/usage):** #007 should land first — the cache-threading infrastructure makes it easy to plug in the batch function.
- **#006 (scontrol cache):** Independent.
