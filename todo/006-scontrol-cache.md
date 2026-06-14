# TODO #006 — Cache `scontrol show job -o` per cycle

> **Priority:** 🟠 P1 — High
> **Status:** ✅ Complete
> **Branch:** main
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** 2026-06-14

---

## Problem Statement

`scontrol show job -o` dumps every job on the cluster — it is the most expensive Slurm query (O(all jobs), typically 2-10s on a loaded cluster). It is called **3-5 times per iteration** by three different functions that each need different fields from the same output:

| Caller | File | What it reads |
|---|---|---|
| `get_jobs_reqtres()` | `slurm/jobs.py` | `ReqTRES`, `OverSubscribe` |
| `get_alloc_tres_batch()` | `slurm/jobs.py` | `AllocTRES` |
| `get_node_job_statistics()` | `slurm/nodes.py` | `AllocTRES`, `JobState` |

Each call independently fetches and parses the entire cluster job list, extracting only the fields it needs and discarding the rest.

### What fails today

| Scenario | Current behaviour | Desired behaviour |
|---|---|---|
| 5-account run | 3 `scontrol` calls (~9s on busy cluster) | 1 `scontrol` call (~3s) |
| 100 pending jobs | Each batch of job IDs triggers a fresh full dump | One dump, shared across all callers |

---

## Goals

1. `scontrol show job -o` is called **exactly once per `_run_once_inner` invocation**.
2. All three current callers parse the same cached output without re-fetching.
3. Cache is strictly cycle-scoped — never persists across iterations (no stale data).
4. Existing function signatures unchanged (callers pass job_id lists; internal implementation uses cache).

## Non-Goals

- Caching `scontrol show node -o` (separate query, separate cadence).
- Persistent cross-iteration caching (risky — jobs finish between cycles).
- Changing caller interfaces.

---

## Design

### Architecture

Introduce a cycle-scoped cache in `slurm/jobs.py`. The simplest correct implementation is a module-level `_scontrol_jobs_cache` dict that is populated on first call within a cycle and cleared at the start of each `_run_once_inner`:

```
_run_once_inner()
    └── slurm.jobs.clear_scontrol_cache()   ← called once at entry

get_jobs_reqtres(job_ids)
    └── _get_scontrol_jobs()                ← populates cache on first call
        └── if cache empty: run_command(["scontrol", "show", "job", "-o"])
            parse → Dict[job_id → raw_fields_dict]
            store in _scontrol_jobs_cache

get_alloc_tres_batch(job_ids)
    └── _get_scontrol_jobs()                ← returns cached result

get_node_job_statistics()                   (slurm/nodes.py)
    └── import and call _get_scontrol_jobs()
```

### Key Decisions

- **Module-level dict, cleared explicitly** — simpler than a TTL timer; the orchestrator knows exactly when a cycle starts.
- **Parse once into `Dict[job_id → dict_of_fields]`** — each caller extracts its own fields from the shared dict rather than re-parsing raw lines.
- `clear_scontrol_cache()` called at the top of `_run_once_inner` (not at the end) — ensures a fresh start even if the previous iteration crashed mid-way.

### Before/After Data Flow

```
BEFORE
======
_run_once_inner
  │
  ├─ get_pending_jobs_with_assocgrpnodelimit
  │    └─ get_jobs_reqtres(job_ids)
  │         └─ run_command(["scontrol", "show", "job", "-o"])   ← CALL #1 (~3s)
  │              parse JobId= / OverSubscribe= / ReqTRES=
  │
  ├─ get_and_filter_preemptable_jobs
  │    └─ get_preemptable_jobs_on_nodes(nodes)
  │         └─ get_alloc_tres_batch(jobs_needing_scontrol)
  │              └─ run_command(["scontrol", "show", "job", "-o"])  ← CALL #2 (~3s)
  │                   parse JobId= / AllocTRES=
  │
  └─ process_accounts
       └─ (per account) get_node_job_statistics(nodes)
            └─ (inline, nodes.py:256-257)
                 run_command(["scontrol", "show", "job", "-o"])     ← CALL #3 (~3s)
                  parse JobId= / JobState= / AllocTRES=


AFTER
=====
_run_once_inner
  │
  ├─ clear_scontrol_cache()                    ← wipes _scontrol_jobs_cache = {}
  │
  ├─ get_pending_jobs_with_assocgrpnodelimit
  │    └─ get_jobs_reqtres(job_ids)
  │         └─ _get_scontrol_jobs()
  │              └─ cache MISS → run_command([...])   ← CALL #1 (~3s), result stored
  │                   returns Dict[job_id → {JobId, OverSubscribe, ReqTRES, AllocTRES,
  │                                          JobState, ...all fields}}
  │
  ├─ get_and_filter_preemptable_jobs
  │    └─ get_preemptable_jobs_on_nodes(nodes)
  │         └─ get_alloc_tres_batch(jobs_needing_scontrol)
  │              └─ _get_scontrol_jobs()
  │                   └─ cache HIT → returns cached dict (0s)
  │
  └─ process_accounts
       └─ get_node_job_statistics(nodes)
            └─ _get_scontrol_jobs()              ← imported from slurm.jobs
                 └─ cache HIT → returns cached dict (0s)
```

### New Function Signatures

In `slurm/jobs.py` — add at module level (after imports, before `get_jobs_reqtres`):

```python
# Module-level cycle-scoped cache.
# Keys are job_id strings; values are dicts of all space-delimited key=value
# fields from the corresponding scontrol output line.
_scontrol_jobs_cache: Dict[str, Dict[str, str]] = {}


def clear_scontrol_cache() -> None:
    """Clear the cycle-scoped scontrol job cache.

    Must be called at the top of _run_once_inner() and in test fixtures.
    """
    global _scontrol_jobs_cache
    _scontrol_jobs_cache = {}


def _get_scontrol_jobs() -> Dict[str, Dict[str, str]]:
    """Return the full scontrol show job -o output parsed as a dict.

    On the first call per cycle the subprocess is executed and the result
    is stored in _scontrol_jobs_cache.  Subsequent calls return the cached
    dict without a subprocess call.

    Returns:
        Dict mapping job_id (str) to a dict of every key=value field on
        that job's output line, e.g.:
            {"12345": {"JobId": "12345", "JobState": "RUNNING",
                       "AllocTRES": "cpu=48,mem=30G", ...}, ...}
        Returns an empty dict if scontrol produces no output.
    """
```

The value dict maps bare field names (left of `=`) to their raw string values (right of `=`).  For example, the field `AllocTRES=cpu=48,mem=30G` is stored as `{"AllocTRES": "cpu=48,mem=30G"}`.  Fields with embedded `=` characters (like TRES strings) are handled by splitting on the **first** `=` only (`field.split("=", 1)`).

### Edge Cases

| Scenario | Behaviour |
|---|---|
| `_get_scontrol_jobs()` called before `clear_scontrol_cache()` (e.g. module freshly imported in tests) | `_scontrol_jobs_cache` is `{}` so the first call fetches normally — no stale state at import time. |
| `scontrol` returns empty string (cluster down / no jobs) | Cache stores `{}`. Callers see empty dict; they already have fallback defaults for missing job_ids. |
| Job finishes between cache-fill and a later lookup within the same cycle | The job's entry is still in the cache from the first fetch. This is acceptable: the same race exists today, and cycles are short (~3-10s). |
| `get_node_job_statistics` called outside of `_run_once_inner` (e.g. in a manual test script) | Cache is empty, so `_get_scontrol_jobs()` performs the subprocess call normally — correct behaviour. |
| Two tests run back-to-back without clearing cache | `conftest.py:reset_global_state` clears the cache before and after each test, so no bleed between tests. |
| `get_node_job_statistics` currently duplicates the inline parse logic (nodes.py:254-290) rather than calling `get_alloc_tres_batch` | After this change the inline block is replaced by a call to `_get_scontrol_jobs()` with a lookup into the returned dict — no more duplicated parse logic. |

---

## Implementation Plan

### Step 1 — Add cache dict, `clear_scontrol_cache()`, and `_get_scontrol_jobs()` in `slurm/jobs.py`

File: `slurm/jobs.py`

1a. After the existing imports (after line 13), add the module-level cache variable:
```python
_scontrol_jobs_cache: Dict[str, Dict[str, str]] = {}
```

1b. Before `get_jobs_reqtres` (before line 16), add the two helper functions with signatures exactly as shown in the Design section above.

Implementation of `_get_scontrol_jobs()`:
- Check `if _scontrol_jobs_cache:` — if truthy, return it immediately.
- Call `output = run_command(["scontrol", "show", "job", "-o"])`.
- If `output` is empty/falsy, set `_scontrol_jobs_cache = {}` and return `{}`.
- Parse: for each non-empty line in `output.split("\n")`, find `JobId=<id>` by scanning space-delimited fields. Build `fields = {}` by splitting each field token on `"="` with `maxsplit=1` (handles TRES strings containing `=`). Store `_scontrol_jobs_cache[job_id] = fields`.
- Return `_scontrol_jobs_cache`.

### Step 2 — Refactor `get_jobs_reqtres` (slurm/jobs.py lines 16-64) to use `_get_scontrol_jobs()`

Replace the block at lines 22-58 (the `run_command` call and the two-pass field-extraction for loop) with:
```python
all_jobs = _get_scontrol_jobs()
for job_id in requested_job_ids:
    fields = all_jobs.get(job_id)
    if not fields:
        continue
    mem_gb = 0.0
    gpus = 0
    exclusive = False
    over = fields.get("OverSubscribe", "")
    exclusive = over in ("USER", "NO")
    tres_str = fields.get("ReqTRES", "")
    if tres_str:
        gpus = parse_gpu_count_from_tres(tres_str)
        for item in tres_str.split(","):
            if item.startswith("mem="):
                gb = parse_memory_to_gb(item.split("=")[1])
                if gb > 0:
                    mem_gb = gb
    jobs_tres[job_id] = {"gpus": gpus, "mem_gb": mem_gb, "exclusive": exclusive}
```
The early-return for `not output` (currently line 27) is replaced by the per-job `if not fields: continue` path; the fallback loop (lines 60-62) is unchanged.

### Step 3 — Refactor `get_alloc_tres_batch` (slurm/jobs.py lines 67-112) to use `_get_scontrol_jobs()`

Replace the `run_command` call and the for-loop over lines (lines 73-106) with:
```python
all_jobs = _get_scontrol_jobs()
for job_id in requested_job_ids:
    fields = all_jobs.get(job_id)
    if not fields:
        continue
    result = {"gpus": 0, "mem_gb": 0.0}
    tres_str = fields.get("AllocTRES", "")
    if tres_str:
        result["gpus"] = parse_gpu_count_from_tres(tres_str)
        for item in tres_str.split(","):
            if item.startswith("mem="):
                gb = parse_memory_to_gb(item.split("=")[1])
                if gb > 0:
                    result["mem_gb"] = gb
    jobs_alloc[job_id] = result
```
The early-return for `not output` (line 78) is replaced by the per-job `if not fields: continue` path; the fallback loop (lines 108-110) is unchanged.

### Step 4 — Replace inline `scontrol` call in `get_node_job_statistics` (slurm/nodes.py lines 254-290)

In `slurm/nodes.py`, the block at lines 254-290:
```python
    if jobs_needing_lookup:
        from slurm.jobs import get_alloc_tres_batch
        cmd2 = ["scontrol", "show", "job", "-o"]
        scontrol_out = run_command(cmd2)
        if scontrol_out:
            lookup_set = set(jobs_needing_lookup)
            for line in scontrol_out.split("\n"):
                ...
```
Replace with:
```python
    if jobs_needing_lookup:
        from slurm.jobs import _get_scontrol_jobs
        all_jobs = _get_scontrol_jobs()
        lookup_set = set(jobs_needing_lookup)
        for job_id in lookup_set:
            if job_id not in job_info_map:
                continue
            fields = all_jobs.get(job_id)
            if not fields:
                continue
            if fields.get("JobState") != "RUNNING":
                continue
            tres_str = fields.get("AllocTRES", "")
            if tres_str:
                gpus = parse_gpu_count_from_tres(tres_str)
                if gpus > 0:
                    job_info_map[job_id]["gpus"] = gpus
                for item in tres_str.split(","):
                    if item.startswith("mem="):
                        gb = parse_memory_to_gb(item.split("=")[1])
                        if gb > 0:
                            job_info_map[job_id]["mem_gb"] = gb
```
Remove the `from slurm.jobs import get_alloc_tres_batch` import that was inside the `if jobs_needing_lookup:` block (it is no longer needed).

### Step 5 — Call `clear_scontrol_cache()` at the top of `_run_once_inner` (kill_preemptable_jobs.py)

In `kill_preemptable_jobs.py`, add to the import at lines 45-50:
```python
from slurm.jobs import (  # noqa: F401
    get_jobs_reqtres, get_alloc_tres_batch, get_alloc_tres_from_scontrol,
    get_pending_jobs_with_assocgrpnodelimit, get_nodes_by_account,
    get_preemptable_jobs_on_nodes, get_nodes_with_only_preemptable_jobs,
    get_partition_counts, clear_scontrol_cache,
)
```

In `_run_once_inner` (line 772), insert as the very first statement after the function signature (before line 780):
```python
    from slurm.jobs import clear_scontrol_cache
    clear_scontrol_cache()
```
(Or use the top-level import added above — either works; prefer the top-level import for consistency.)

### Step 6 — Update `tests/conftest.py` fixture to clear the cache

In `tests/conftest.py`, add the import of the new symbols at the top alongside the existing `slurm.nodes` import:
```python
import slurm.jobs as slurm_jobs
```

In the `reset_global_state` fixture (lines 13-22), add `slurm_jobs.clear_scontrol_cache()` immediately after the `slurm_nodes._nodelist_cache.clear()` calls — both before the `yield` and after it:
```python
@pytest.fixture(autouse=True)
def reset_global_state():
    logging_utils.VERBOSITY = 0
    slurm_nodes._nodelist_cache.clear()
    slurm_jobs.clear_scontrol_cache()
    logger.disable("kill_preemptable_jobs")
    yield
    logging_utils.VERBOSITY = 0
    slurm_nodes._nodelist_cache.clear()
    slurm_jobs.clear_scontrol_cache()
    logger.enable("kill_preemptable_jobs")
```

---

## Implementation Checklist

- [ ] `_scontrol_jobs_cache` and helpers added to `slurm/jobs.py`
- [ ] `get_jobs_reqtres` uses cache
- [ ] `get_alloc_tres_batch` uses cache
- [ ] `get_node_job_statistics` uses cache
- [ ] `clear_scontrol_cache()` called in `_run_once_inner`
- [ ] `conftest.py` fixture clears cache
- [ ] Existing tests pass unchanged
- [ ] New test: calling `get_jobs_reqtres` + `get_alloc_tres_batch` in sequence only triggers one `scontrol` subprocess

---

## Test Plan

All tests go in a new file `tests/test_scontrol_cache.py` unless noted. Use `mocker` from `pytest-mock` (already used in `tests/test_run_command.py`). Each test imports `slurm.jobs` directly and calls `clear_scontrol_cache()` in setup (the `autouse` fixture in `conftest.py` handles this automatically, but it is also called explicitly in each test class's setup for clarity).

### test_get_scontrol_jobs_calls_subprocess_once
- Patch `slurm.commands.run_command` to return a minimal two-job scontrol output string.
- Call `_get_scontrol_jobs()` twice in sequence.
- Assert `run_command` was called exactly **once** (not twice).
- Assert the returned dict has two keys matching the two `JobId=` values in the fixture.

### test_get_scontrol_jobs_returns_empty_dict_when_no_output
- Patch `slurm.commands.run_command` to return `""`.
- Call `_get_scontrol_jobs()`.
- Assert the result is `{}`.
- Call `_get_scontrol_jobs()` again.
- Assert `run_command` was called **twice** (empty result should not be cached as a permanent hit — the cache dict is `{}` which is falsy, so the second call re-fetches).

  _Note: this is the only edge case where "cache empty = falsy = re-fetch" may be undesirable on a genuinely empty cluster. Accept this behaviour; a real empty cluster is rare and the extra fetch is cheap._

### test_clear_scontrol_cache_resets_cache
- Patch `run_command` to return a single-job output string.
- Call `_get_scontrol_jobs()` — populates cache.
- Call `clear_scontrol_cache()`.
- Call `_get_scontrol_jobs()` again.
- Assert `run_command` was called **twice** (cache was cleared between calls).

### test_get_jobs_reqtres_uses_cache
- Patch `run_command` to return a two-job scontrol fixture string with both `ReqTRES=` and `OverSubscribe=` fields.
- Call `get_jobs_reqtres(["100", "200"])`.
- Call `get_jobs_reqtres(["100"])` again.
- Assert `run_command` was called **once** total across both calls.
- Assert the returned dicts have the correct `gpus`, `mem_gb`, `exclusive` values for the fixture data.

### test_get_alloc_tres_batch_uses_cache
- Patch `run_command` to return a single-job scontrol fixture string with `AllocTRES=cpu=48,mem=30G,gres/gpu=2`.
- Call `get_alloc_tres_batch(["999"])`.
- Assert `run_command` called once and result has `gpus=2`.
- Call `get_alloc_tres_batch(["999"])` again.
- Assert `run_command` still called only once (cache hit).

### test_reqtres_and_alloc_tres_share_single_subprocess_call
- Patch `run_command` to return a fixture with two jobs: one needing ReqTRES, one needing AllocTRES.
- Call `get_jobs_reqtres(["100"])` then `get_alloc_tres_batch(["200"])`.
- Assert `run_command` was called **once** total.
- Assert each call returns the expected values from the shared fixture.

### test_get_jobs_reqtres_fallback_for_missing_job
- Patch `run_command` to return a scontrol output that contains job `"100"` but not `"999"`.
- Call `get_jobs_reqtres(["100", "999"])`.
- Assert `run_command` called once.
- Assert result has `"999"` mapped to `{"gpus": 0, "mem_gb": 0.0, "exclusive": False}` (existing fallback logic unchanged).

### test_get_alloc_tres_batch_fallback_for_missing_job
- Same pattern as above but for `get_alloc_tres_batch`.
- Assert missing job_id returns `{"gpus": 0, "mem_gb": 0.0}`.

### test_get_scontrol_jobs_parses_fields_correctly
- Construct a synthetic scontrol line with known `JobId=`, `JobState=`, `AllocTRES=`, `ReqTRES=`, `OverSubscribe=` values.
- Patch `run_command` to return that single line.
- Call `_get_scontrol_jobs()` and inspect the returned dict.
- Assert each field is present as a key with the correct raw string value (splitting on first `=` only).
- Specifically check that `AllocTRES` value is the full TRES string (e.g. `"cpu=48,mem=30G,gres/gpu=2"`) without truncation.

### test_conftest_clears_cache_between_tests (integration — no mock)
- Add this to `tests/test_scontrol_cache.py` as two consecutive test methods in the same class (not sharing state).
- Test A: manually set `slurm.jobs._scontrol_jobs_cache = {"dirty": {}}` then assert it is non-empty.
- Test B: assert `slurm.jobs._scontrol_jobs_cache == {}` (the autouse fixture cleared it between tests).
- This validates the conftest fixture is working without needing a subprocess call.

### test_get_node_job_statistics_uses_cache (in `tests/test_scontrol_cache.py`)
- Patch `slurm.commands.run_command` using a side-effect list:
  - First call (for `sinfo -N -h ...`): return a minimal sinfo output for one node.
  - Second call (for `squeue --states=RUNNING ...`): return a minimal squeue output for one job with `gpu_count=0` (forcing the scontrol lookup path).
  - Third call (for `scontrol show job -o`): return a scontrol line for that job with `AllocTRES=gres/gpu=1`.
- Call `get_node_job_statistics({"node1"})`.
- Assert the scontrol subprocess was called exactly once.
- Assert the returned stats for `node1` reflect `gpus=1` from the AllocTRES.
- Now call `get_alloc_tres_batch(["<same job_id>"])`.
- Assert the scontrol subprocess was still called only once total (cache hit in jobs.py).

---

## Problems & Solutions

*(Add entries as encountered during implementation.)*

---

## Open Questions

1. **Should `_get_scontrol_jobs` accept a subset of job_ids or always fetch all?** — Recommendation: always fetch all (that's what scontrol does; filtering by job_id requires multiple calls or `show job <id> <id> ...` which has ARG_MAX limits).

---

## Relationship to Other Tasks

- **#007 (cache account limits/usage):** Independent — different Slurm commands.
- **#002 (module split):** ✅ Complete — this lands cleanly in `slurm/jobs.py`.

---

## Engineering Review

**Verdict: PASS WITH WARNINGS**

The plan is architecturally sound and the implementation is minimal and correct for its stated scope. The core cache design (module-level dict, explicit clear at cycle start) is the right call. Three findings need attention before implementation begins.

---

### Findings

**1. [CORRECTNESS] `get_node_job_statistics` does NOT call `get_alloc_tres_batch` — the plan's Step 4 replacement code is subtly different from what it claims to replace**

The plan says (p.14): "Remove the `from slurm.jobs import get_alloc_tres_batch` import that was inside the `if jobs_needing_lookup:` block (it is no longer needed)."

Looking at `slurm/nodes.py` lines 254-290: the existing code imports `get_alloc_tres_batch` at line 255 but then immediately **ignores it** — it runs its own inline `run_command(cmd2)` and parse loop instead. `get_alloc_tres_batch` is a dead import in this block. The plan's Step 4 correctly replaces the inline `run_command` with `_get_scontrol_jobs()`, which is the right fix. The misleading description does not affect correctness but will confuse the implementer. The checklist item "get_node_job_statistics uses cache" correctly describes what to do; just ignore the description about removing a `get_alloc_tres_batch` call that was never actually made.

**2. [CORRECTNESS] The proposed Step 4 replacement for `get_node_job_statistics` loses the early-exit optimization from the current parse loop**

The current loop (nodes.py:261-290) breaks out of the field scan as soon as both `job_id` and `job_state` are found (line 272: `if job_id and job_state: break`), then does a second field scan only if state is RUNNING. The proposed replacement iterates over `lookup_set` and does `all_jobs.get(job_id)` — which is O(1) and actually better. However, the plan's replacement code (Step 4 pseudocode) calls `_get_scontrol_jobs()` which returns the full all-jobs dict; the inner loop structure is cleaner than the current code. No issue here — noting that the replacement is a strict improvement.

**3. [CORRECTNESS] Empty-output behaviour differs between old and new `get_jobs_reqtres` / `get_alloc_tres_batch` — the plan's handling is correct but Step 2 and Step 3 need to retain the fallback-for-all-jobs behavior**

Current code (jobs.py lines 26-27): if `scontrol` returns empty string, immediately returns `{job_id: defaults...}` for **all** requested job IDs. After the refactor, the `if not fields: continue` path leaves those job IDs absent from `jobs_tres`, and the fallback loop (lines 60-62, unchanged per the plan) fills them in. This is functionally identical. The plan correctly notes "The early-return for `not output` ... is replaced by the per-job `if not fields: continue` path; the fallback loop ... is unchanged." Confirm the fallback loops at lines 60-62 and 108-110 are explicitly preserved — the plan says so but the checklist does not call this out.

**4. [CORRECTNESS — CRITICAL] Step 5 has a duplicate/conflicting import strategy**

Step 5 says to add `clear_scontrol_cache` to the top-level import block at lines 45-50 **and also** add an inline `from slurm.jobs import clear_scontrol_cache` at the top of `_run_once_inner`. The plan says "prefer the top-level import for consistency" — use only the top-level import. The inline import at the start of `_run_once_inner` must be dropped entirely. Leaving both creates a confusing redundant import. This is a documentation ambiguity, not a runtime bug, but it will cause the implementer to include dead code.

**5. [MISSING STEP] `_get_scontrol_jobs` is a private function; `nodes.py` importing it via `from slurm.jobs import _get_scontrol_jobs` introduces a private-symbol cross-module import**

The plan deliberately uses `_get_scontrol_jobs` in nodes.py (Step 4). This is acceptable for internal code but means there is no stable API boundary. If the cache is ever refactored, nodes.py will break silently. Not a blocking concern for this PR, but the design doc should acknowledge this as an intentional internal coupling. Consider adding a brief note to the Edge Cases table or the Key Decisions section. Low priority.

**6. [TEST GAP] `test_get_scontrol_jobs_returns_empty_dict_when_no_output` tests re-fetch on empty output but the test description says this is "the only edge case where ... re-fetch may be undesirable on a genuinely empty cluster" — this should be an explicitly documented decision in the plan**

The current test asserts that `run_command` is called **twice** when output is empty (because `{}` is falsy, so the cache is never considered warm). This is correct but means a cluster with no running jobs causes an extra subprocess call per `_get_scontrol_jobs()` invocation within a cycle. For the normal case this is negligible. The plan already notes the acceptance of this behaviour; the test is correct as written. No change required, but ensure the docstring for `_get_scontrol_jobs()` documents this explicitly: "An empty cluster response (`{}`) is not cached as a hit; each call will re-fetch until a non-empty result is stored."

**7. [TEST GAP] No test for `get_node_job_statistics` sharing the cache with the jobs-side callers in the same cycle**

The plan's `test_get_node_job_statistics_uses_cache` (last test) correctly verifies that after `get_node_job_statistics` fills the cache, a subsequent `get_alloc_tres_batch` call hits the cache. But the reverse — `get_jobs_reqtres` runs first (filling the cache), then `get_node_job_statistics` runs and hits the cache — is the primary production path (it mirrors `_run_once_inner` call order). This reverse direction test is missing. Add a test that calls `get_jobs_reqtres` first, then `get_node_job_statistics`, and asserts `run_command` for scontrol was called exactly once total.

**8. [SCOPE — NOTE] The `get_alloc_tres_from_scontrol` wrapper (jobs.py lines 115-118) now transparently benefits from the cache via `get_alloc_tres_batch`**

No change needed; noting that this function (`DEPRECATED: use get_alloc_tres_batch()`) correctly gets the cache benefit for free. The deprecation notice is unchanged and correct.

---

### Suggested Amendments

**Implementation Plan, Step 5:** Delete the paragraph starting with "In `_run_once_inner` (line 772), insert as the very first statement..." — use only the top-level import added in the same step. The inline import is redundant.

**Test Plan, add test:** `test_get_jobs_reqtres_fills_cache_for_subsequent_get_node_job_statistics` — call `get_jobs_reqtres(["100"])` first, then call `get_node_job_statistics({"node1"})` (with squeue and sinfo mocked to return minimal fixtures), and assert `run_command` for `scontrol show job -o` was called exactly once total across both calls.

**`_get_scontrol_jobs` docstring:** Add a note that an empty-output result (`{}`) is not treated as a cache hit and will re-fetch on each subsequent call within the same cycle.

---

### Dependency Notes

- No other todo needs to land first. #002 (module split) is already complete.
- #007 is independent. Both can be implemented concurrently without conflict.
- #011 and #010 are independent and do not touch any of the modified files.
- If #007 lands first and modifies `_run_once_inner`, ensure the `clear_scontrol_cache()` insertion in Step 5 is rebased onto the updated function signature.
