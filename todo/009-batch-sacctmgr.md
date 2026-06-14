# TODO #009 — Batch sacctmgr account limits into one call

> **Priority:** 🟡 P2 — Medium
> **Status:** 📋 Preparing
> **Branch:** —
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** —

---

## Problem Statement

`get_account_limits()` issues one `sacctmgr show assoc account=X ...` call per account (once for each pending account in the capacity filter, plus once per facility's `_regular_` parent in the pause check). With N accounts across F facilities, this is N + F sacctmgr subprocess calls per cycle.

A single `sacctmgr show assoc format=Account,Cluster,GrpTRES,GrpNodes,...  --parsable2` (no account filter) returns ALL associations in one call, which can then be looked up in Python.

### What fails today

| Scenario | sacctmgr calls | Batched equivalent |
|---|---|---|
| 5 accounts, 3 facilities | 8 | 1 |
| 10 accounts, 5 facilities | 15 | 1 |

---

## Goals

1. All account limit data fetched in **one `sacctmgr` call** per cycle.
2. Per-account lookup is a Python dict access (O(1)).
3. `get_account_limits(account)` interface preserved.
4. Facility pause detection (`_regular_` parent accounts) uses the same cache.

## Non-Goals

- Caching across cycles (association limits change rarely, but skipping a cycle's update could cause a missed pause detection).
- Changing return format of `get_account_limits`.

---

## Design

### Architecture

```
_sacctmgr_limits_cache: Dict[str, Optional[Dict]] = {}

get_account_limits_all() -> None     ← populates cache from one sacctmgr call
    sacctmgr show assoc format=... --parsable2 (no account filter)
    parse each row → _sacctmgr_limits_cache[account] = result_dict

get_account_limits(account) -> Optional[Dict]
    if account not in _sacctmgr_limits_cache:
        get_account_limits_all()    ← lazy load on first miss
    return _sacctmgr_limits_cache.get(account)

clear_sacctmgr_cache()              ← called at start of _run_once_inner
```

The lazy-load on first miss means `get_account_limits` still works correctly when called standalone.

### Key Decisions

- **One batch call, lazy-loaded** — no need to call `get_account_limits_all` explicitly from the orchestrator; the first call to `get_account_limits` triggers the batch fetch and subsequent calls hit the cache.
- **`clear_sacctmgr_cache()` in `_run_once_inner`** — same pattern as the scontrol cache (#006).
- **`None` sentinel for not-found accounts** — cache a `None` result to avoid re-fetching accounts that genuinely don't exist.

---

## Implementation Plan

### Step 1 — Add `_sacctmgr_limits_cache`, `get_account_limits_all`, `clear_sacctmgr_cache` in `slurm/accounts.py`

### Step 2 — Update `get_account_limits` to use cache
Check cache first; call `get_account_limits_all()` on first miss; return cached value.

### Step 3 — Call `clear_sacctmgr_cache()` in `_run_once_inner`
One line alongside `clear_scontrol_cache()` from #006.

### Step 4 — Update `conftest.py` fixture
Clear sacctmgr cache in `reset_global_state()`.

---

## Implementation Checklist

- [ ] `_sacctmgr_limits_cache` and helpers added
- [ ] `get_account_limits` uses cache with lazy batch load
- [ ] `clear_sacctmgr_cache()` called in `_run_once_inner`
- [ ] `conftest.py` fixture clears cache
- [ ] Existing tests pass unchanged
- [ ] New test: call `get_account_limits` for 3 different accounts; verify single sacctmgr subprocess call

---

## Relationship to Other Tasks

- **#006 (scontrol cache):** Same caching pattern — implement together or right after.
- **#007 (cache limits/usage):** #009 makes the first fetch of limits cheap; #007 eliminates the second fetch.
