# TODO #007 — Pass cached account limits/usage into process_account

> **Priority:** 🟠 P1 — High
> **Status:** 📋 Preparing
> **Branch:** —
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** —

---

## Problem Statement

`get_account_limits()` (one `sacctmgr` call) and `get_account_usage()` (one `squeue --account=X` call) are both called **twice per account per iteration**:

1. In `filter_pending_jobs_by_account_capacity()` → via `check_account_capacity()` (lines ~103-105)
2. In `process_account()` (lines ~344, ~357)

The results computed in step 1 are discarded. Step 2 refetches the same data from Slurm. With 5 accounts, this wastes 10 Slurm subprocess calls per cycle.

### What fails today

| Accounts | Extra Slurm calls per cycle | Time wasted (2s each) |
|---|---|---|
| 5 | 10 | ~20s |
| 10 | 20 | ~40s |

---

## Goals

1. `get_account_limits()` and `get_account_usage()` are called **at most once per account per cycle**.
2. The cached results from `filter_pending_jobs_by_account_capacity` flow through to `process_account` with no extra queries.
3. `process_account` signature accepts optional pre-fetched limits/usage; falls back to querying if not provided (safe default).

## Non-Goals

- Persistent cross-iteration caching of account limits (limits rarely change but shouldn't be assumed stale-safe across minutes).
- Batching `sacctmgr` calls across accounts (tracked separately in #009).

---

## Design

### Architecture

```
filter_pending_jobs_by_account_capacity()
    └── check_account_capacity(account, jobs[0])
        ├── get_account_limits(account)   ← currently discarded
        └── get_account_usage(account)    ← currently discarded
        └── stores result in account_capacity_cache[account]

    return jobs_with_capacity_by_account,
           account_capacity_cache          ← NEW: return the cache too
                                            (limits + usage embedded in each entry)

process_accounts(pending, preemptable, node_mem_info, capacity_cache)
    └── process_account(..., limits=cache[acct]["limits"],
                              usage=cache[acct]["usage"])

process_account(account, pending, preemptable, node_mem_info,
                limits=None, usage=None)
    ├── if limits is None: get_account_limits(account)   ← fallback
    └── if usage is None: get_account_usage(account)     ← fallback
```

The `check_account_capacity` result dict already contains `"limits"` and `"usage"` keys — these just need to be threaded through rather than discarded.

### Key Decisions

- **Optional parameters with fallback** — `process_account` can still be called standalone (e.g. in tests or manual scripts) without the cache.
- **Return the cache from filter** — minimal interface change; `_run_once_inner` unpacks both return values.
- **Don't change `check_account_capacity`** — it already returns everything needed; this is purely a threading change.

---

## Implementation Plan

### Step 1 — Update `filter_pending_jobs_by_account_capacity` return value
Return `(jobs_with_capacity_by_account, account_capacity_cache)` instead of just the jobs dict. Cache entries already contain `{"limits": ..., "usage": ...}` from `check_account_capacity`.

### Step 2 — Update `_run_once_inner` caller
Unpack both return values; pass `capacity_cache` into `process_accounts`.

### Step 3 — Update `process_accounts` signature
Accept `capacity_cache: Dict[str, Dict] = None`; pass per-account limits/usage to `process_account`.

### Step 4 — Update `process_account` signature
Add `limits=None, usage=None` parameters. Use them if provided; fall back to querying if not.

---

## Implementation Checklist

- [ ] `filter_pending_jobs_by_account_capacity` returns `(jobs_dict, cache)`
- [ ] `_run_once_inner` unpacks and passes cache to `process_accounts`
- [ ] `process_accounts` accepts and passes cache to `process_account`
- [ ] `process_account` uses cached limits/usage when provided
- [ ] Existing tests pass unchanged
- [ ] New test: mock `get_account_limits`/`get_account_usage`; verify each called once per account despite both filter and process_account running

---

## Problems & Solutions

*(Add entries as encountered during implementation.)*

---

## Relationship to Other Tasks

- **#006 (scontrol cache):** Independent — different commands.
- **#009 (batch sacctmgr):** #009 reduces the first fetch; this eliminates the second.
