# TODO #010 — Precompute parse_account in sort key functions

> **Priority:** 🟢 P3 — Low
> **Status:** ✅ Complete
> **Branch:** main
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** 2026-06-14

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

### All Call Sites

There are three call sites in `analysis/resources.py` that need fixing:

| Location | Line | Context |
|---|---|---|
| `sort_jobs_by_priority` | 38 | inside `get_sort_key(job)`, called once per job in `sorted()` |
| `calculate_minimum_jobs_needed` | 156 | inside `sorted()` key lambda, inside a per-node loop (line 146) — each job on N nodes is parsed N times |
| `select_jobs_to_terminate` | 508 | inside `sorted()` key lambda, inside a per-node loop (line 496) — same duplication pattern |

### Architecture

```
BEFORE — sort_jobs_by_priority (resources.py:31-42)
=========================================================
jobs = [job_A(account="fac:repo1"), job_B(account="fac:repo1"), job_C(account="fac:repo2")]

sorted(jobs, key=get_sort_key)
  -> get_sort_key(job_A): parse_account("fac:repo1")  # call 1
  -> get_sort_key(job_B): parse_account("fac:repo1")  # call 2 — duplicate
  -> get_sort_key(job_C): parse_account("fac:repo2")  # call 3

AFTER — sort_jobs_by_priority
=========================================================
account_cache = {
    "fac:repo1": parse_account("fac:repo1"),   # called once
    "fac:repo2": parse_account("fac:repo2"),   # called once
}
sorted(jobs, key=get_sort_key)
  -> get_sort_key(job_A): account_cache["fac:repo1"]  # O(1) dict lookup
  -> get_sort_key(job_B): account_cache["fac:repo1"]  # O(1) dict lookup
  -> get_sort_key(job_C): account_cache["fac:repo2"]  # O(1) dict lookup


BEFORE — calculate_minimum_jobs_needed inner sort (resources.py:152-158)
=========================================================
for node_name in sorted(jobs_by_node.keys()):   # iterates per node
    node_jobs = jobs_by_node[node_name]          # job_A appears on 3 nodes
    node_jobs_sorted = sorted(
        node_jobs,
        key=lambda j: (
            int(j.get("priority", 0)),
            "default" not in parse_account(j.get("account", ""))["repo"].lower(),
            # parse_account("fac:repo1") called for job_A on each of 3 nodes
        ),
    )

AFTER — calculate_minimum_jobs_needed
=========================================================
# Before the per-node loop (around line 146):
account_cache = {
    job.get("account", ""): parse_account(job.get("account", ""))
    for job in terminatable_jobs
}
for node_name in sorted(jobs_by_node.keys()):
    node_jobs_sorted = sorted(
        node_jobs,
        key=lambda j: (
            int(j.get("priority", 0)),
            "default" not in account_cache[j.get("account", "")]["repo"].lower(),
        ),
    )


BEFORE — select_jobs_to_terminate else-branch sort (resources.py:504-510)
=========================================================
for node, node_jobs in jobs_by_node.items():
    node_jobs_sorted = sorted(
        unique_node_jobs,
        key=lambda j: (
            float(j.get("priority", "0")),
            0 if parse_account(j.get("account", "")).get("repo") == "default" else 1,
            # parse_account called per job per node iteration
        ),
    )

AFTER — select_jobs_to_terminate
=========================================================
# Before the per-node loop (around line 496):
account_cache = {
    job.get("account", ""): parse_account(job.get("account", ""))
    for job in sorted_jobs
}
for node, node_jobs in jobs_by_node.items():
    node_jobs_sorted = sorted(
        unique_node_jobs,
        key=lambda j: (
            float(j.get("priority", "0")),
            0 if account_cache[j.get("account", "")].get("repo") == "default" else 1,
        ),
    )
```

### Concrete Function Signatures

No new public functions. The change is purely internal to three existing functions. The only structural addition is a local variable `account_cache: Dict[str, Dict]` in each function body:

```python
# In sort_jobs_by_priority(jobs: List[Dict[str, str]]) -> List[Dict[str, str]]
# Add before the inner def get_sort_key:
account_cache: Dict[str, Dict] = {
    job.get("account", ""): parse_account(job.get("account", ""))
    for job in jobs
}

# In calculate_minimum_jobs_needed(...)
# Add before `for node_name in sorted(jobs_by_node.keys()):` (line ~146):
account_cache: Dict[str, Dict] = {
    job.get("account", ""): parse_account(job.get("account", ""))
    for job in terminatable_jobs
}

# In select_jobs_to_terminate(...)
# Add before `for node, node_jobs in jobs_by_node.items():` (line ~496):
account_cache: Dict[str, Dict] = {
    job.get("account", ""): parse_account(job.get("account", ""))
    for job in sorted_jobs
}
```

### Edge Cases

- **Empty jobs list**: dict comprehension produces `{}`. The `account_cache` key `""` maps to `parse_account("") == {"facility": "", "repo": None, "cluster": None, "full": ""}`. The sort key accesses `.get("repo")` which returns `None` — same as the pre-change behaviour (`parse_account("")` was already called inline). No regression.
- **Missing "account" key**: `job.get("account", "")` produces `""` in both old and new code; cache key `""` is always present after comprehension.
- **`repo` is `None`**: The existing code at line 156 calls `"default" not in parse_account(...)["repo"].lower()` which would `AttributeError` if `repo` is `None`. This is a pre-existing bug, not introduced here. Do not fix it in this PR.
- **Tests**: Existing tests in `tests/test_helpers.py` (`test_sort_jobs_by_priority_*`) and `tests/test_select_jobs_to_terminate.py` exercise these paths without mocking `parse_account`. They will continue to pass because the cache is a pure local optimisation.
- **Closure capture in lambdas**: The `account_cache` variable is defined in the enclosing scope of each lambda and captured by reference. Since `account_cache` is never reassigned after creation, there is no closure-over-loop-variable hazard.

---

## Implementation Plan

### Step 1 — Update `sort_jobs_by_priority` in `analysis/resources.py` (lines 31-42)

Insert a dict comprehension on the line immediately before `def get_sort_key(job):` (currently line 33):

```python
account_cache: Dict[str, Dict] = {
    job.get("account", ""): parse_account(job.get("account", ""))
    for job in jobs
}
```

Replace the body of `get_sort_key` (line 38):
```python
# before
parsed = parse_account(job.get("account", ""))
# after
parsed = account_cache[job.get("account", "")]
```

Add `Dict` to the typing import at the top of the file if not already present (it is already imported via `from typing import Any, Dict, List, Optional`).

### Step 2 — Update inner sort in `calculate_minimum_jobs_needed` (line 152-158)

Locate the `for node_name in sorted(jobs_by_node.keys()):` loop that begins at approximately line 146. Insert the cache dict immediately before that loop:

```python
account_cache: Dict[str, Dict] = {
    job.get("account", ""): parse_account(job.get("account", ""))
    for job in terminatable_jobs
}
for node_name in sorted(jobs_by_node.keys()):
    ...
    node_jobs_sorted = sorted(
        node_jobs,
        key=lambda j: (
            int(j.get("priority", 0)),
            "default" not in account_cache[j.get("account", "")]["repo"].lower(),
        ),
    )
```

The cache is placed outside the node loop so it is built once for the whole function call, not once per node.

### Step 3 — Update inner sort in `select_jobs_to_terminate` else-branch (lines 486-510)

Locate the `else:` branch that begins at line 482. The per-node loop `for node, node_jobs in jobs_by_node.items():` begins at line 496. Insert the cache dict at the start of the `else:` block, before the `jobs_by_node` construction or at minimum before that loop:

```python
account_cache: Dict[str, Dict] = {
    job.get("account", ""): parse_account(job.get("account", ""))
    for job in sorted_jobs
}
```

Replace the key lambda at lines 506-509:
```python
# before
key=lambda j: (
    float(j.get("priority", "0")),
    0 if parse_account(j.get("account", "")).get("repo") == "default" else 1,
),
# after
key=lambda j: (
    float(j.get("priority", "0")),
    0 if account_cache[j.get("account", "")].get("repo") == "default" else 1,
),
```

### Step 4 — Verify no other `parse_account` calls remain inside sort key lambdas

Run:
```
grep -n "parse_account" analysis/resources.py
```

Confirm that `parse_account` no longer appears inside any `key=lambda` expression in `analysis/resources.py`.

### Step 5 — Run existing tests to confirm no regressions

```
python -m pytest tests/test_helpers.py tests/test_select_jobs_to_terminate.py tests/test_business_logic.py tests/test_calculate_minimum.py -v
```

All tests must pass without modification.

---

## Implementation Checklist

- [ ] `sort_jobs_by_priority` precomputes account parse dict
- [ ] `calculate_minimum_jobs_needed` inner sort precomputes account parse dict
- [ ] `select_jobs_to_terminate` inner sort precomputes account parse dict
- [ ] Existing tests pass unchanged

---

## Test Plan

All tests go in `tests/test_helpers.py` unless noted. No mocking of `parse_account` — tests assert observable sort order.

### test_sort_jobs_by_priority_duplicate_accounts_parsed_once
**File:** `tests/test_helpers.py`
**What it asserts:** When multiple jobs share the same account string, `sort_jobs_by_priority` returns the correct order. Specifically, use `unittest.mock.patch` on `parse_account` with `wraps=parse_account` to count invocations; assert call count equals the number of *unique* account strings (not the number of jobs).
**Setup:** 5 jobs, 2 distinct account strings (3 jobs with account A, 2 with account B), varied priorities.
**Assert:** `parse_account` called exactly 2 times; returned list is sorted ascending by priority.

### test_sort_jobs_by_priority_all_same_account
**File:** `tests/test_helpers.py`
**What it asserts:** With N jobs all sharing one account string, `parse_account` is called exactly once and sort order is still correct.
**Setup:** 3 jobs, all `account="fac:repo@cluster"`, priorities 5, 1, 3.
**Assert:** call count == 1; order is [1, 3, 5].

### test_sort_jobs_by_priority_empty_account_string
**File:** `tests/test_helpers.py`
**What it asserts:** Jobs with missing `account` key (defaulting to `""`) are handled without `KeyError`. Existing `test_sort_jobs_by_priority_basic_ordering` already covers non-empty accounts; this covers the empty-string edge case.
**Setup:** 2 jobs, both without `account` key, different priorities.
**Assert:** Returns list sorted by priority; no exception raised.

### test_calculate_minimum_jobs_needed_account_cache_per_node_loop
**File:** `tests/test_calculate_minimum.py`
**What it asserts:** `calculate_minimum_jobs_needed` produces the same result after the refactor. This is a regression test — pick an existing test scenario with multi-node jobs (so `parse_account` would previously be called multiple times) and assert the `min_jobs_needed` result is unchanged.
**Setup:** Re-use or extend an existing fixture where a job spans 2 nodes, so the old code would call `parse_account` twice per job.
**Assert:** `min_jobs_needed` and `mem_job_ids` match expected values (same as before refactor).

### test_select_jobs_to_terminate_account_cache_correctness
**File:** `tests/test_select_jobs_to_terminate.py`
**What it asserts:** The else-branch per-node sort (CPU/GPU-only path, no memory requirement) still picks the lowest-priority default-repo job first after the cache refactor.
**Setup:** Two jobs on the same node, same priority, one with `account="fac:default@c"` and one with `account="fac:g4sim@c"`. Analysis has `total_mem_needed=0`, `insufficient_*=False`, `min_jobs_needed=1`.
**Assert:** The job with `repo=="default"` is selected (appears first in `jobs_to_terminate`), confirming that `account_cache` lookup preserves the tiebreak logic.

### test_select_jobs_to_terminate_duplicate_accounts_do_not_cause_keyerror
**File:** `tests/test_select_jobs_to_terminate.py`
**What it asserts:** When all jobs in `sorted_jobs` share one account string, the cache dict contains exactly one entry and no `KeyError` is raised.
**Setup:** 3 jobs, all `account="fac:repo@c"`, distinct `job_id` and `priority`. Analysis requires killing 1.
**Assert:** `len(jobs_to_terminate) == 1`; the lowest-priority job is selected; no exception.

---

## Relationship to Other Tasks

- Independent of all other efficiency tasks.
- Trivial implementation — can be bundled with #011 in one PR.

---

## Engineering Review

**Verdict: PASS WITH WARNINGS**

The plan is correct and well-scoped. Two warnings require attention before implementation.

---

### Findings

**1. Line 156 pre-existing `AttributeError` is now a latent KeyError too — document the guard needed**

`calculate_minimum_jobs_needed` line 156 uses `["repo"].lower()` (bracket access, not `.get`), so if `repo` is `None` (account string with no `:` separator, e.g. `"sharedonly"`) this raises `AttributeError`. The plan correctly calls this a pre-existing bug and says "do not fix here." However, the cache dict comprehension at line 147-149 will silently pre-compute `parse_account("sharedonly")` — which returns `{"repo": None, ...}` — and cache it correctly. The crash still occurs at the bracket access `.lower()` call downstream, not at the cache lookup. This is safe; the plan's "do not fix" stance is appropriate, but the Implementation Plan should note that line 156 retains the crash potential — a follow-up issue exists.

**2. Inconsistency between the three cache variable names and `sorted_jobs` vs `terminatable_jobs`**

In `select_jobs_to_terminate`, the plan iterates `for job in sorted_jobs` to build the cache (line 153-156 of the Design section). In `calculate_minimum_jobs_needed`, the cache iterates `for job in terminatable_jobs`. These are different parameter names for the same concept but named differently across functions — this is correct as-is (each function's parameter name is used). No action needed but worth flagging so the implementer uses the right variable in each scope.

**3. `calculate_minimum_jobs_needed` cache comprehension may include jobs not in the sort path**

The inner sort at line 152-158 only fires when `mem_needed_from_jobs > 0 and node_mem_info` (the conditional at line 140). If that branch is not entered, the cache dict is built but never used. This is harmless, but the cache should still be placed before the conditional block (at approximately line 145) since moving it inside would require duplicating it. The Implementation Plan's instruction to place it "before the `for node_name` loop" is correct — no change needed, just confirming.

**4. Test `test_sort_jobs_by_priority_duplicate_accounts_parsed_once` — mock target path is under-specified**

The proposed test patches `parse_account` using `unittest.mock.patch`. The patch target must match where `parse_account` is looked up at call time, which is `analysis.resources.parse_account` (since `resources.py` imports it with `from helpers import parse_account`). The test description does not specify the patch target string. If the test author patches `helpers.parse_account` instead, the assertion on call count will be wrong (will always show 0 calls since `resources.py` holds its own reference). The Test Plan should explicitly state: `patch("analysis.resources.parse_account", wraps=parse_account)`.

**5. `test_calculate_minimum_jobs_needed_account_cache_per_node_loop` — no `parse_account` call-count assertion**

The proposed test for `calculate_minimum_jobs_needed` is a regression test that checks numeric output, not that `parse_account` is actually called fewer times. This is acceptable for a behavioural regression guard, but if the goal is to verify the optimisation landed, a call-count assertion (same approach as finding #4) would provide a stronger guarantee. Consider adding a call-count assertion here as well.

**6. `select_jobs_to_terminate` else-branch: cache key completeness**

The `else` branch (lines 482-563 of `resources.py`) uses `sorted_jobs` for the cache source. However, the inner sort at lines 504-510 operates on `unique_node_jobs`, which is a deduplicated subset of `jobs_by_node[node]`. The jobs in `unique_node_jobs` are a strict subset of `sorted_jobs`, so every job that reaches the sort key will have its account key in the cache. No KeyError risk. Confirmed safe.

**7. No `account_cache` needed in `sort_jobs_by_priority` for the `get_sort_key` closure — double-check shadow**

`sort_jobs_by_priority` defines `get_sort_key(job)` as an inner function (line 33). The plan adds `account_cache` before the inner `def`. The inner function then uses `account_cache` from the enclosing scope. Python resolves this via LEGB (enclosing scope), not as a closure-over-loop-variable, so there is no hazard. This is already noted in the Edge Cases section — confirmed correct.

---

### Suggested Amendments

**Implementation Plan, Step 1:** Add a note: "When the inner `def get_sort_key` references `account_cache`, Python captures it from the enclosing function scope. No `nonlocal` declaration is needed."

**Test Plan, `test_sort_jobs_by_priority_duplicate_accounts_parsed_once`:** Specify the patch target explicitly:
```python
with patch("analysis.resources.parse_account", wraps=parse_account) as mock_pa:
```
Without this, the test will pass vacuously (0 calls counted) if the wrong module is patched.

**Test Plan:** Consider adding a parallel call-count test for `calculate_minimum_jobs_needed` on the inner sort path (a multi-node job appears in two `jobs_by_node` entries; without the cache, `parse_account` is called twice for that job across the two node iterations).

---

### Dependency Notes

No ordering constraint on other open todos. #011 touches the same `else` branch of `select_jobs_to_terminate` (lines 486-490) and the `calculate_minimum_jobs_needed` return dict. If #010 and #011 are bundled in one PR, they interact in the `else` branch: #011 replaces the `jobs_by_node` rebuild while #010 changes what happens inside the per-node sort. Both are purely additive to their respective targets and do not conflict, but the combined diff in the `else` branch should be reviewed as a unit to confirm no double-edit on lines 486-510.
