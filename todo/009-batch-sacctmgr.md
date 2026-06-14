# TODO #009 — Batch sacctmgr account limits into one call

> **Priority:** 🟡 P2 — Medium
> **Status:** ✅ Complete
> **Branch:** main
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** 2026-06-14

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

#### Before (current: slurm/accounts.py, get_account_limits — lines 13-107)

```
filter_pending_jobs_by_account_capacity()    [kill_preemptable_jobs.py:64]
  ├── for each account (N accounts):
  │     check_account_capacity(account, job)  [accounts.py:257]
  │       └── get_account_limits(account)     [accounts.py:13]
  │             └── run_command(["sacctmgr", "show", "assoc",
  │                   f"account={account}", ...])   ← 1 subprocess per account
  └── is_facility_paused(account)             [accounts.py:233]
        └── get_account_limits(parent_account) [accounts.py:13]
              └── run_command(["sacctmgr", "show", "assoc",
                    f"account={parent_account}", ...]) ← 1 subprocess per facility

Total: N + F sacctmgr subprocesses per cycle
```

#### After (proposed)

```
_sacctmgr_limits_cache: Dict[str, Optional[Dict]] = {}   # module-level, slurm/accounts.py

filter_pending_jobs_by_account_capacity()    [kill_preemptable_jobs.py:64]
  │    (clear_sacctmgr_cache() already called at top of _run_once_inner)
  ├── for each account (N accounts):
  │     check_account_capacity(account, job)  [accounts.py:257]
  │       └── get_account_limits(account)     [accounts.py:13]
  │             ├── if account in _sacctmgr_limits_cache → return cached  (O(1))
  │             └── else: get_account_limits_all()  ← fires ONCE on first miss
  │                   └── run_command(["sacctmgr", "show", "assoc",
  │                         "format=Account,Cluster,GrpTRES,GrpNodes,GrpCPUs,
  │                          GrpMem,MaxTRES,MaxNodes,MaxCPUs", "--parsable2"])
  │                         parse ALL rows → _sacctmgr_limits_cache[acct] = dict
  │                         (accounts with no limits row → _sacctmgr_limits_cache[acct] = None)
  └── is_facility_paused(account)             [accounts.py:233]
        └── get_account_limits(parent_account) → cache hit (O(1))

Total: 1 sacctmgr subprocess per cycle regardless of N or F
```

### Function Signatures

New functions added to `slurm/accounts.py`:

```python
# Module-level state (above get_account_limits, after imports)
_sacctmgr_limits_cache: Dict[str, Optional[Dict[str, Any]]] = {}

def get_account_limits_all() -> None:
    """Fetch ALL sacctmgr associations in one call and populate _sacctmgr_limits_cache.

    Rows with no resource limits set (all fields empty beyond Account/Cluster) are
    stored as None so a subsequent get_account_limits call does not re-trigger a fetch.
    """

def clear_sacctmgr_cache() -> None:
    """Clear the per-cycle sacctmgr limits cache. Call at the start of _run_once_inner."""
```

Modified signature (unchanged externally):

```python
def get_account_limits(account: str) -> Optional[Dict[str, Any]]:
    """Get Slurm account limits from sacctmgr. Returns None if not found.

    On first call within a cycle this triggers get_account_limits_all() to populate
    _sacctmgr_limits_cache with all associations in one subprocess call. Subsequent
    calls are O(1) dict lookups.
    """
```

Export added to `kill_preemptable_jobs.py` import block (line 41-44):

```python
from slurm.accounts import (  # noqa: F401
    get_account_limits, get_account_usage,
    get_facility_from_account, is_facility_paused, check_account_capacity,
    clear_sacctmgr_cache,                   # ← new
)
```

### Parsing Detail for `get_account_limits_all`

The existing `get_account_limits` (lines 15-107) already parses a single-account sacctmgr response. `get_account_limits_all` issues the same command without `account=X`:

```python
cmd = [
    "sacctmgr", "show", "assoc",
    "format=Account,Cluster,GrpTRES,GrpNodes,GrpCPUs,GrpMem,MaxTRES,MaxNodes,MaxCPUs",
    "--parsable2",
]
```

The response is a header line followed by one row per association. Rows where all resource fields (indices 2-8) are empty are stored as `None`. Rows with at least one non-empty resource field are parsed using the same field-extraction logic as in `get_account_limits` lines 51-107. The composite key is `fields[0]` (Account column) — sacctmgr returns the account name in the same format passed to `account=X`.

### Key Decisions

- **One batch call, lazy-loaded** — no need to call `get_account_limits_all` explicitly from the orchestrator; the first call to `get_account_limits` triggers the batch fetch and subsequent calls hit the cache.
- **`clear_sacctmgr_cache()` in `_run_once_inner`** — same pattern as the scontrol cache (#006).
- **`None` sentinel for not-found accounts** — cache a `None` result to avoid re-fetching accounts that genuinely don't exist.
- **`account in _sacctmgr_limits_cache` check (not `get`)** — distinguishes "not yet cached" from "cached as None". Use `account not in _sacctmgr_limits_cache` as the lazy-load trigger.
- **No cluster disambiguation** — sacctmgr `--parsable2` returns one row per (account, cluster) pair. The existing per-account call also returns multiple rows and picks the first row with non-empty fields (lines 34-39). `get_account_limits_all` applies the same selection: for each account name, take the first row with any non-empty resource field; if multiple cluster rows exist for one account, the first wins (consistent with existing behaviour).

---

## Implementation Plan

### Step 1 — Add module-level cache dict and `clear_sacctmgr_cache` to `slurm/accounts.py`

After the existing imports (line 10), add:

```python
_sacctmgr_limits_cache: Dict[str, Optional[Dict[str, Any]]] = {}


def clear_sacctmgr_cache() -> None:
    """Clear the per-cycle sacctmgr limits cache."""
    global _sacctmgr_limits_cache
    _sacctmgr_limits_cache.clear()
```

### Step 2 — Add `get_account_limits_all` to `slurm/accounts.py`

Insert between `clear_sacctmgr_cache` and `get_account_limits`. The function:
1. Builds the sacctmgr command without `account=X` filter (same format string as `get_account_limits` line 16-22 but without line 19).
2. Calls `run_command(cmd)`.
3. If no output or only a header line, logs a warning and returns (cache remains empty, triggering fallback on next call is acceptable — the caller will see `account not in _sacctmgr_limits_cache` and call `get_account_limits_all` again, but that is unlikely in production).
4. Splits on `\n`, skips header (line 0).
5. For each data row: splits on `|`, extracts `account_key = fields[0]`. If `account_key` already in cache, skip (first-seen wins, consistent with per-account logic). If all fields[2:] are empty, stores `None`. Otherwise runs the same parse block as `get_account_limits` lines 51-107 and stores the result dict.

### Step 3 — Modify `get_account_limits` to use the cache (slurm/accounts.py, line 13)

Replace the entire function body with:

```python
def get_account_limits(account: str) -> Optional[Dict[str, Any]]:
    """Get Slurm account limits from sacctmgr. Returns None if not found.

    Lazy-loads all associations into _sacctmgr_limits_cache on first call.
    """
    if account not in _sacctmgr_limits_cache:
        get_account_limits_all()
        # If still not in cache after batch fetch, account does not exist — cache None sentinel.
        if account not in _sacctmgr_limits_cache:
            logger.warning(f"No association found for account: {account}")
            _sacctmgr_limits_cache[account] = None
    return _sacctmgr_limits_cache[account]
```

The existing warning logs for "no output" and "no association found" move into `get_account_limits_all` (batch-level warning) and the new fallback sentinel above (per-account warning), respectively.

### Step 4 — Export `clear_sacctmgr_cache` from `kill_preemptable_jobs.py`

In the `from slurm.accounts import` block (lines 41-44), add `clear_sacctmgr_cache` to the import. This keeps `kill_preemptable_jobs.py` as the single place that wires orchestration together.

### Step 5 — Call `clear_sacctmgr_cache()` at the top of `_run_once_inner` (kill_preemptable_jobs.py)

At line 780, after the `from slurm.nodes import HAS_HOSTLIST` block, add:

```python
clear_sacctmgr_cache()
```

This mirrors the intended placement of `clear_scontrol_cache()` from #006. Both calls should appear together at the top of `_run_once_inner` so the comment reads: "reset all per-cycle caches".

### Step 6 — Update `conftest.py` fixture

In `reset_global_state()` (conftest.py lines 14-22), add cache clearing before and after `yield`:

```python
import slurm.accounts as slurm_accounts
# ...
slurm_accounts._sacctmgr_limits_cache.clear()
yield
slurm_accounts._sacctmgr_limits_cache.clear()
```

This ensures tests that mock `run_command` at `slurm.accounts.run_command` start with an empty cache, so the mock is actually called rather than the real data being returned from a prior test's populated cache.

---

## Test Plan

### `tests/test_sacctmgr_cache.py` (new file)

All tests patch `slurm.accounts.run_command`. Each test class clears `slurm.accounts._sacctmgr_limits_cache` via the `reset_global_state` autouse fixture (conftest.py).

---

**`TestGetAccountLimitsAll`**

1. `test_populates_cache_for_all_accounts`
   - Provide sacctmgr output with 3 account rows (e.g. `acctA`, `acctB`, `acctC`), each with distinct GrpTRES values.
   - Call `get_account_limits_all()`.
   - Assert `_sacctmgr_limits_cache` has exactly 3 keys, each mapping to a non-None dict with correct `parsed_limits` values.

2. `test_caches_none_for_accounts_with_no_limits`
   - Provide sacctmgr output where one row has empty fields[2:] (all resource columns blank).
   - Call `get_account_limits_all()`.
   - Assert that account is stored as `None` in the cache.

3. `test_empty_output_leaves_cache_empty`
   - Patch `run_command` to return `""`.
   - Call `get_account_limits_all()`.
   - Assert `_sacctmgr_limits_cache == {}` (empty — no sentinel written for any specific account).

4. `test_only_header_line_leaves_cache_empty`
   - Patch `run_command` to return only the header line (no data rows).
   - Call `get_account_limits_all()`.
   - Assert `_sacctmgr_limits_cache == {}`.

5. `test_first_seen_wins_for_duplicate_account_rows`
   - Provide sacctmgr output where `acctA` appears on two rows (two clusters) with different GrpTRES values.
   - Call `get_account_limits_all()`.
   - Assert `_sacctmgr_limits_cache["acctA"]` matches the first row's values.

---

**`TestGetAccountLimitsWithCache`**

6. `test_single_call_triggers_batch_fetch`
   - Provide sacctmgr output with 3 accounts. Call `get_account_limits` for all 3 in sequence.
   - Assert `run_command` was called exactly **once** (one sacctmgr subprocess for all 3 lookups).

7. `test_returns_correct_limits_from_cache`
   - Provide sacctmgr output with `acctA` having `GrpCPUs=240`.
   - Call `get_account_limits("acctA")`.
   - Assert `result["parsed_limits"]["cpus"] == 240`.

8. `test_returns_none_for_unknown_account`
   - Provide sacctmgr output that does not include `acctX`.
   - Call `get_account_limits("acctX")`.
   - Assert return value is `None`.
   - Assert `run_command` was called exactly once (no second fetch attempt).
   - Assert `_sacctmgr_limits_cache["acctX"] is None` (sentinel stored).

9. `test_cache_hit_skips_run_command`
   - Pre-populate `_sacctmgr_limits_cache["acctA"]` with a dict directly.
   - Call `get_account_limits("acctA")`.
   - Assert `run_command` was **not** called at all.

10. `test_grp_nodes_none_for_unset_field`
    - Provide sacctmgr output with `GrpNodes` column empty for `acctA`.
    - Call `get_account_limits("acctA")`.
    - Assert `result["grp_nodes"] is None` (not 0 — distinguishes "not configured" from "paused").

11. `test_grp_nodes_zero_for_paused_account`
    - Provide sacctmgr output with `GrpNodes=0` for `acctA`.
    - Call `get_account_limits("acctA")`.
    - Assert `result["grp_nodes"] == 0`.

---

**`TestClearSacctmgrCache`**

12. `test_clear_empties_cache`
    - Pre-populate `_sacctmgr_limits_cache` with two entries.
    - Call `clear_sacctmgr_cache()`.
    - Assert `_sacctmgr_limits_cache == {}`.

13. `test_clear_then_refetch`
    - Call `get_account_limits("acctA")` (triggers batch fetch — `run_command` call #1).
    - Call `clear_sacctmgr_cache()`.
    - Call `get_account_limits("acctA")` again (triggers second batch fetch — `run_command` call #2).
    - Assert `run_command` was called exactly **twice**.

---

**`TestIsFacilityPausedUsesCache`**

14. `test_paused_facility_uses_single_batch_call`
    - Provide sacctmgr output including a `_regular_` parent account with `GrpNodes=0`.
    - Call `is_facility_paused("fpd:g4sim@milano")` (which internally calls `get_account_limits("fpd:_regular_@milano")`).
    - Assert return value is `(True, ...)`.
    - Assert `run_command` called exactly once.

15. `test_capacity_check_and_pause_check_share_single_batch_call`
    - Provide sacctmgr output with both a regular account and a `_regular_` parent.
    - Call `check_account_capacity("fpd:g4sim@milano", pending_job(...))` and then `is_facility_paused("fpd:g4sim@milano")`.
    - Assert `slurm.accounts.run_command` (sacctmgr path) called exactly once across both calls.
    - (Patch `get_account_usage` separately to isolate sacctmgr calls from squeue calls.)

---

### Regression: existing tests must pass unchanged

No mocking strategy changes are needed for existing tests in `test_preemption_logic.py` and `test_business_logic.py` because they patch `slurm.accounts.get_account_limits` at the function level, bypassing the cache entirely. These tests pass without modification once `reset_global_state` in conftest.py clears the cache.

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

---

## Engineering Review

**Verdict: PASS WITH WARNINGS**

The core design is sound. The lazy-load pattern with a module-level sentinel dict is a proven pattern, the parsing logic correctly reuses the existing field-extraction approach, and the test plan has adequate coverage. Three issues need attention before implementation begins.

---

### Findings

**1. Interaction conflict with #007 and #008 — `clear_sacctmgr_cache` call placement in Step 5 is wrong if those land first.**

Step 5 says to call `clear_sacctmgr_cache()` at line 780 inside `_run_once_inner`, before `get_pending_jobs_with_assocgrpnodelimit`. That is correct for this todo in isolation. However, #007 changes `filter_pending_jobs_by_account_capacity` to return a 2-tuple, and #008 adds a `get_account_usage_batch` call between lines 784 and 792. If #007 or #008 land first, the line references in Step 5 will be stale. The fix is low-risk: add `clear_sacctmgr_cache()` as the very first statement of `_run_once_inner` and note "before any Slurm calls" rather than citing a line number. The existing comment stub in #006 (`# reset all per-cycle caches`) provides the right anchor.

**2. `get_account_limits_all` infinite-retry risk on repeated empty output.**

Step 2 says: "If no output or only a header line, logs a warning and returns (cache remains empty, triggering fallback on next call is acceptable — the caller will see `account not in _sacctmgr_limits_cache` and call `get_account_limits_all` again)". This is only acceptable if sacctmgr transiently fails. If sacctmgr is consistently returning empty output (misconfiguration, permission error), every call to `get_account_limits` in the cycle will re-invoke `get_account_limits_all` — N times instead of once. The plan already handles the per-account miss in Step 3 with a None sentinel, but only for the case where the batch call succeeds and the account is absent. The empty-output case needs the same treatment: store a sentinel so the batch is not retried again within the same cycle. Simplest fix: after `get_account_limits_all` returns on an empty/header-only result, set `_sacctmgr_limits_cache["__batch_attempted__"] = None` (or any constant sentinel key) and check for it in `get_account_limits` before triggering a re-fetch. Alternatively, use a separate `_batch_fetched: bool` flag. Either approach is fine; the plan as written has a latent O(N) subprocess bug on empty output.

**3. `_int_or_none` / `_int_or_zero` helpers are nested inside `get_account_limits` (lines 51-55) and not accessible to `get_account_limits_all`.**

`get_account_limits_all` will need to run the same parse block (plan Step 2, item 5: "runs the same parse block as `get_account_limits` lines 51-107"). Those helpers are defined inside the function body. The plan does not address this. The implementation needs to either (a) extract `_int_or_none` and `_int_or_zero` as module-level helpers before touching either function, or (b) duplicate them in `get_account_limits_all`. Option (a) is cleaner and avoids a subtle gotcha. Add an explicit step to the Implementation Plan for this extraction.

**4. `first-seen wins` semantics for multi-cluster rows needs a clarification note (minor).**

The plan says "for each account name, take the first row with any non-empty resource field; if multiple cluster rows exist for one account, the first wins." The existing per-account code (lines 34-39) does the same: it iterates all rows and picks the first with non-empty fields. The batch code must replicate this, meaning once an account key is set in the cache it must not be overwritten by a later row for the same account. Step 2 item 5 says "if `account_key` already in cache, skip (first-seen wins)" — this is correct, but it also means that if the first row for an account has all-empty resource fields it will be stored as `None`, and a later row for the same account with real limits would be silently skipped. The existing per-account code avoids this by only breaking on a non-empty row. The batch code should apply the same logic: skip a row if it is the all-empty case AND the account is not yet in the cache, rather than skipping solely based on key presence. Specifically, only set `_sacctmgr_limits_cache[account_key] = None` after exhausting all rows for that account, not on first encounter. The simplest fix: accumulate all rows per account key first, then pick the first non-empty row (or None if none found), matching what lines 34-43 do today.

**5. `conftest.py` Step 6 uses `import slurm.accounts as slurm_accounts` but the existing fixture imports `slurm.nodes as slurm_nodes` — pattern is consistent but the plan omits adding the `import` line to the fixture setup.**

The plan shows `slurm_accounts._sacctmgr_limits_cache.clear()` in the fixture body but does not show where `import slurm.accounts as slurm_accounts` is added at the top of `conftest.py`. This is a trivial omission but should be explicit for completeness. The existing `conftest.py` at line 9 imports `slurm.nodes`; add `slurm.accounts` on line 10 in the same style.

---

### Suggested Amendments to the Implementation Plan

**Step 2 (amendment):** Before writing `get_account_limits_all`, extract `_int_or_none` and `_int_or_zero` from inside `get_account_limits` to module-level (between the `_sacctmgr_limits_cache` declaration and `clear_sacctmgr_cache`). This should be Step 1b; existing Step 2 becomes Step 2.

**Step 2 (amendment):** Change the row-iteration logic to collect all rows per account first (or track whether a non-empty row has already been found per account), so that `None` is only written for an account after all its rows are confirmed empty. The simplest implementation: accumulate per-account row lists in a `defaultdict(list)`, then loop by account to pick the first non-empty row.

**Step 2 (amendment):** After the `run_command` call, if output is empty or has no data rows, set a batch-attempted sentinel in `_sacctmgr_limits_cache` (e.g. `_sacctmgr_limits_cache[""] = None` using an account name that cannot be a real Slurm account, or introduce `_batch_attempted: bool = False`) so `get_account_limits` does not re-invoke `get_account_limits_all` on the same cycle.

**Step 6 (amendment):** Add `import slurm.accounts as slurm_accounts` to the top of `conftest.py` (after line 9).

---

### Dependency Notes

- **#006 should land before or with #009.** Both add a cache dict to a different module and both add a `clear_*_cache()` call inside `_run_once_inner`. Landing them together means the "reset all per-cycle caches" comment block is written once, cleanly. Either order is workable; landing #009 first is also fine since the changes are to different modules (`slurm/accounts.py` vs `slurm/jobs.py`).
- **#007 and #008 do not need to land before #009**, but if #007 lands first the `filter_pending_jobs_by_account_capacity` return-type change means TC-11 in #007's test plan (which asserts `result == {}`) will already be broken — that test must be updated as part of #007. #009 is not affected by this, but the implementer should be aware.
- **#008 explicitly states it depends on #007 landing first.** #009 is independent of both #007 and #008.
