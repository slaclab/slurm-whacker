# TODO #008 — Batch account usage into one squeue call

> **Priority:** 🟡 P2 — Medium
> **Status:** ✅ Complete
> **Branch:** main
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** 2026-06-14

---

## Problem Statement

`get_account_usage()` issues one `squeue --states=RUNNING --account=X` call **per account**. With N accounts having pending jobs, this is N separate subprocess calls per cycle.

Additionally, since #007 landed, `filter_pending_jobs_by_account_capacity` calls `check_account_capacity → get_account_usage` for each account — and those calls now happen with the sacctmgr batch cache (#009) but still fire per-account squeue calls. The batch function replaces all of these with one cluster-wide `squeue --states=RUNNING`.

### What fails today

| Accounts | squeue calls for usage | Batched equivalent |
|---|---|---|
| 5 | 5 | 1 |
| 10 | 10 | 1 |

---

## Goals

1. Running job data is fetched **once** with a single `squeue --states=RUNNING` call per cycle.
2. Per-account usage is computed by filtering the result in Python.
3. `get_account_usage(account)` interface preserved (returns same dict shape).
4. Standalone callers (manual scripts, tests patching `get_account_usage`) continue to work.

## Non-Goals

- Merging this with `get_nodes_by_account` (different fields, different purpose).
- Changing `get_account_usage` return format.

---

## Design

### Architecture — current state (post #007, #009)

```
_run_once_inner()
  │
  ├── pending_jobs_by_account = get_pending_jobs_with_assocgrpnodelimit(...)
  │
  ├── pending_jobs_by_account, capacity_cache =            ← #007 tuple return
  │       filter_pending_jobs_by_account_capacity(pending_jobs_by_account)
  │           for account in pending_jobs_by_account:
  │               check_account_capacity(account, jobs[0])
  │                   ├── get_account_limits(account)   ← cache hit (#009)
  │                   └── get_account_usage(account)    ← 1 squeue per account  ★ PROBLEM
  │
  └── process_accounts(..., capacity_cache=capacity_cache)
          process_account(..., usage=capacity_cache[acct]["usage"])  ← no extra call (#007)
```

### Architecture — after this change

```
_run_once_inner()
  │
  ├── pending_jobs_by_account = get_pending_jobs_with_assocgrpnodelimit(...)
  │
  ├── usage_batch = get_account_usage_batch(             ← 1 squeue, all accounts
  │       set(pending_jobs_by_account.keys()))
  │
  ├── pending_jobs_by_account, capacity_cache =
  │       filter_pending_jobs_by_account_capacity(
  │           pending_jobs_by_account,
  │           usage_batch=usage_batch,                   ← injected, no per-account call
  │       )
  │           for account in pending_jobs_by_account:
  │               check_account_capacity(account, jobs[0],
  │                   precomputed_usage=usage_batch.get(account))
  │                   ├── get_account_limits(account)   ← cache hit (#009)
  │                   └── usage = precomputed_usage      ← no squeue call
  │
  └── process_accounts(..., capacity_cache=capacity_cache)  ← unchanged
```

Total squeue calls for running-job data: **1** (down from N).

### Concrete function signatures

```python
# slurm/accounts.py — new function
def get_account_usage_batch(
    accounts: Set[str],
) -> Dict[str, Optional[Dict[str, Any]]]:
    """Fetch running-job usage for multiple accounts in a single squeue call.

    Returns a dict mapping each account to its usage dict (same shape as
    get_account_usage) or None if that account has no running jobs.
    All accounts in the input set are present as keys in the result.
    """

# slurm/accounts.py — get_account_usage becomes a thin wrapper
def get_account_usage(account: str) -> Optional[Dict[str, Any]]:
    return get_account_usage_batch({account}).get(account)

# slurm/accounts.py — new parameter on check_account_capacity
def check_account_capacity(
    account: str,
    pending_job: Dict[str, Any],
    precomputed_usage: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    # If precomputed_usage is not None, skip get_account_usage call

# kill_preemptable_jobs.py — updated signature
def filter_pending_jobs_by_account_capacity(
    pending_jobs_by_account: Dict[str, List[Dict[str, Any]]],
    usage_batch: Optional[Dict[str, Optional[Dict[str, Any]]]] = None,
) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, Dict]]:
    # Passes usage_batch.get(account) as precomputed_usage to check_account_capacity
```

### Internal implementation of `get_account_usage_batch`

Runs a single `squeue --states=RUNNING` (no `--account=` filter) with the same format string used in `get_account_usage`:

```
--format=%i|%u|%a|%q|%N|%Q|%t|%C|%m|%b|%P
```

Groups lines by the `%a` (account) field. For each account group, runs the same two-pass logic as `get_account_usage` (parse CPU/GPU from squeue; batch-fetch AllocTRES for jobs needing scontrol). The `accounts` parameter is used only to populate the result dict with `None` for accounts that had no running jobs, ensuring consistent key presence.

**Per-account node tracking**: maintains `per_account_nodes: Dict[str, Set[str]]` — each account's `all_nodes` set is tracked separately. A single shared set would produce wrong `total_nodes` for every account.

**AllocTRES batch**: calls `get_alloc_tres_batch` once for all jobs across all accounts (not once per account), preserving the existing batch behaviour.

**verbose_log**: emits one `account_usage` log line per account in the result (same as the current `get_account_usage` does at the end of its body). This preserves the existing observability when the batch is called directly from `_run_once_inner`.

### Key Decisions

- **New `get_account_usage_batch` function** — additive, doesn't break existing callers.
- **Batch call placed BEFORE `filter_pending_jobs_by_account_capacity`** — so the batch result is available when `check_account_capacity` runs inside the filter. Placing it after would leave the per-account squeue calls firing inside the filter unchanged.
- **`get_account_usage` as thin wrapper** — preserves backward compatibility for tests that mock `slurm.accounts.get_account_usage` and manual scripts.
- **`precomputed_usage` kwarg on `check_account_capacity`** — optional with `None` default; standalone callers (e.g. `tests/manual/test_account_capacity.py`) are unaffected.
- **#007 interaction**: `capacity_cache["usage"]` is populated by `check_account_capacity`'s return value, which now comes from the precomputed batch. The `process_accounts` → `process_account(usage=...)` path from #007 continues to work unchanged — it reads the same value from the cache.
- **Kwarg naming**: uses `usage=` in `process_account` (consistent with #007) and `precomputed_usage=` in `check_account_capacity` (matches existing parameter naming style in that function).

### Edge Cases

| Scenario | Behaviour |
|---|---|
| Empty cluster (no running jobs) | `squeue` returns empty output. All accounts map to `None`. Same as per-account calls returning nothing. |
| Account in `accounts` has no running jobs | Absent from squeue output → stored as `None` in result. |
| Jobs from accounts not in `accounts` | Lines parsed but dropped from return value (only requested accounts returned). |
| `get_alloc_tres_batch` call | Fired once for all jobs needing scontrol, across all accounts — not per account. |
| Backward compat: `get_account_usage` callers | `get_account_usage(account)` delegates to `get_account_usage_batch({account})`. Patch target remains `slurm.accounts.get_account_usage`. |
| `filter_pending_jobs_by_account_capacity` without `usage_batch` | Falls back to per-account `get_account_usage` call inside `check_account_capacity`. Backward compatible. |

---

## Implementation Plan

All line numbers are approximate and may shift slightly; use function names and context to locate.

### Step 1 — Add `Set` to typing import in `slurm/accounts.py`

The current import is `from typing import Any, Dict, Optional`. Add `Set`:
```python
from typing import Any, Dict, Optional, Set
```

### Step 2 — Add `get_account_usage_batch` to `slurm/accounts.py`

Insert after `get_account_usage` (around line 223). Implementation:

1. Build the squeue command without `--account=` (same format string as `get_account_usage` lines 112-118).
2. `output = run_command(cmd)`. If empty, return `{a: None for a in accounts}`.
3. First pass — parse all lines into per-account job data:
   - Group by `job_account` (field index 2 in the pipe-split line).
   - Track `per_account_jobs_data: Dict[str, List[Dict]]` and `per_account_nodes: Dict[str, Set[str]]`.
   - Collect `jobs_needing_scontrol: List[str]` across ALL accounts.
4. Call `get_alloc_tres_batch(jobs_needing_scontrol)` once.
5. Second pass — for each account in `per_account_jobs_data`, build the result dict using the same aggregation logic as `get_account_usage` lines 164-222. Emit a `verbose_log` line per account.
6. Return `{a: per_account_results.get(a) for a in accounts}`.

### Step 3 — Replace `get_account_usage` body with thin wrapper

Replace lines ~111-223 with:
```python
def get_account_usage(account: str) -> Optional[Dict[str, Any]]:
    """Get CPU/memory/GPU usage for all running jobs in a Slurm account. Returns None if no jobs."""
    return get_account_usage_batch({account}).get(account)
```

### Step 4 — Add `precomputed_usage` parameter to `check_account_capacity`

Use a sentinel default so `None` can mean "account has no running jobs" (a valid
batch result) without triggering a fallback fetch:

```python
_USAGE_NOT_PROVIDED = object()   # module-level sentinel

def check_account_capacity(
    account: str,
    pending_job: Dict[str, Any],
    precomputed_usage: Any = _USAGE_NOT_PROVIDED,
) -> Dict[str, Any]:
```

At the `usage = get_account_usage(account)` line (~line 270), replace with:
```python
usage = precomputed_usage if precomputed_usage is not _USAGE_NOT_PROVIDED else get_account_usage(account)
```

This ensures that `precomputed_usage=None` (account has no running jobs, a valid
batch result) is accepted as-is and does NOT trigger a per-account fallback call.

### Step 5 — Update `filter_pending_jobs_by_account_capacity` in `kill_preemptable_jobs.py`

Add `usage_batch` parameter (optional, default `None`):
```python
def filter_pending_jobs_by_account_capacity(
    pending_jobs_by_account: Dict[str, List[Dict[str, Any]]],
    usage_batch: Optional[Dict[str, Optional[Dict[str, Any]]]] = None,
) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, Dict]]:
```

At the `capacity_check = check_account_capacity(account, jobs[0])` line (~line 111), pass the precomputed usage. Use `_USAGE_NOT_PROVIDED` as the absent-batch sentinel (imported from `slurm.accounts`):
```python
from slurm.accounts import _USAGE_NOT_PROVIDED
capacity_check = check_account_capacity(
    account, jobs[0],
    precomputed_usage=usage_batch.get(account, _USAGE_NOT_PROVIDED) if usage_batch else _USAGE_NOT_PROVIDED,
)
```

When `usage_batch` is provided and `account` is a key, `dict.get` returns either the usage dict or `None` (no running jobs) — both are valid pre-fetched values. When `usage_batch` is absent or the account is not in it, `_USAGE_NOT_PROVIDED` triggers the fallback `get_account_usage` call.

### Step 6 — Call `get_account_usage_batch` in `_run_once_inner` before the filter

In `_run_once_inner`, after the early-exit check on `pending_jobs_by_account` (after line 811) and **before** `filter_pending_jobs_by_account_capacity`:

```python
# Batch fetch running-job usage for all pending accounts in one squeue call
usage_batch = get_account_usage_batch(set(pending_jobs_by_account.keys()))

pending_jobs_by_account, capacity_cache = filter_pending_jobs_by_account_capacity(
    pending_jobs_by_account, usage_batch=usage_batch
)
```

Import `get_account_usage_batch` in the `from slurm.accounts import ...` block at line 41.

---

## Implementation Checklist

- [ ] `Set` added to typing import in `slurm/accounts.py`
- [ ] `get_account_usage_batch` implemented with per-account node tracking
- [ ] `get_account_usage` is a thin wrapper around batch function
- [ ] `_USAGE_NOT_PROVIDED` sentinel added at module level in `slurm/accounts.py`
- [ ] `check_account_capacity` accepts `precomputed_usage=` parameter (defaults to sentinel)
- [ ] `filter_pending_jobs_by_account_capacity` accepts `usage_batch=` parameter and passes it through
- [ ] `_run_once_inner` calls batch before filter and passes result
- [ ] `get_account_usage_batch` imported in `kill_preemptable_jobs.py`
- [ ] Existing tests pass unchanged (patch targets remain `slurm.accounts.get_account_usage`)
- [ ] New tests in `tests/test_account_usage_batch.py`

---

## Test Plan

All new tests in `tests/test_account_usage_batch.py`.

### `test_batch_issues_single_squeue_call`
Patch `slurm.accounts.run_command`. Pass 3 accounts. Assert called exactly once with no `--account=` in the cmd. Assert all 3 accounts are keys in the result.

### `test_batch_aggregates_per_account`
Mock `run_command` with 6 lines — 3 per account, 2 distinct accounts. Mock `get_alloc_tres_batch` returns empty. Assert each account's `total_cpus` equals the sum of CPU fields for its lines only.

### `test_batch_per_account_nodes_independent`
Mock 2 accounts each with jobs on distinct nodes. Assert `total_nodes` for each account counts only its own nodes (not the union).

### `test_batch_absent_account_returns_none`
3 accounts requested, 2 in squeue output. Assert missing account maps to `None`.

### `test_batch_empty_output_all_none`
Mock `run_command` returning `""`. Assert all requested accounts map to `None`.

### `test_batch_alloc_tres_called_once_for_all_accounts`
Mock squeue output with jobs needing scontrol spread across 3 accounts. Assert `get_alloc_tres_batch` called once; all job IDs in the single call.

### `test_batch_emits_verbose_log_per_account`
Patch `logging_utils.VERBOSITY = 1`. Assert one `account_usage` log line per account in result.

### `test_get_account_usage_wrapper_delegates`
Patch `slurm.accounts.get_account_usage_batch`. Call `get_account_usage("acct")`. Assert batch called with `{"acct"}` and wrapper returns batch result for that key.

### `test_check_capacity_uses_precomputed_usage`
Call `check_account_capacity(account, job, precomputed_usage=<usage>)`. Patch `get_account_usage`. Assert `get_account_usage` not called.

### `test_check_capacity_falls_back_without_precomputed`
Call without `precomputed_usage`. Patch `get_account_usage`. Assert it is called once.

### `test_filter_passes_usage_batch_to_check_capacity`
Call `filter_pending_jobs_by_account_capacity({acct: [job]}, usage_batch={acct: <usage>})`. Patch `check_account_capacity` to record kwargs. Assert `precomputed_usage=<usage>` was passed.

### `test_run_once_inner_batch_called_once` (integration — in `tests/test_business_logic.py`)
Patch `slurm.accounts.get_account_usage_batch`. Patch all Slurm I/O. Run through `filter_pending_jobs_by_account_capacity` with 2 accounts. Assert batch called once; `get_account_usage` never called.

### `test_batch_account_string_format_with_cluster_suffix`
**Purpose:** Guard against the key-mismatch risk where `squeue %a` returns a different format than the account strings in `pending_jobs_by_account`.

**Setup:** Mock `run_command` to return a squeue line where the `%a` field is `"fpd:g4sim@milano"` (full `facility:repo@cluster` format — the format SDF uses). Call `get_account_usage_batch({"fpd:g4sim@milano"})`.

**Assert:**
- The result contains the key `"fpd:g4sim@milano"` (not `"fpd:g4sim"` or some truncated form).
- `result["fpd:g4sim@milano"]` is not `None` — the job was attributed to the correct account.

**Why this matters:** If `squeue %a` returned `fpd:g4sim` (without `@milano`) but the dict key is `fpd:g4sim@milano`, the batch lookup would silently return `None` for every account and fall through to per-account calls — defeating the whole optimisation and silently miscounting usage. This test locks in the assumed format.

### `test_batch_result_matches_per_account_calls`
**Purpose:** Numerical correctness — assert the batch function produces the same aggregated totals as calling `get_account_usage` individually for each account.

**Setup:** Mock `run_command` to return squeue output for 2 accounts, each with 2 jobs of known CPU/memory values. Mock `get_alloc_tres_batch` to return empty. Call both `get_account_usage_batch({"acct_a", "acct_b"})` and `get_account_usage("acct_a")` / `get_account_usage("acct_b")` separately (using the same mocked output via `clear_scontrol_cache` + `clear_sacctmgr_cache` between calls if needed — or by directly calling the underlying logic with the fixture).

**Assert:** For each account, `batch_result[acct]["total_cpus"]` == `per_account_result["total_cpus"]`, and same for `total_mem_gb`, `total_gpus`, `total_nodes`, `total_jobs`. This is the definitive "calculations don't change" regression guard.

---

## Pre-implementation Notes

The following issues from the original engineering review are resolved in this revised plan:

1. **#007 signature clash** — Implementation Steps 5-6 are written against the current post-#007 codebase. `filter_pending_jobs_by_account_capacity` already returns a 2-tuple; Step 6's call site uses the correct `pending_jobs_by_account, capacity_cache = filter_pending_jobs_by_account_capacity(...)` form.

2. **Batch call ordering** — Step 6 explicitly places `get_account_usage_batch` *before* `filter_pending_jobs_by_account_capacity`. This is the only correct ordering: the batch result must exist before the filter calls `check_account_capacity` for each account.

3. **Per-account node tracking** — Step 2 explicitly calls out `per_account_nodes: Dict[str, Set[str]]` as a required data structure. A single shared `all_nodes` set would compute wrong `total_nodes` per account.

4. **Kwarg naming consistency** — `process_account(usage=...)` kwarg name from #007 is unchanged. This plan adds `precomputed_usage=` on `check_account_capacity` (a separate function with a different context).

6. **None-sentinel ambiguity** (new finding from re-review) — `precomputed_usage=None` would be ambiguous: does `None` mean "not provided" (trigger fallback) or "no running jobs" (valid batch result)? Resolved by a module-level `_USAGE_NOT_PROVIDED = object()` sentinel. `check_account_capacity` defaults to the sentinel; only the sentinel triggers a fallback `get_account_usage` call. `None` from the batch result (account has no jobs) is accepted as-is.

5. **verbose_log preservation** — Step 2 explicitly notes that `get_account_usage_batch` emits one log line per account in the result.

---

## Relationship to Other Tasks

- **#007 (cache limits/usage):** ✅ Complete — the `capacity_cache` threading is already in place. This todo populates the `"usage"` key in the cache via the batch function rather than per-account calls.
- **#009 (batch sacctmgr):** ✅ Complete — `get_account_limits` already uses the batch cache. This todo does the same for `get_account_usage`.
- **#006 (scontrol cache):** ✅ Complete — `get_alloc_tres_batch` already uses the shared scontrol cache. The batch function calls it once for all accounts.
