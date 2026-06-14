# TODO #008 — Batch account usage into one squeue call

> **Priority:** 🟡 P2 — Medium
> **Status:** ⬜ Open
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

#### Before (current)

```
filter_pending_jobs_by_account_capacity(pending_jobs_by_account)
  for account in pending_jobs_by_account:                    # N accounts
      check_account_capacity(account, jobs[0])
          └── get_account_usage(account)                     # 1 squeue call per account
                  └── squeue --states=RUNNING --account=X    # subprocess, 1-3s each
                      parse lines → aggregate totals

process_accounts(pending_jobs_by_account, ...)
  for account in accounts:                                   # same N accounts again
      process_account(account, ...)
          └── get_account_usage(account)                     # ANOTHER squeue per account
                  └── squeue --states=RUNNING --account=X
```

Total squeue calls for running-job data: 2N (once in capacity check, once in process_account).

#### After (this change)

```
_run_once_inner()
    │
    ├── get_account_usage_batch(accounts)                    # 1 squeue call, all accounts
    │       └── squeue --states=RUNNING --format=%i|%u|%a|%q|%N|%Q|%t|%C|%m|%b|%P
    │               parse all lines
    │               group by job["account"] field
    │               aggregate per-account totals
    │               return {account: usage_dict, ...}        # Dict[str, Optional[Dict]]
    │                                                        # missing accounts → None value
    │
    ├── filter_pending_jobs_by_account_capacity(pending_jobs_by_account, usage_batch)
    │       check_account_capacity(account, jobs[0], precomputed_usage=usage_batch[account])
    │           └── get_account_usage() NOT called — usage injected
    │
    └── process_accounts(pending_jobs_by_account, preemptable_jobs, node_mem_info, usage_batch)
            process_account(account, ..., precomputed_usage=usage_batch.get(account))
                └── get_account_usage() NOT called — usage injected
```

Total squeue calls for running-job data: 1 (down from 2N).

### Concrete Function Signatures

```python
# slurm/accounts.py — new function
def get_account_usage_batch(
    accounts: Set[str],
) -> Dict[str, Optional[Dict[str, Any]]]:
    """Fetch running-job usage for multiple accounts in a single squeue call.

    Returns a dict mapping each account name to its usage dict (same shape as
    get_account_usage) or None if that account has no running jobs.
    Accounts with no running jobs in the output are included with value None.
    """

# slurm/accounts.py — updated thin wrapper (line 110)
def get_account_usage(account: str) -> Optional[Dict[str, Any]]:
    """Get CPU/memory/GPU usage for all running jobs in a Slurm account.

    Thin wrapper around get_account_usage_batch for single-account callers.
    """
    return get_account_usage_batch({account}).get(account)

# slurm/accounts.py — updated signature
def check_account_capacity(
    account: str,
    pending_job: Dict[str, Any],
    precomputed_usage: Optional[Dict[str, Any]] = None,   # NEW — injected batch result
) -> Dict[str, Any]:
    """If precomputed_usage is provided, skip get_account_usage() call."""

# kill_preemptable_jobs.py — updated signature
def filter_pending_jobs_by_account_capacity(
    pending_jobs_by_account: Dict[str, List[Dict[str, Any]]],
    usage_batch: Optional[Dict[str, Optional[Dict[str, Any]]]] = None,  # NEW
) -> Dict[str, List[Dict[str, Any]]]:

# kill_preemptable_jobs.py — updated signature
def process_account(
    account: str,
    pending_jobs: List[Dict[str, Any]],
    preemptable_jobs: List[Dict[str, Any]],
    node_mem_info: Dict[str, Dict[str, float]],
    precomputed_usage: Optional[Dict[str, Any]] = None,   # NEW
) -> Dict:

# kill_preemptable_jobs.py — updated signature
def process_accounts(
    pending_jobs_by_account: Dict[str, List[Dict[str, Any]]],
    preemptable_jobs: List[Dict[str, Any]],
    node_mem_info: Dict[str, Dict[str, float]],
    usage_batch: Optional[Dict[str, Optional[Dict[str, Any]]]] = None,  # NEW
) -> List[Dict]:
```

### Internal Implementation of `get_account_usage_batch`

The function runs a single `squeue --states=RUNNING` with no `--account` filter, using
the same format string already used in `get_account_usage` (line 116):
`--format=%i|%u|%a|%q|%N|%Q|%t|%C|%m|%b|%P`.

After collecting all lines it groups them by the `%a` (account) field (index 2 in the
pipe-split parts, variable name `job_account`). Each group is processed with the same
per-job logic as the current `get_account_usage` body (lines 129-222):
- parse cpu count, gpu count, nodelist expansion, mem fallback via `get_alloc_tres_batch`
- accumulate `total_cpus`, `total_mem_gb`, `total_gpus`, `total_nodes`
- build the `jobs` list with the same field names

The `accounts` parameter is used only to populate the result dict with `None` entries for
accounts that had no running jobs — so callers get a consistent key set and can skip the
`None` case without a separate `KeyError` guard.

### Edge Cases

1. **Empty cluster (no running jobs)**: `squeue` returns empty output. `get_account_usage_batch`
   returns `{account: None for account in accounts}`. Callers that check `if usage` or
   `if usage is None` continue to work unchanged — same as today when a single-account
   `squeue` returns nothing.

2. **Account in `accounts` has no running jobs but others do**: The batch squeue output will
   simply have no lines with that account in field 2. The function inserts `account: None`
   via the final `{a: result.get(a) for a in accounts}` pass.

3. **Job with account not in `accounts` set**: Lines for other accounts are parsed and
   accumulated internally but dropped from the return value (the final dict is keyed only
   to the requested `accounts`). This means the function is safe to call on a full-cluster
   squeue dump even when `accounts` is a small subset.

4. **`get_alloc_tres_batch` is called once for all jobs needing scontrol** (same as today
   within a single `get_account_usage` call), not once per account. This preserves the
   existing batch behaviour for scontrol lookups.

5. **Backward-compat for `get_account_usage` callers in tests**: The manual test
   `tests/manual/test_account_usage.py` and the mock in `tests/test_business_logic.py`
   both call `get_account_usage` directly. Because `get_account_usage` becomes a thin
   wrapper, these continue to work; mock targets should remain
   `slurm.accounts.get_account_usage` (patching the wrapper is sufficient for unit tests
   that don't care about the squeue call count).

6. **`check_account_capacity` without precomputed_usage** (standalone / manual scripts):
   When `precomputed_usage=None` (default), the function falls through to the existing
   `get_account_usage(account)` call at line 270. No behaviour change for callers that
   don't pass the batch result.

### Key Decisions

- **New `get_account_usage_batch` function** — additive, doesn't break existing callers.
- **Single squeue format string** must include all fields currently fetched per-account: `%i|%u|%a|%q|%N|%Q|%t|%C|%m|%b|%P`.
- **Depends on #007 landing first** — once cache-threading is in place, the batch function replaces the individual calls naturally.

---

## Implementation Plan

### Step 1 — Add `get_account_usage_batch(accounts: Set[str])` in `slurm/accounts.py` (after line 223)

1. Copy the squeue `cmd` list from `get_account_usage` (lines 112-118) but remove `f"--account={account}"`.
2. Run `run_command(cmd)`; if empty output return `{a: None for a in accounts}`.
3. First pass — collect raw job records grouped by account:
   - Iterate lines exactly as in `get_account_usage` lines 129-157.
   - Key the intermediate dict on `job_account` (the `%a` field, index 2).
   - Accumulate `jobs_data` and `jobs_needing_scontrol` across ALL accounts before calling `get_alloc_tres_batch`.
4. Call `get_alloc_tres_batch(jobs_needing_scontrol)` once for all jobs (line 162 pattern).
5. Second pass — build per-account result dicts using lines 164-222 logic, keyed by account.
6. Return `{a: per_account.get(a) for a in accounts}` — ensures requested accounts with no jobs map to `None`.

### Step 2 — Replace `get_account_usage` body with a thin wrapper (line 110 in `slurm/accounts.py`)

Replace lines 111-223 with:
```python
def get_account_usage(account: str) -> Optional[Dict[str, Any]]:
    """Get CPU/memory/GPU usage for all running jobs in a Slurm account. Returns None if no jobs."""
    return get_account_usage_batch({account}).get(account)
```
Keep the docstring. Remove the squeue call, the loop, and all logic that is now in `get_account_usage_batch`.

### Step 3 — Add `precomputed_usage` parameter to `check_account_capacity` (`slurm/accounts.py` line 257)

Change signature to:
```python
def check_account_capacity(
    account: str,
    pending_job: Dict[str, Any],
    precomputed_usage: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
```
At line 270 (current `usage = get_account_usage(account)`), replace with:
```python
usage = precomputed_usage if precomputed_usage is not None else get_account_usage(account)
```
No other changes to this function.

### Step 4 — Collect all accounts up front and call `get_account_usage_batch` once in `_run_once_inner` (`kill_preemptable_jobs.py`)

In `_run_once_inner` (line 772), after the call to `filter_pending_jobs_by_account_capacity`
returns the filtered dict (line 792), add:

```python
all_accounts: Set[str] = set(pending_jobs_by_account.keys())
usage_batch = get_account_usage_batch(all_accounts)
```

Import `get_account_usage_batch` in the `from slurm.accounts import ...` block at line 41.

### Step 5 — Thread `usage_batch` into `filter_pending_jobs_by_account_capacity` (`kill_preemptable_jobs.py` line 64)

Move the `get_account_usage_batch` call to happen BEFORE `filter_pending_jobs_by_account_capacity`
so the batch result is available during the capacity check:

```python
# After get_pending_jobs_with_assocgrpnodelimit returns:
all_accounts = set(pending_jobs_by_account.keys())
usage_batch = get_account_usage_batch(all_accounts)
pending_jobs_by_account = filter_pending_jobs_by_account_capacity(
    pending_jobs_by_account, usage_batch=usage_batch
)
```

Update `filter_pending_jobs_by_account_capacity` signature to accept `usage_batch: Optional[Dict[str, Optional[Dict[str, Any]]]] = None` and pass it through to `check_account_capacity` at line 104:
```python
capacity_check = check_account_capacity(
    account, jobs[0],
    precomputed_usage=usage_batch.get(account) if usage_batch else None,
)
```

### Step 6 — Thread `usage_batch` into `process_accounts` and `process_account`

Update `process_accounts` signature (line 508):
```python
def process_accounts(
    pending_jobs_by_account, preemptable_jobs, node_mem_info,
    usage_batch: Optional[Dict[str, Optional[Dict[str, Any]]]] = None,
) -> List[Dict]:
```
Pass `precomputed_usage=usage_batch.get(account) if usage_batch else None` when calling `process_account` (line 519).

Update `process_account` signature (line 334):
```python
def process_account(
    account, pending_jobs, preemptable_jobs, node_mem_info,
    precomputed_usage: Optional[Dict[str, Any]] = None,
) -> Dict:
```
At line 357 (`account_usage = get_account_usage(account)`), replace with:
```python
account_usage = precomputed_usage if precomputed_usage is not None else get_account_usage(account)
```

Update the call site in `_run_once_inner` (line 838):
```python
account_results = process_accounts(
    dict(non_exclusive_jobs_by_account), preemptable_jobs, node_mem_info,
    usage_batch=usage_batch,
)
```

---

## Test Plan

All new unit tests go in `tests/test_account_usage_batch.py` unless noted.

### `test_batch_issues_single_squeue_call`
Mock `slurm.accounts.run_command`. Pass three accounts. Assert `run_command` is called exactly once, and that the single call's cmd list does NOT contain any `--account=` argument.

### `test_batch_aggregates_per_account`
Mock `slurm.accounts.run_command` to return a pipe-delimited string with six lines covering two distinct account values (three lines each). Mock `slurm.accounts.get_alloc_tres_batch` to return empty dicts. Assert the returned dict has both accounts as keys and that `total_cpus` for each account matches the sum of the CPU fields in the mocked lines.

### `test_batch_absent_account_returns_none`
Pass `accounts={"acct_a", "acct_b", "acct_c"}`. Mock `run_command` to return lines for `acct_a` and `acct_b` only. Assert result `["acct_c"]` is `None`. Assert result `["acct_a"]` is not None.

### `test_batch_empty_squeue_output_all_none`
Mock `run_command` to return `""` (empty string). Assert the returned dict equals `{a: None for a in accounts}` for any non-empty `accounts` input.

### `test_batch_calls_get_alloc_tres_batch_once`
Mock `run_command` to return 10 lines across 3 accounts, all with `tres_per_node=""` (triggering scontrol lookup). Mock `get_alloc_tres_batch`. Assert `get_alloc_tres_batch` is called exactly once regardless of account count, and that all 10 job IDs appear in the single call's argument.

### `test_get_account_usage_wrapper_delegates_to_batch`
Patch `slurm.accounts.get_account_usage_batch` with a spy/mock. Call `get_account_usage("acct_x")`. Assert `get_account_usage_batch` was called with `{"acct_x"}` and that the return value equals `get_account_usage_batch.return_value.get("acct_x")`.

### `test_check_account_capacity_uses_precomputed_usage`
Call `check_account_capacity(account, pending_job, precomputed_usage=<some_usage_dict>)`. Patch `slurm.accounts.get_account_usage`. Assert `get_account_usage` is NOT called. Assert the capacity result uses `total_cpus` from the supplied `precomputed_usage`.

### `test_check_account_capacity_falls_back_without_precomputed`
Call `check_account_capacity(account, pending_job)` (no `precomputed_usage`). Patch `slurm.accounts.get_account_usage`. Assert `get_account_usage` IS called once.

### `test_filter_capacity_uses_batch_not_per_account` (in `tests/test_business_logic.py` or new file)
Patch `slurm.accounts.get_account_usage_batch`. Construct `pending_jobs_by_account` with 3 accounts. Call `filter_pending_jobs_by_account_capacity(..., usage_batch={...})`. Assert `get_account_usage_batch` is NOT called inside the function (the batch is provided by the caller) and `get_account_usage` is never called either.

### `test_process_account_uses_precomputed_usage`
Call `process_account(account, pending_jobs, preemptable_jobs, {}, precomputed_usage=<usage>)`. Patch `slurm.accounts.get_account_usage`. Assert `get_account_usage` is not called and the returned dict's `"usage"` key equals the injected `precomputed_usage`.

### `test_process_accounts_threads_batch`
Patch `slurm.accounts.get_account_usage`. Call `process_accounts({acct: [job]}, [], {}, usage_batch={acct: <usage>})`. Assert `get_account_usage` is never called.

### `test_run_once_inner_calls_batch_once` (integration-level, in `tests/test_business_logic.py`)
Patch `slurm.accounts.get_account_usage_batch` (replacing the whole batch call). Patch all other I/O. Run `_run_once_inner` with dry_run=True. Assert `get_account_usage_batch` is called exactly once total, regardless of how many accounts have pending jobs.

### `test_batch_nodes_set_union_across_accounts`
Mock `run_command` to return lines for two accounts where one account's jobs span two nodes. Assert `total_nodes` for that account equals 2 and `nodes` list contains both node names.

### `test_batch_gpu_fallback_via_alloc_tres`
Mock `run_command` to return a line with `tres_per_node=""` (zero GPU from squeue). Mock `get_alloc_tres_batch` to return `{job_id: {"gpus": 4, "mem_gb": 100.0}}`. Assert the job's `gpus` field in the result dict is 4.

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

---

## Engineering Review

**Verdict: NEEDS REVISION**

The core approach (single squeue, group by account, inject via `precomputed_usage`) is sound. The plan breaks down in one structural area (the interaction with #007) and has several minor gaps that need addressing before implementation begins.

---

### Findings

**1. CRITICAL — Conflict with #007 interface: `filter_pending_jobs_by_account_capacity` signature clash**

#007 changes `filter_pending_jobs_by_account_capacity` to return a 2-tuple `(jobs_dict, capacity_cache)` and changes the caller in `_run_once_inner` (line 792) from a simple assignment to an unpack. #008 Step 5 proposes adding `usage_batch` as a parameter to `filter_pending_jobs_by_account_capacity` and calls it as `filter_pending_jobs_by_account_capacity(pending_jobs_by_account, usage_batch=usage_batch)`.

These two changes touch the same function signature and the same call site in `_run_once_inner`. If #007 lands first (as stated in the plan), the actual signature after #007 is `(...) -> Tuple[Dict, Dict]`. #008 must be written against that tuple-returning form. The current #008 step descriptions are written against the current single-return signature, which will not exist by the time #008 is implemented.

Amendment: Step 5 (and the `_run_once_inner` code snippet in Step 4) must be rewritten to account for the #007-modified signature. After #007 lands, `_run_once_inner` line 792 already reads:
```python
pending_jobs_by_account, capacity_cache = filter_pending_jobs_by_account_capacity(pending_jobs_by_account)
```
#008 Step 4 should then place the `get_account_usage_batch` call immediately after this unpack, before the `if not pending_jobs_by_account:` guard — so the batch covers the full pre-filter account set, not only the capacity-passing accounts.

**2. SIGNIFICANT — Batch call placed AFTER capacity filter discards at-limit accounts**

Step 4 says to add the `get_account_usage_batch` call after `filter_pending_jobs_by_account_capacity` returns. But the capacity filter calls `check_account_capacity → get_account_usage` internally for each account. If usage is not yet precomputed at that point, the capacity-check squeue calls still fire per-account (the old behaviour). The performance gain for the capacity-filter phase is zero.

The correct sequence (which Step 5 partially implies but Step 4 contradicts) is:
1. Get pending accounts from `get_pending_jobs_with_assocgrpnodelimit`.
2. Call `get_account_usage_batch(all_accounts)` once, immediately after.
3. Pass `usage_batch` into `filter_pending_jobs_by_account_capacity`.

The two steps must be reconciled so the batch call unambiguously precedes the capacity filter. Right now Steps 4 and 5 describe this in an inconsistent order.

**3. SIGNIFICANT — `all_nodes` accumulation must be per-account, not a single shared set**

In the existing `get_account_usage` (line 127), `all_nodes` is a function-local set used to compute `total_nodes` for the result dict (line 211: `"total_nodes": len(all_nodes)`). In `get_account_usage_batch`, each account needs its own node accumulator. The plan describes accumulating `jobs_data` across all accounts in a single first pass but does not explicitly call out that the node sets must also be tracked per-account. Implementing the batch naively (one shared `all_nodes`) would produce a wrong `total_nodes` for every account. This must be spelled out: `per_account_nodes: Dict[str, Set[str]]` must be accumulated alongside `per_account_jobs_data`.

**4. MODERATE — `verbose_log` call with `parse_account` is missing from batch function design**

`get_account_usage` ends with a `verbose_log` call (lines 216-221) that logs per-account usage. The plan description for `get_account_usage_batch` does not mention emitting these log lines. After the refactor, the thin wrapper `get_account_usage → get_account_usage_batch` will still emit one log line per single-account call. But in the hot path where the batch is called directly, these lines will never be emitted unless the batch function loops over its results and logs each one. Missing this would silently drop observability that existing log consumers may depend on. Decision needed: emit N log lines inside the batch (one per account), or accept the loss.

**5. MODERATE — `process_account` at line 357 uses a different variable name than #007's plan**

#007 Step 4 renames `get_account_usage` to be injected as `usage=` kwarg. #008 Step 6 proposes injecting via `precomputed_usage=`. These are different kwarg names for the same parameter in `process_account`. Both todos must converge on a single name before either is implemented, or one will silently overwrite the other's work. Recommend standardising on `usage=` (which is #007's name) since #007 lands first.

**6. MINOR — `_run_once_inner` line reference is stale**

Step 4 references `_run_once_inner` at "line 772". After #007 lands and changes the `filter_pending_jobs_by_account_capacity` call/return, the line numbers will shift. The plan should reference code by function name and logical position, not absolute line numbers.

**7. MINOR — Test `test_run_once_inner_calls_batch_once` needs boundary clarification**

This test patches `slurm.accounts.get_account_usage_batch` and runs `_run_once_inner`. But `_run_once_inner` also calls `get_nodes_by_account` (inside `get_nodes_for_pending_jobs`) which issues its own squeue. The test description does not specify what other I/O is mocked. Without patching `get_pending_jobs_with_assocgrpnodelimit`, `get_nodes_by_account`, `get_preemptable_jobs_on_nodes`, `get_node_memory_info`, and others, the test will attempt real Slurm calls. The test plan should list which patches are required.

**8. MINOR — `Set` import in `slurm/accounts.py`**

`get_account_usage_batch` takes `accounts: Set[str]`. The current `slurm/accounts.py` imports are `from typing import Any, Dict, Optional` — `Set` is not imported. Step 1 should note that `Set` must be added to the typing import.

---

### Suggested Amendments to Implementation Plan

- **Reorder Steps 4 and 5**: Step 4 should be "move batch call before capacity filter", Step 5 should be "update filter signature and threading". The current ordering implies a two-stage add that leaves the filter without batch injection during an intermediate state.

- **Add Step 1a**: Add `Set` (and `List`) to the `from typing import` line in `slurm/accounts.py`.

- **Add to Step 1**: Explicitly note that `per_account_nodes: Dict[str, Set[str]]` must be maintained per-account during the first pass, mirroring the role of `all_nodes` in the original function.

- **Clarify Step 6 kwarg name**: If #007 lands first and `process_account` already has `usage=` kwarg, Step 6 should use that name. If #008 lands first (despite the stated dependency), use `precomputed_usage=` and note that #007 must adopt the same name.

- **Add logging note to Step 1**: Decide whether `get_account_usage_batch` emits the `verbose_log` line per account, or whether the thin `get_account_usage` wrapper handles logging via its call to the batch (it can, since it still calls the batch — but the batch itself won't log when called from `_run_once_inner` directly).

---

### Dependency Notes

- **#007 MUST land before #008**. The two todos modify the same function signature (`filter_pending_jobs_by_account_capacity`), the same `process_account` signature, and the same `_run_once_inner` call sites. Attempting to implement #008 against the current code and then applying #007 on top (or vice versa) will produce conflicts. Implement in order: #007, then #008.
- **#006 is independent** as stated. No ordering constraint with this todo.
- **#009 (batch sacctmgr)** is also independent — different command, different function.
