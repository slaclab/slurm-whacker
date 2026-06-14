# TODO #011 — Reuse jobs_by_node between calculate and select

> **Priority:** 🟢 P3 — Low
> **Status:** ✅ Complete
> **Branch:** main
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** 2026-06-14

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

### Data Flow — Before vs After

```
BEFORE
──────
process_account()  [kill_preemptable_jobs.py:420-423]
  │
  ├── calculate_minimum_jobs_needed(partition_pending, partition_preemptable, node_mem_info)
  │     │
  │     ├── BUILD jobs_by_node  [resources.py:126-129]
  │     │     for job in terminatable_jobs:
  │     │         for node in job.get("nodes", []):
  │     │             jobs_by_node[node].append(job)
  │     │
  │     └── returns analysis dict  (jobs_by_node discarded)
  │
  └── select_jobs_to_terminate(partition_preemptable, analysis, node_mem_info)
        │
        └── REBUILD jobs_by_node  [resources.py:486-490]
              jobs_by_node = defaultdict(list)
              for job in sorted_jobs:
                  for node in job.get("nodes", []):
                      if node in viable_nodes:
                          jobs_by_node[node].append(job)


AFTER
─────
process_account()  [kill_preemptable_jobs.py:420-423]  (unchanged)
  │
  ├── calculate_minimum_jobs_needed(partition_pending, partition_preemptable, node_mem_info)
  │     │
  │     ├── BUILD jobs_by_node  [resources.py:126-129]  (unchanged)
  │     │
  │     └── returns analysis dict  ← NOW INCLUDES "jobs_by_node": dict(jobs_by_node)
  │
  └── select_jobs_to_terminate(partition_preemptable, analysis, node_mem_info)
        │
        ├── jobs_by_node = analysis.get("jobs_by_node")  ← USE cached version
        │
        └── if jobs_by_node is None:   ← fallback for legacy / test callers
                REBUILD (same logic as before, filtered by viable_nodes)
```

### Key implementation detail: filtering difference

The two builds are **not identical**. The one in `calculate_minimum_jobs_needed` (line 126-129) maps every job to **every node it touches**, with no filter. The one in `select_jobs_to_terminate` (lines 487-490) filters so only nodes in `viable_nodes` are included.

The cached `jobs_by_node` from `calculate_minimum_jobs_needed` is the **superset** (all nodes). In `select_jobs_to_terminate`, when using the cached dict, the existing node-loop (`for node, node_jobs in jobs_by_node.items()`) already naturally skips nodes not in `viable_nodes` because the downstream code only acts on nodes that satisfy the memory constraint. The loop at line 496 (`for node, node_jobs in jobs_by_node.items()`) does not filter by `viable_nodes` directly; it only checks whether `best_single_node` is later set. This means the cached version is a safe drop-in: iterating extra nodes that fail the CPU/GPU threshold is harmless — they just won't become `best_single_node`.

However, to be precise: the `viable_nodes`-filtered version keeps `jobs_by_node` smaller, reducing the inner loop. When substituting the cached (unfiltered) version, the inner loop over nodes will visit more nodes, but correctness is preserved.

### Concrete function signatures (no changes to public API)

```python
# analysis/resources.py

def calculate_minimum_jobs_needed(
    pending_jobs: List[Dict[str, str]],
    terminatable_jobs: List[Dict[str, str]],
    node_mem_info: Dict[str, Dict[str, float]],
) -> Dict:
    # Return dict gains one new key:
    #   "jobs_by_node": Dict[str, List[Dict]]
    #     — plain dict (not defaultdict) mapping node_name -> [job, ...]
    #     — includes ALL nodes from terminatable_jobs (no viable_nodes filter)
    ...

def select_jobs_to_terminate(
    sorted_jobs: List[Dict],
    analysis: Dict,
    node_mem_info: Optional[Dict[str, Dict[str, float]]] = None,
) -> List[Dict]:
    # Signature unchanged.
    # Internally reads analysis.get("jobs_by_node") as the prebuilt map.
    ...
```

### Edge Cases

1. **`analysis` dict lacks `"jobs_by_node"` key** — the `analysis.get("jobs_by_node")` call returns `None`; the fallback rebuild path executes. This covers: old tests that construct `analysis` dicts by hand (e.g., `test_select_jobs_to_terminate.py` lines 49-67), and any future callers that pass a minimal analysis dict.

2. **`terminatable_jobs` is empty in `calculate_minimum_jobs_needed`** — `jobs_by_node` will be `{}` (empty dict). `select_jobs_to_terminate` receives it as an empty dict; the `for node, node_jobs in jobs_by_node.items()` loop at line 496 iterates zero times; `best_single_node` stays `None`; control falls through to the fallback path at line 538. Behaviour unchanged.

3. **Jobs with `nodes=[]` or missing `"nodes"` key** — `job.get("nodes", [])` already handles this in the existing build (line 128). The cached dict will simply not contain an entry for such jobs. The fallback rebuild in `select_jobs_to_terminate` has the same handling (line 488).

4. **`node_mem_info` is `{}` (empty)** — `viable_nodes` is built from `best_node_for_mem` (possibly `None`) and node_mem_info keys. When both are empty and `mem_needed == 0`, `viable_nodes` is populated from all job nodes (line 389). The cached `jobs_by_node` contains all node→job mappings, so no correctness issue.

5. **Tests that call `select_jobs_to_terminate` directly with a hand-crafted `analysis` dict** — existing tests in `test_select_jobs_to_terminate.py` do not include `"jobs_by_node"` in their `analysis` dict. The fallback path ensures they continue to work without modification.

---

## Implementation Plan

### Step 1 — Add `"jobs_by_node"` to the return dict of `calculate_minimum_jobs_needed`

File: `analysis/resources.py`, function `calculate_minimum_jobs_needed`, lines 313–331.

In the `return { ... }` block (line 313), add one new entry after the existing keys:

```python
"jobs_by_node": dict(jobs_by_node),
```

`jobs_by_node` is already a local variable assigned at line 126 and populated at lines 127–129. Convert it to a plain `dict` (not `defaultdict`) before returning so callers receive a predictable type. No other change to this function.

### Step 2 — Use the cached `jobs_by_node` in `select_jobs_to_terminate` (the `else` branch)

File: `analysis/resources.py`, function `select_jobs_to_terminate`.

The `else` branch begins at line 482 (`else:`) and the rebuild of `jobs_by_node` is at lines 486–490:

```python
jobs_by_node = defaultdict(list)
for job in sorted_jobs:
    for node in job.get("nodes", []):
        if node in viable_nodes:
            jobs_by_node[node].append(job)
```

Replace these five lines with:

```python
_cached_jbn = analysis.get("jobs_by_node")
if _cached_jbn is not None:
    jobs_by_node = _cached_jbn
else:
    jobs_by_node = defaultdict(list)
    for job in sorted_jobs:
        for node in job.get("nodes", []):
            if node in viable_nodes:
                jobs_by_node[node].append(job)
```

No other changes to `select_jobs_to_terminate`. The rest of the `else` branch (the `for node, node_jobs in jobs_by_node.items()` loop starting at line 496) consumes `jobs_by_node` identically regardless of whether it came from the cache or the fallback rebuild.

### Step 3 — Verify existing tests pass unchanged

Run:

```
pytest tests/ -q
```

All existing tests must pass. No test modifications are required for correctness. Tests in `test_select_jobs_to_terminate.py` that supply hand-crafted `analysis` dicts without `"jobs_by_node"` will exercise the fallback path and must still pass.

---

## Implementation Checklist

- [ ] `jobs_by_node` added to analysis return dict
- [ ] `select_jobs_to_terminate` uses it when present, rebuilds if absent
- [ ] Existing tests pass unchanged

---

## Test Plan

All new tests belong in `tests/test_calculate_minimum.py` or a new `tests/test_jobs_by_node_reuse.py`. Use the `node()`, `pending_job()`, and `running_job()` helpers from `tests/conftest.py`.

### Test 1 — `test_calculate_minimum_returns_jobs_by_node`

**File:** `tests/test_calculate_minimum.py`

**What it asserts:**
- `calculate_minimum_jobs_needed()` return dict contains the key `"jobs_by_node"`.
- The value is a plain `dict` (not a `defaultdict`).
- Keys are node names from the terminatable jobs' `nodes` lists.
- Each key maps to a list containing exactly the job(s) that ran on that node.

**Setup:** Two terminatable jobs, job `"200"` on `["node1"]` and job `"201"` on `["node2"]`.

**Expected:** `result["jobs_by_node"] == {"node1": [<job200>], "node2": [<job201>]}`.

### Test 2 — `test_calculate_minimum_jobs_by_node_multi_node_job`

**File:** `tests/test_calculate_minimum.py`

**What it asserts:**
- A job spanning multiple nodes (e.g. `nodes=["node1", "node2"]`) appears under **both** node keys in `jobs_by_node`.

**Setup:** One terminatable job with `nodes=["node1", "node2"]`.

**Expected:** `result["jobs_by_node"]["node1"]` and `result["jobs_by_node"]["node2"]` both contain the same job dict.

### Test 3 — `test_calculate_minimum_jobs_by_node_empty_terminatable`

**File:** `tests/test_calculate_minimum.py`

**What it asserts:**
- When `terminatable_jobs=[]`, `result["jobs_by_node"]` is `{}` (empty dict, not absent).

### Test 4 — `test_select_uses_cached_jobs_by_node_not_rebuilt`

**File:** `tests/test_jobs_by_node_reuse.py` (new file)

**What it asserts:**
- When `analysis["jobs_by_node"]` is present, `select_jobs_to_terminate` uses it.
- Specifically: inject a `jobs_by_node` that maps `"nodeX"` to `[job_B]` even though `sorted_jobs` only contains `job_A` on `"nodeX"`. If the function rebuilds from `sorted_jobs` it would find `job_A`; if it uses the cache it finds `job_B`. Assert that `job_B` is in the result.

**Note:** This directly proves the cache path is taken, not the rebuild path.

### Test 5 — `test_select_falls_back_when_jobs_by_node_absent`

**File:** `tests/test_jobs_by_node_reuse.py`

**What it asserts:**
- When `analysis` does not contain `"jobs_by_node"` (simulating old/legacy callers), `select_jobs_to_terminate` rebuilds from `sorted_jobs` and returns the correct result.
- Use the same scenario as existing `test_select_jobs_returns_empty_when_memory_insufficient` but without `"jobs_by_node"` in the analysis dict; result must still be `[]`.

### Test 6 — `test_select_falls_back_when_jobs_by_node_is_none`

**File:** `tests/test_jobs_by_node_reuse.py`

**What it asserts:**
- When `analysis["jobs_by_node"] = None` explicitly, the fallback rebuild executes without error and produces a correct result.

### Test 7 — `test_round_trip_calculate_to_select_uses_same_jobs_by_node`

**File:** `tests/test_jobs_by_node_reuse.py`

**What it asserts:**
- Call `calculate_minimum_jobs_needed()` then pass its return dict directly to `select_jobs_to_terminate()`.
- Assert the returned jobs-to-terminate list is identical to the result of calling `select_jobs_to_terminate()` with an analysis dict that has `"jobs_by_node"` removed (i.e., both paths produce the same selection).

**Setup:** Two terminatable jobs on `"node1"`, one pending job needing CPUs satisfied by killing both. Use `node_mem_info` with enough free memory so the `else` branch (single-node CPU/GPU optimisation) is taken inside `select_jobs_to_terminate`.

---

## Relationship to Other Tasks

- Independent. Can be bundled with #010 in one PR.

---

## Engineering Review

**Verdict: PASS WITH WARNINGS**

---

### Findings

**1. Correctness: viable_nodes filtering difference is handled but the analysis is incomplete (WARNING)**

The plan correctly identifies that the cached `jobs_by_node` (all nodes) is a superset of the `viable_nodes`-filtered version. The claim in "Key implementation detail" (line 108) is that iterating extra nodes is "harmless — they just won't become `best_single_node`." This is true for the per-node loop at line 496 because `best_single_node` is only set when `cumulative_cpus >= cpus_needed` and `cumulative_gpus >= gpus_needed`. A node with no matching entries in `viable_nodes` would still be iterated, but the CPU/GPU threshold check prevents it from being chosen only if its jobs cannot satisfy the targets alone.

However, there is a subtlety: a node that is NOT in `viable_nodes` but happens to have enough preemptable jobs to satisfy CPU/GPU alone could become `best_single_node` when using the cached (unfiltered) `jobs_by_node`, whereas the filtered build would have excluded it entirely. The existing behavior deliberately restricts selection to `viable_nodes` — nodes with enough free memory for the pending job. Using the superset dict could cause a regression where jobs on a non-memory-viable node are selected.

Concrete path: `mem_needed == 0` branch at line 388-390 adds ALL job nodes to `viable_nodes`, so in the zero-memory case the filter is moot. For `mem_needed > 0` with no `mem_job_ids`, `viable_nodes` contains only nodes with `free_mem_gb >= mem_needed`. A node that has jobs but insufficient free memory would appear in the cached dict but not in the filtered dict. If that node's jobs alone satisfy CPUs/GPUs, the cached path selects them incorrectly.

**Recommendation:** When using the cached dict, apply the `viable_nodes` filter before the per-node loop (or filter the cached dict on the way in). The simplest fix is:

```python
_cached_jbn = analysis.get("jobs_by_node")
if _cached_jbn is not None:
    jobs_by_node = {n: jobs for n, jobs in _cached_jbn.items() if n in viable_nodes}
else:
    jobs_by_node = defaultdict(list)
    for job in sorted_jobs:
        for node in job.get("nodes", []):
            if node in viable_nodes:
                jobs_by_node[node].append(job)
```

This preserves both the performance goal (no re-iteration of `sorted_jobs`) and the correctness invariant.

**2. Test 4 design relies on an artificial injection that may not reflect the real bug (MINOR)**

Test 4 (`test_select_uses_cached_jobs_by_node_not_rebuilt`) injects a synthetic `jobs_by_node` where `node_mem_info` is also needed to make the `else` branch execute. The test scenario uses `job_B` in the cache but `job_A` in `sorted_jobs` — a clever probe. However, for this to reach the inner `else` branch (line 482), `mem_job_ids` must be empty and none of the insufficient-resource guards must trigger. The test plan does not specify what the `analysis` dict should look like, so the implementer needs to craft it carefully. Worth noting explicitly in the test file comment.

**3. Return type mismatch: `dict(jobs_by_node)` creates a shallow copy of a defaultdict-of-lists, which is correct, but the type annotation on the return of `calculate_minimum_jobs_needed` says `-> Dict` (no inner type). The docstring addition should clarify the value type as `Dict[str, List[Dict]]`.**  This is low-risk documentation-only but worth capturing given this function's type is now part of a contract.

**4. Test 7 setup caveat: The `else` branch (single-node CPU/GPU optimisation) only executes when `mem_job_ids` is empty (i.e., `mem_jobs` list is empty). The test setup specifies "enough free memory so the `else` branch is taken" — concretely this means `best_node_for_mem` must exist and `mem_job_ids` must be `set()`, AND `node_mem_info` must supply sufficient free memory. The test description should specify the exact `node_mem_info` values so the `else` branch is reliably entered. If `mem_jobs` is non-empty the test will exercise the `if mem_jobs:` branch instead and produce a false green.**

**5. No test covers a multi-node job where the same job appears under two node keys in the cached dict, and that job is then deduplicated in the `unique_node_jobs` loop (lines 497-502). Test 2 covers the `calculate` side. A counterpart test in `test_jobs_by_node_reuse.py` that verifies `select_jobs_to_terminate` handles the duplicated-job scenario (a job appearing under both node entries in the cached dict) would close this gap. The existing dedup logic at lines 497-502 should handle it, but there is no test confirming it.**

---

### Suggested Amendments

**Implementation Plan, Step 2:** Replace the proposed replacement block with the `viable_nodes`-filtered version shown in Finding 1 above. This eliminates the correctness risk without changing the fallback path.

**Test Plan, Test 4:** Add explicit `analysis` dict values showing `mem_job_ids=set()`, `insufficient_*=False`, `best_node_for_mem=None` or `best_node_for_mem` pointing to a node not matching any job, so the `else` branch is definitively entered.

**Test Plan, Test 7:** Explicitly state the `node_mem_info` must have `free_mem_gb >= mem_needed` for `viable_nodes` to be populated via the `node_mem_info` loop (line 384-387), and that `mem_job_ids` must be `set()` so `mem_jobs` is empty.

**Test Plan (new Test 8):** Add a test that passes a cached `jobs_by_node` containing a multi-node job (same job dict under two node keys) and asserts the job is only terminated once (not duplicated in the returned list).

---

### Dependency Notes

No blocking dependencies. Finding 1 is a correctness risk that must be addressed before merging, but it only requires a one-line change to the Step 2 code block — no architectural changes. All other findings are low-risk or documentation quality. The PR can land independently of #006-#010.
