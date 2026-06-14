# TODO #007 — Pass cached account limits/usage into process_account

> **Priority:** 🟠 P1 — High
> **Status:** ✅ Complete
> **Branch:** main
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** 2026-06-14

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

#### Before (current, two full fetches per account per cycle)

```
_run_once_inner()  [kill_preemptable_jobs.py ~line 792]
  │
  ├─► filter_pending_jobs_by_account_capacity(pending_jobs_by_account)
  │       for account, jobs in pending_jobs_by_account.items():
  │           capacity_check = check_account_capacity(account, jobs[0])
  │               ├─► get_account_limits(account)   ← sacctmgr subprocess  [accounts.py:259]
  │               └─► get_account_usage(account)    ← squeue subprocess     [accounts.py:270]
  │           account_capacity_cache[account] = capacity_check  # stored locally
  │       return jobs_with_capacity_by_account  # ← cache DISCARDED, only jobs returned
  │
  └─► process_accounts(non_exclusive_jobs_by_account, preemptable_jobs, node_mem_info)
          for account in accounts:
              process_account(account, ...)
                  ├─► get_account_limits(account)   ← sacctmgr subprocess AGAIN  [~line 343]
                  └─► get_account_usage(account)    ← squeue subprocess AGAIN     [~line 357]
```

#### After (cache threaded through, one fetch per account per cycle)

```
_run_once_inner()  [kill_preemptable_jobs.py ~line 792]
  │
  ├─► filter_pending_jobs_by_account_capacity(pending_jobs_by_account)
  │       for account, jobs in pending_jobs_by_account.items():
  │           capacity_check = check_account_capacity(account, jobs[0])
  │               ├─► get_account_limits(account)   ← sacctmgr subprocess (once)
  │               └─► get_account_usage(account)    ← squeue subprocess    (once)
  │           account_capacity_cache[account] = capacity_check
  │       return (jobs_with_capacity_by_account, account_capacity_cache)  # ← BOTH returned
  │
  ├─  pending_jobs_by_account, capacity_cache = filter_pending_jobs_by_account_capacity(...)
  │
  └─► process_accounts(non_exclusive_jobs_by_account, preemptable_jobs,
                        node_mem_info, capacity_cache=capacity_cache)
          for account in accounts:
              cached = capacity_cache.get(account, {}) if capacity_cache else {}
              process_account(account, ...,
                              limits=cached.get("limits"),
                              usage=cached.get("usage"))
                  ├─  if limits is None: get_account_limits(account)  ← fallback only
                  └─  if usage is None:  get_account_usage(account)   ← fallback only
```

#### Cache entry structure (already produced by `check_account_capacity`, accounts.py:315)

```python
account_capacity_cache[account] = {
    "has_capacity": bool,
    "limits": <return value of get_account_limits()>,   # Dict or None
    "usage":  <return value of get_account_usage()>,    # Dict or None
    "available": {"nodes": ..., "cpus": ..., "mem_gb": ..., "gpus": ...},
    "required":  {"nodes": ..., "cpus": ..., "mem_gb": ..., "gpus": ...},
    "blocking_resources": [...],
    "reason": str,
}
```

### Concrete Function Signatures

```python
# kill_preemptable_jobs.py

def filter_pending_jobs_by_account_capacity(
    pending_jobs_by_account: Dict[str, List[Dict[str, Any]]]
) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, Dict]]:
    """Filter pending jobs to only those whose accounts have remaining capacity.

    Returns:
        (jobs_with_capacity_by_account, account_capacity_cache)
        account_capacity_cache maps account -> check_account_capacity() result dict.
        Accounts skipped due to paused facility are NOT in the cache.
    """

def process_accounts(
    pending_jobs_by_account: Dict[str, List[Dict[str, Any]]],
    preemptable_jobs: List[Dict[str, Any]],
    node_mem_info: Dict[str, Dict[str, float]],
    capacity_cache: Optional[Dict[str, Dict]] = None,
) -> List[Dict]:

def process_account(
    account: str,
    pending_jobs: List[Dict[str, Any]],
    preemptable_jobs: List[Dict[str, Any]],
    node_mem_info: Dict[str, Dict[str, float]],
    limits: Optional[Dict[str, Any]] = None,
    usage: Optional[Dict[str, Any]] = None,
) -> Dict:
```

### Call-site change in `_run_once_inner` (~line 792)

```python
# Before:
pending_jobs_by_account = filter_pending_jobs_by_account_capacity(pending_jobs_by_account)

# After:
pending_jobs_by_account, capacity_cache = filter_pending_jobs_by_account_capacity(pending_jobs_by_account)
```

And at ~line 838:

```python
# Before:
account_results = process_accounts(dict(non_exclusive_jobs_by_account), preemptable_jobs, node_mem_info)

# After:
account_results = process_accounts(dict(non_exclusive_jobs_by_account), preemptable_jobs, node_mem_info,
                                   capacity_cache=capacity_cache)
```

### Key Decisions

- **Optional parameters with fallback** — `process_account` can still be called standalone (e.g. in tests or manual scripts) without the cache. The `None` default means existing call sites (tests that patch `get_account_limits`/`get_account_usage` directly) continue to work unchanged.
- **Return the cache from filter** — minimal interface change; `_run_once_inner` unpacks both return values.
- **Don't change `check_account_capacity`** — it already returns `"limits"` and `"usage"` keys (accounts.py:315–318); this is purely a threading change.
- **`capacity_cache` is keyed only by accounts that pass the capacity check** — accounts at limit are not in `jobs_with_capacity_by_account` and thus will never be passed to `process_account`, so missing cache keys are not a concern for the mainline path.
- **Paused-facility accounts** — they exit early in `filter_pending_jobs_by_account_capacity` (line ~94) and are never in `account_capacity_cache`. They also never reach `process_account`. No special handling needed.
- **`process_accounts` receives accounts from `non_exclusive_jobs_by_account`** (line ~838), not from `pending_jobs_by_account` directly. The split happens after `filter_pending_jobs_by_account_capacity` returns, so all accounts in `non_exclusive_jobs_by_account` are a subset of those in `capacity_cache`. The `.get(account, {})` guard in `process_accounts` covers any edge case.

### Edge Cases

| Scenario | Behaviour |
|---|---|
| `capacity_cache` is `None` (e.g. `process_accounts` called directly in a test without cache) | `cached = {}` so `limits=None`, `usage=None`; `process_account` falls back to Slurm queries. Existing behaviour preserved. |
| Account in `capacity_cache` has `"limits": None` (sacctmgr returned nothing) | `process_account` receives `limits=None`, hits `if not account_limits` at line 344, logs warning, returns early. Same behaviour as today. |
| Account in `capacity_cache` has `"usage": None` (no current usage) | `process_account` receives `usage=None`, hits `if not account_usage` at line 358, fills zero-usage dict. Same behaviour as today. |
| Account appears in `non_exclusive_jobs_by_account` but NOT in `capacity_cache` | Can only happen if `filter_pending_jobs_by_account_capacity` had no jobs for the account (`if jobs:` guard at line 103). `capacity_cache.get(account, {})` returns `{}`, so both `limits=None` and `usage=None` — Slurm queries fire as fallback. |
| Empty `pending_jobs_by_account` input | `filter_pending_jobs_by_account_capacity` returns `({}, {})`. `_run_once_inner` checks `if not pending_jobs_by_account` and returns early before reaching `process_accounts`. No change in behaviour. |

---

## Implementation Plan

### Step 1 — Update `filter_pending_jobs_by_account_capacity` return value (kill_preemptable_jobs.py:64)

Change the function signature return type annotation from `Dict[str, List[Dict[str, Any]]]` to `Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, Dict]]`.

At the end of the function body (currently line ~155, after building `all_pending_jobs` and the display table), change the final `return jobs_with_capacity_by_account` to:

```python
return jobs_with_capacity_by_account, account_capacity_cache
```

Add `Tuple` to the `typing` import at the top of the file if not already present.

Note: `account_capacity_cache` is already populated at line 105 for every account that has jobs and is not paused. No other changes inside the function body are needed.

### Step 2 — Update `_run_once_inner` caller (kill_preemptable_jobs.py:792)

Change the assignment line from:

```python
pending_jobs_by_account = filter_pending_jobs_by_account_capacity(pending_jobs_by_account)
```

to:

```python
pending_jobs_by_account, capacity_cache = filter_pending_jobs_by_account_capacity(pending_jobs_by_account)
```

The `if not pending_jobs_by_account:` guard at line 793 continues to work correctly because it tests the first element of the tuple (the jobs dict).

### Step 3 — Update `process_accounts` signature and body (kill_preemptable_jobs.py:508)

Add the `capacity_cache` parameter:

```python
def process_accounts(
    pending_jobs_by_account: Dict[str, List[Dict[str, Any]]],
    preemptable_jobs: List[Dict[str, Any]],
    node_mem_info: Dict[str, Dict[str, float]],
    capacity_cache: Optional[Dict[str, Dict]] = None,
) -> List[Dict]:
```

Inside the `for account in accounts:` loop (currently line ~518), replace the `process_account(...)` call with:

```python
cached = capacity_cache.get(account, {}) if capacity_cache else {}
result = process_account(
    account,
    pending_jobs_by_account[account],
    preemptable_jobs,
    node_mem_info if node_mem_info else {},
    limits=cached.get("limits"),
    usage=cached.get("usage"),
)
```

Add `Optional` to the `typing` import if not already present.

### Step 4 — Update `process_account` signature and body (kill_preemptable_jobs.py:334)

Change the signature to:

```python
def process_account(
    account: str,
    pending_jobs: List[Dict[str, Any]],
    preemptable_jobs: List[Dict[str, Any]],
    node_mem_info: Dict[str, Dict[str, float]],
    limits: Optional[Dict[str, Any]] = None,
    usage: Optional[Dict[str, Any]] = None,
) -> Dict:
```

Replace the `get_account_limits` call at line 343:

```python
# Before:
account_limits = get_account_limits(account)

# After:
account_limits = limits if limits is not None else get_account_limits(account)
```

Replace the `get_account_usage` call at line 357:

```python
# Before:
account_usage = get_account_usage(account)

# After:
account_usage = usage if usage is not None else get_account_usage(account)
```

No other changes to `process_account` are needed — the rest of the function body uses `account_limits` and `account_usage` local variables which are now populated from the cache when available.

### Step 5 — Update the `_run_once_inner` call site for `process_accounts` (kill_preemptable_jobs.py:838)

Change:

```python
account_results = process_accounts(dict(non_exclusive_jobs_by_account), preemptable_jobs, node_mem_info)
```

to:

```python
account_results = process_accounts(dict(non_exclusive_jobs_by_account), preemptable_jobs, node_mem_info,
                                   capacity_cache=capacity_cache)
```

### Step 6 — Run existing tests to confirm no regressions

```
pytest tests/test_business_logic.py tests/test_preemption_logic.py -v
```

All existing tests patch `get_account_limits`/`get_account_usage` directly on `kjp` and call `process_account` without the new `limits`/`usage` kwargs. With both defaulting to `None`, the fallback path fires and the tests are unaffected.

---

## Test Plan

All new tests belong in `tests/test_business_logic.py` (existing integration-style suite) or `tests/test_preemption_logic.py` (unit tests for `check_account_capacity`). Tests mock at the Slurm I/O boundary — `get_account_limits` and `get_account_usage` — not at higher levels.

### TC-1: `filter_pending_jobs_by_account_capacity` returns a tuple

**File:** `tests/test_business_logic.py`
**Class:** `TestFilterPendingJobsByAccountCapacity` (new class)

Assert that calling `filter_pending_jobs_by_account_capacity({"acct": [job]})` returns a 2-tuple where the first element is a dict and the second element is a dict. This guards against a regression where the function is changed back to returning only the jobs dict.

### TC-2: `filter_pending_jobs_by_account_capacity` cache contains limits and usage

**File:** `tests/test_business_logic.py`

With a single account and `check_account_capacity` returning a fixture with `{"has_capacity": True, "limits": <limits_fixture>, "usage": <usage_fixture>, ...}`, assert that `capacity_cache["acct"]["limits"]` equals the limits fixture and `capacity_cache["acct"]["usage"]` equals the usage fixture.

### TC-3: `get_account_limits` and `get_account_usage` each called exactly once per account when cache is passed

**File:** `tests/test_business_logic.py`
**Class:** `TestCacheLimitsUsage` (new class)

This is the core regression guard. Set up two accounts (`acct_a`, `acct_b`), each with one pending job and one preemptable job. Run the full `filter_pending_jobs_by_account_capacity` → `process_accounts` pipeline with the cache threaded through. Assert that `get_account_limits` was called exactly twice total (once per account) and `get_account_usage` was called exactly twice total. Use `unittest.mock.patch` with `call_count` assertion.

### TC-4: `process_account` uses pre-supplied limits without calling `get_account_limits`

**File:** `tests/test_business_logic.py`

Call `process_account(account, pending, preemptable, node_mem, limits=<fixture>)` with `get_account_limits` patched to `MagicMock()`. Assert `get_account_limits.call_count == 0` and that the result uses the supplied limits (e.g. `result["limits"] == fixture`).

### TC-5: `process_account` uses pre-supplied usage without calling `get_account_usage`

**File:** `tests/test_business_logic.py`

Same as TC-4 but for `usage=<fixture>`. Assert `get_account_usage.call_count == 0` and `result["usage"] == fixture`.

### TC-6: `process_account` falls back to `get_account_limits` when `limits=None`

**File:** `tests/test_business_logic.py`

Call `process_account(account, pending, preemptable, node_mem, limits=None, usage=<fixture>)` with `get_account_limits` patched. Assert `get_account_limits.call_count == 1`. This confirms the fallback path works.

### TC-7: `process_account` falls back to `get_account_usage` when `usage=None`

**File:** `tests/test_business_logic.py`

Call `process_account(account, pending, preemptable, node_mem, limits=<fixture>, usage=None)` with `get_account_usage` patched. Assert `get_account_usage.call_count == 1`.

### TC-8: `process_accounts` passes `None` limits/usage to `process_account` when `capacity_cache` not provided

**File:** `tests/test_business_logic.py`

Call `process_accounts(jobs_by_account, preemptable, node_mem)` without `capacity_cache`. Patch `process_account` to record kwargs. Assert each call received `limits=None` and `usage=None`. This confirms backward compatibility.

### TC-9: `process_accounts` passes cached limits/usage from cache when provided

**File:** `tests/test_business_logic.py`

Call `process_accounts(jobs_by_account, preemptable, node_mem, capacity_cache={"acct": {"limits": L, "usage": U, ...}})`. Patch `process_account` to record kwargs. Assert the call for `"acct"` received `limits=L` and `usage=U`.

### TC-10: Paused facility account absent from cache does not break `process_accounts`

**File:** `tests/test_business_logic.py`

Pass a `capacity_cache` that is missing an account that appears in `pending_jobs_by_account` (simulating a paused account that was filtered out). Assert that `process_accounts` does not raise and the missing account's `process_account` call receives `limits=None, usage=None`.

### TC-11: Existing `TestPausedFacility.test_paused_facility_skipped` still passes

**File:** `tests/test_business_logic.py` (existing test ~line 412)

No changes needed — this test calls `filter_pending_jobs_by_account_capacity` and currently asserts `result == {}`. After the change the return is a 2-tuple so the test must be updated: assert `result[0] == {}` (or unpack: `jobs, cache = filter_pending_jobs_by_account_capacity(...); assert jobs == {}`).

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

---

## Engineering Review

**Verdict: PASS WITH WARNINGS**

The plan is sound and minimal. The data structure analysis is correct: `check_account_capacity` at accounts.py:315 already stores `"limits"` and `"usage"` keys, so the cache plumbing is a pure threading exercise with no data transformation. The fallback behaviour (both parameters default to `None`) preserves backward compatibility for all existing call sites. No architectural concerns.

### Findings

**1. Missing `Tuple` import (blocker)**

`kill_preemptable_jobs.py` line 18 imports `from typing import Any, Dict, List, Optional, Set`. `Tuple` is not present. Step 1 of the implementation plan mentions adding it "if not already present" — it is not present. This must be added or the new return annotation will raise a `NameError` at import time.

**2. `_run_once_inner` early-return guard will break after Step 2 (correctness)**

Line 793:
```python
if not pending_jobs_by_account:
```
After the change at Step 2, `filter_pending_jobs_by_account_capacity` returns a 2-tuple. The unpacking on the line above (`pending_jobs_by_account, capacity_cache = ...`) means `pending_jobs_by_account` receives only the jobs dict, so the guard continues to work correctly — the plan's note on this (Step 2 paragraph 2) is accurate. No change needed, but implementors should double-check this explicitly.

**3. TC-11 is a required fix, not optional new coverage**

`TestFacilityPause.test_paused_facility_skipped` (tests/test_business_logic.py line 421) currently asserts:
```python
assert result == {}
```
After Step 1 the function returns `(dict, dict)`, so this assertion will fail with `AssertionError` on the first run. The plan correctly identifies this (TC-11) but frames it as a test that "still passes" — it will not pass without modification. The fix (`assert result[0] == {}` or unpacking) must be treated as a Step 6 prerequisite, not an optional verification. Add it to the Implementation Checklist.

**4. `check_account_capacity` when `limits is None` path populates cache with `"limits": None`**

At accounts.py:262, when `get_account_limits` returns `None`, `check_account_capacity` returns `{"limits": None, "usage": None, "has_capacity": True, ...}`. This entry lands in `account_capacity_cache` and is passed to `process_account` as `limits=None`. `process_account` then calls the fallback `get_account_limits(account)` — which will also return `None` and log a duplicate warning. Net effect: for accounts with no `sacctmgr` data, the call count does not go down but also does not go up. This is pre-existing behaviour and is correctly documented in the Edge Cases table. No action required; just noting that TC-3's "exactly once per account" assertion only holds for the normal path.

**5. TC-4 and TC-5 assert `result["limits"] == fixture` / `result["usage"] == fixture`**

`process_account` returns `"limits": account_limits` (line 500) and `"usage": account_usage` (line 501). When the cache path is taken, `account_limits = limits` (the passed-in fixture). The assertions in TC-4/TC-5 are correct as written.

**6. No test for the full `_run_once_inner` call-site wiring (minor gap)**

TC-3 tests `filter -> process_accounts` in isolation. There is no test that drives `_run_once_inner` end-to-end and verifies the tuple unpacking at line 792. Given that `_run_once_inner` calls out to many Slurm subprocesses this is impractical to unit-test, but consider adding a narrow integration test that patches everything below `filter_pending_jobs_by_account_capacity` and `process_accounts` and just asserts the wiring: the `capacity_cache` returned from the filter is the same object passed into `process_accounts`. This guards against silent regressions if the call site is reorganised. This is a nice-to-have, not blocking.

**7. `#008` interaction note missing**

The plan correctly notes that `#009` reduces the first fetch and this todo eliminates the second. `#008` (batch `squeue` account usage into one call) would replace `get_account_usage` wholesale. That todo's batch result still needs to be stored in the cache dict under `"usage"`, so the cache key contract defined here becomes load-bearing for `#008`. The `"usage"` key in the cache entry must be documented as part of the public contract between these todos. Low risk since both are open, but worth noting in the Relationship section.

### Suggested Amendments

- **Implementation Checklist**: Add item `[ ] Update TC-11 (test_paused_facility_skipped): unpack tuple return before asserting`.
- **Step 1**: Change "Add `Tuple` to the `typing` import if not already present" to an unconditional instruction — it is not present and must be added.
- **Relationship to Other Tasks**: Add `#008 (batch squeue usage): #008 will replace get_account_usage; the "usage" key in the cache entry defined here is the integration point — #008 must populate that key in the same format`.

### Dependency Notes

No ordering constraint relative to `#006`, `#009`, `#010`, or `#011`. This can land independently. If `#008` or `#009` land first they do not block this change, but their batch results will need to be threaded into the same cache slots defined here.
