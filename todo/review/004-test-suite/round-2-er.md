## Engineering Review: TODO #004 — Automated Test Suite

---

## Step 0: Scope Challenge

**What existing code already partially solves sub-problems?**
- `tests/test_select_jobs_to_terminate.py` already demonstrates the correct pattern: plain dicts, `sys.path.insert(0, str(Path(__file__).parent.parent))`, direct function import. 7 tests passing.
- The existing test file already uses string TRES values correctly in job dicts (e.g., `"cpus": "48"`, `"mem": "30GB"`).

**Minimum set of changes to achieve the goal:**
- 4 new files: `conftest.py`, `test_helpers.py`, `test_calculate_minimum.py`, `pytest.ini`
- 1 new file: `requirements-dev.txt`
- 1 Makefile target addition
- 1 directory move (`tests/manual/`)
- Total: 5 new files + 2 edits (Makefile, stale imports). Proportionate to the goal.

**Complexity check:**
No new abstractions introduced. The plan adds tests only, no production code changes. The only structural complexity is the `conftest.py` autouse fixture which is standard pytest infrastructure.

**Completeness check — is the plan doing the complete version?**
No. The plan correctly scopes to pure functions only. However, I have identified one correctness error in the branch specification (see Branch 9 below) and several missing edge cases that would leave real regression paths uncovered.

---

## Code Quality Review

### Are the proposed test cases complete for each function?

| Function | PRD Count | Actual Branches/Edges | Verdict |
|---|---|---|---|
| `parse_account` | 5 | 5 (with @, without @, without :, edge cases) | Adequate |
| `parse_job_array_count` | 7 | 8 (see below) | Missing 1 |
| `parse_tres_value` | 6 | 8 (see below) | Missing 2 |
| `sort_jobs_by_priority` | 3 | 4 (see below) | Missing 1 |
| `group_jobs_by_partition` | 2 | 3 (see below) | Missing 1 |
| `account_matches_filter` | 4 | 4 | Adequate |
| `get_facility_from_account` | 2 | 2 | Adequate |
| `format_job_scope` | 3 | 4 (see below) | Missing 1 |
| `format_account_user` | 2 | 2 | Adequate |
| `format_partition_qos` | 2 | 2 | Adequate |
| `calculate_minimum_jobs_needed` | 9 | 9 (but Branch 9 is WRONG) | 1 correctness error |

### Missing edge cases per function:

1. **`parse_job_array_count`**: Missing test for `"12345_[]"` (empty brackets). Code returns `max(0, 1) = 1`. This is a real edge from malformed squeue output.

2. **`parse_tres_value`**: Missing tests for:
   - `None` input (code checks `not tres_str` which handles None) — important because `job.get("mem")` can return None if key is absent
   - Non-string input like an int (would hit AttributeError on `.endswith()`, caught by except → returns 0.0)

3. **`sort_jobs_by_priority`**: Missing test for empty list input `[]` — trivial but guards against future changes that add logic before the sort.

4. **`group_jobs_by_partition`**: Missing test for empty list input → should return `{}`.

5. **`format_job_scope`**: Missing test where account has facility but no repo (e.g., `account="standalone"`) — returns None because `parsed.get("repo")` is None.

### DRY violations in proposed test structure:

The PRD proposes a `job_factory()` helper in `conftest.py` — good. However, `test_calculate_minimum.py` will need repeated construction of `node_mem_info` dicts. A `node_factory()` helper should also be documented (or at minimum a module-level constant like `DEFAULT_NODE_MEM` to avoid repeating `{"free_mem_gb": ..., "allocated_mem_gb": ..., "total_mem_gb": ...}` across 9 tests).

### Functions listed in PRD that are missing from the test plan:

None. All functions in the module design table map to test cases. The plan correctly defers `parse_memory_to_gb` and `parse_gpu_count_from_tres` to a follow-on slice.

---

## Test Review

### Diagram of all new test files and functions:

```
tests/
  conftest.py
    - reset_global_state()       [autouse fixture]
    - job_factory()              [helper — builds job dicts with defaults]

  test_helpers.py
    - test_parse_account[...]                    (5 parametrize cases)
    - test_parse_job_array_count[...]            (7 parametrize cases)
    - test_parse_tres_value[...]                 (6 parametrize cases)
    - test_sort_jobs_by_priority_*               (3 cases)
    - test_group_jobs_by_partition_*             (2 cases)
    - test_account_matches_filter[...]           (4 parametrize cases)
    - test_get_facility_from_account[...]        (2 parametrize cases)
    - test_format_job_scope[...]                 (3 parametrize cases)
    - test_format_account_user[...]              (2 parametrize cases)
    - test_format_partition_qos[...]             (2 parametrize cases)

  test_calculate_minimum.py
    - test_memory_already_satisfied              (Branch 1)
    - test_memory_needs_killing                  (Branch 2)
    - test_node_too_small_insufficient_mem       (Branch 3)
    - test_cpu_bottleneck_only                   (Branch 4)
    - test_gpu_bottleneck_only                   (Branch 5)
    - test_memory_jobs_alone_satisfy_all         (Branch 6)
    - test_job_array_multiplies_resources        (Branch 7)
    - test_no_terminatable_jobs                  (Branch 8)
    - test_empty_node_mem_info_with_mem_target   (Branch 9 — corrected)

  test_select_jobs_to_terminate.py             (existing 7 tests — unchanged)
```

### Per-test analysis:

**`test_helpers.py`** — all tests are pure function calls with no I/O. Input contracts are all correct (strings for TRES). Assertions use `==` on exact return values — sufficient for regression detection.

**`test_calculate_minimum.py`** — CRITICAL CORRECTNESS ISSUE with Branch 9:

The PRD states: "Branch 9: empty node_mem_info={} → memory treated as satisfied"

**This is WRONG.** Reading the code:
- Line 2458: `max_free_mem = max(...) if node_mem_info else 0.0` → with empty dict, max_free_mem = 0.0
- Line 2466: `memory_already_satisfied = (max_free_mem >= target_mem_needed) if target_mem_needed > 0 else True`
- If pending job needs memory (target_mem_needed > 0), then `memory_already_satisfied = (0.0 >= target_mem_needed) = False`
- Result: `insufficient_mem = True` (not satisfied!)

The only case where empty node_mem_info results in "memory treated as satisfied" is when `target_mem_needed = 0` (pending jobs have no memory requirement). The test plan needs to encode this nuance correctly or the implementation engineer will write a test that contradicts the code's actual behavior.

---

## Performance Review

**Will the suite run in < 10s?**
Yes. All functions under test are pure computation. No subprocess calls, no network, no sleep. Estimated: ~36 parametrized cases in test_helpers + 9 cases in test_calculate_minimum + 7 existing = 52 tests. At pure-Python speed, this is <1s.

**Any tests that might accidentally trigger subprocess calls?**
One risk: `calculate_minimum_jobs_needed` calls `debug_log()` which checks `VERBOSITY >= 2`. If the conftest autouse fixture fails to reset VERBOSITY (e.g., conftest import error), and a previous test sets VERBOSITY=2, then `debug_log` calls `logger.debug()`. This does NOT trigger subprocess calls — it just emits to loguru. Safe.

Another risk: `parse_account` is called inside `sort_jobs_by_priority` and `account_matches_filter`. These are pure string operations — safe.

The real subprocess risk is `expand_nodelist()` which is called nowhere in the pure functions under test. None of the test targets call it. Safe.

---

## Failure Modes

| Test Module | Silent Failure Mode | Has Coverage? | User-Visible Error? |
|---|---|---|---|
| `conftest.py` | Import error in `import kill_preemptable_jobs as kjp` (missing click/loguru) — fixture silently doesn't exist, tests run without reset, become order-dependent | No — conftest import failures are reported by pytest but easy to miss in CI if you only check exit code | pytest error output mentions "cannot import" but tests may still PASS if run in lucky order |
| `test_helpers.py` | `parse_tres_value` tested with `"30GB"` but production receives `"30.0GB"` — test passes but doesn't cover the actual format | Partially — PRD says "6 cases" but doesn't mandate the `.0` decimal format | Silent: test passes, regression on "30.0GB" goes undetected |
| `test_calculate_minimum.py` | Memory-related assertions check `insufficient_mem` but not `mem_job_ids` contents — a bug that picks the wrong jobs to kill would pass | Branch 2 should assert `mem_job_ids` exact set | Silent: test passes, wrong jobs get killed in production |
| `test_select_jobs_to_terminate.py` | Existing tests use `analysis` dict directly (bypass `calculate_minimum_jobs_needed`). If the analysis output format changes (new keys, renamed keys), these tests still pass but production breaks | No — integration gap between calculate_minimum output and select_jobs input | Silent: both units pass, integration breaks |

---

## Test Plan Artifact

### conftest.py

```python
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest
import kill_preemptable_jobs as kjp


@pytest.fixture(autouse=True)
def reset_global_state():
    """Reset module-level mutable state before and after each test."""
    kjp.VERBOSITY = 0
    kjp._nodelist_cache.clear()
    yield
    kjp.VERBOSITY = 0
    kjp._nodelist_cache.clear()
```

### test_helpers.py

#### test_parse_account

```python
@pytest.mark.parametrize("input_str,expected", [
    ("fpd:g4sim@milano", {"facility": "fpd", "repo": "g4sim", "cluster": "milano", "full": "fpd:g4sim@milano"}),
    ("fpd:g4sim", {"facility": "fpd", "repo": "g4sim", "cluster": None, "full": "fpd:g4sim"}),
    ("fpd", {"facility": "fpd", "repo": None, "cluster": None, "full": "fpd"}),
    ("shared:default@roma", {"facility": "shared", "repo": "default", "cluster": "roma", "full": "shared:default@roma"}),
    ("fpd:@milano", {"facility": "fpd", "repo": "", "cluster": "milano", "full": "fpd:@milano"}),
])
def test_parse_account(input_str, expected):
    assert kjp.parse_account(input_str) == expected
```

#### test_parse_job_array_count

```python
@pytest.mark.parametrize("job_id,expected", [
    ("12345", 1),                    # regular job
    ("12345_1", 1),                  # already-expanded array task
    ("12345_[1-10]", 10),            # range
    ("12345_[1-10:2]", 5),           # range with step (1,3,5,7,9)
    ("12345_[1,3,5]", 3),            # explicit list
    ("12345_[1-5,10,15-20]", 12),    # combination: 5 + 1 + 6
    ("12345_[0-99]", 100),           # large range
])
def test_parse_job_array_count(job_id, expected):
    assert kjp.parse_job_array_count(job_id) == expected
```

#### test_parse_tres_value

```python
@pytest.mark.parametrize("tres_str,is_memory,expected", [
    ("48", False, 48.0),             # CPU count
    ("30.0GB", True, 30.0),          # memory with decimal (actual squeue format)
    ("30GB", True, 30.0),            # memory without decimal
    ("150.5GB", True, 150.5),        # memory fractional
    ("N/A", False, 0.0),             # N/A sentinel
    ("", False, 0.0),                # empty string
    ("0", False, 0.0),              # zero as string
    ("4.5", False, 4.5),            # float-format CPU (rare but valid)
])
def test_parse_tres_value(tres_str, is_memory, expected):
    assert kjp.parse_tres_value(tres_str, is_memory=is_memory) == expected
```

#### test_sort_jobs_by_priority

```python
def test_sort_jobs_by_priority_basic_ordering():
    jobs = [
        {"job_id": "3", "priority": "5", "account": "fpd:g4sim@m"},
        {"job_id": "1", "priority": "1", "account": "fpd:g4sim@m"},
        {"job_id": "2", "priority": "3", "account": "fpd:g4sim@m"},
    ]
    result = kjp.sort_jobs_by_priority(jobs)
    assert [j["job_id"] for j in result] == ["1", "2", "3"]


def test_sort_jobs_by_priority_tiebreak_default_repo_first():
    jobs = [
        {"job_id": "A", "priority": "2", "account": "fpd:g4sim@m"},
        {"job_id": "B", "priority": "2", "account": "fpd:default@m"},
    ]
    result = kjp.sort_jobs_by_priority(jobs)
    assert [j["job_id"] for j in result] == ["B", "A"]


def test_sort_jobs_by_priority_missing_priority_sorts_last():
    jobs = [
        {"job_id": "A", "account": "fpd:g4sim@m"},          # no priority key
        {"job_id": "B", "priority": "2", "account": "fpd:g4sim@m"},
        {"job_id": "C", "priority": "invalid", "account": "fpd:g4sim@m"},  # non-numeric
    ]
    result = kjp.sort_jobs_by_priority(jobs)
    assert result[0]["job_id"] == "B"
    # A and C both get inf, stable sort preserves order
    assert result[1]["job_id"] == "A"
    assert result[2]["job_id"] == "C"
```

#### test_group_jobs_by_partition

```python
def test_group_jobs_by_partition_single():
    jobs = [
        {"job_id": "1", "partition": "milano"},
        {"job_id": "2", "partition": "milano"},
    ]
    result = kjp.group_jobs_by_partition(jobs)
    assert list(result.keys()) == ["milano"]
    assert len(result["milano"]) == 2


def test_group_jobs_by_partition_multiple():
    jobs = [
        {"job_id": "1", "partition": "milano"},
        {"job_id": "2", "partition": "roma"},
        {"job_id": "3", "partition": "milano"},
    ]
    result = kjp.group_jobs_by_partition(jobs)
    assert set(result.keys()) == {"milano", "roma"}
    assert len(result["milano"]) == 2
    assert len(result["roma"]) == 1
```

#### test_account_matches_filter

```python
@pytest.mark.parametrize("account,filter_set,expected", [
    ("fpd:g4sim@milano", {"fpd:other@milano"}, True),       # same facility matches
    ("fpd:g4sim@milano", {"atlas:sim@milano"}, False),      # different facility
    ("fpd:default@milano", {"fpd:g4sim@milano"}, False),    # default repo excluded
    ("fpd:g4sim@milano", set(), False),                     # empty filter set
])
def test_account_matches_filter(account, filter_set, expected):
    assert kjp.account_matches_filter(account, filter_set) == expected
```

#### test_get_facility_from_account

```python
@pytest.mark.parametrize("account,expected", [
    ("fpd:g4sim@milano", "fpd"),
    ("standalone", "standalone"),
])
def test_get_facility_from_account(account, expected):
    assert kjp.get_facility_from_account(account) == expected
```

#### test_format_job_scope

```python
@pytest.mark.parametrize("kwargs,expected", [
    ({"account": "fpd:g4sim@milano", "user": "ytl", "partition": "milano", "qos": "normal"}, "fpd:g4sim/ytl@milano^normal"),
    ({"account": None, "user": "ytl", "partition": "milano", "qos": "normal"}, None),
    ({"account": "fpd:g4sim@milano", "user": None, "partition": "milano", "qos": "normal"}, None),
])
def test_format_job_scope(kwargs, expected):
    assert kjp.format_job_scope(**kwargs) == expected
```

#### test_format_account_user

```python
@pytest.mark.parametrize("kwargs,expected", [
    ({"account": "fpd:g4sim@milano", "user": "ytl"}, "fpd:g4sim/ytl"),
    ({"account": None, "user": "ytl"}, None),
])
def test_format_account_user(kwargs, expected):
    assert kjp.format_account_user(**kwargs) == expected
```

#### test_format_partition_qos

```python
@pytest.mark.parametrize("kwargs,expected", [
    ({"partition": "milano", "qos": "normal"}, "milano^normal"),
    ({"partition": None, "qos": "normal"}, None),
])
def test_format_partition_qos(kwargs, expected):
    assert kjp.format_partition_qos(**kwargs) == expected
```

---

### test_calculate_minimum.py

#### Branch 1: Memory already satisfied (free mem >= target)

```python
def test_memory_already_satisfied():
    """When free memory on a node exceeds the pending job's need, no memory jobs needed."""
    pending = [{"job_id": "100", "cpus": "48", "mem": "30GB", "gpus": "0"}]
    terminatable = [
        {"job_id": "200", "cpus": "48", "mem": "30GB", "gpus": "0",
         "account": "shared:default@milano", "priority": "2", "nodes": ["node1"]},
    ]
    node_mem = {"node1": {"free_mem_gb": 100.0, "allocated_mem_gb": 380.0, "total_mem_gb": 480.0}}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    assert result["insufficient_mem"] is False
    assert result["jobs_for_mem"] == 0        # memory was already satisfied
    assert result["min_jobs_needed"] == 1     # 1 job needed for CPU
    assert result["best_node_for_mem"] == "node1"
```

#### Branch 2: Memory needs killing on best node

```python
def test_memory_needs_killing():
    """When free memory is insufficient, must kill jobs on best node to free memory."""
    pending = [{"job_id": "100", "cpus": "16", "mem": "150GB", "gpus": "0"}]
    terminatable = [
        {"job_id": "200", "cpus": "16", "mem": "60GB", "gpus": "0",
         "account": "shared:default@milano", "priority": "1", "nodes": ["node1"]},
        {"job_id": "201", "cpus": "16", "mem": "60GB", "gpus": "0",
         "account": "shared:default@milano", "priority": "2", "nodes": ["node1"]},
    ]
    # free=50, need 150. Kill job200 (60) → 110 < 150. Kill job201 (60) → 170 >= 150.
    # non_terminatable = allocated - total_preemptable = 310 - 120 = 190
    # fits_on_node: 190 + 150 = 340 <= 480 → True
    node_mem = {"node1": {"free_mem_gb": 50.0, "allocated_mem_gb": 310.0, "total_mem_gb": 480.0}}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    assert result["insufficient_mem"] is False
    assert result["best_node_for_mem"] == "node1"
    assert result["mem_job_ids"] == {"200", "201"}
    assert result["jobs_for_mem"] == 2
```

#### Branch 3: Node too small — insufficient_mem=True

```python
def test_node_too_small_insufficient_mem():
    """When no single node can provide enough memory, insufficient_mem is True."""
    pending = [{"job_id": "100", "cpus": "16", "mem": "400GB", "gpus": "0"}]
    terminatable = [
        {"job_id": "200", "cpus": "16", "mem": "30GB", "gpus": "0",
         "account": "shared:default@milano", "priority": "2", "nodes": ["node1"]},
    ]
    # free=50, preemptable=30, total available = 80 < 400
    node_mem = {"node1": {"free_mem_gb": 50.0, "allocated_mem_gb": 430.0, "total_mem_gb": 480.0}}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    assert result["insufficient_mem"] is True
    assert result["best_node_for_mem"] is None
```

#### Branch 4: CPU bottleneck only (no memory constraint)

```python
def test_cpu_bottleneck_only():
    """When pending job needs 0 memory, only CPU drives min_jobs_needed."""
    pending = [{"job_id": "100", "cpus": "96", "mem": "0", "gpus": "0"}]
    terminatable = [
        {"job_id": "200", "cpus": "48", "mem": "30GB", "gpus": "0",
         "account": "shared:default@milano", "priority": "1", "nodes": ["node1"]},
        {"job_id": "201", "cpus": "48", "mem": "30GB", "gpus": "0",
         "account": "shared:default@milano", "priority": "2", "nodes": ["node1"]},
    ]
    node_mem = {"node1": {"free_mem_gb": 100.0, "allocated_mem_gb": 380.0, "total_mem_gb": 480.0}}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    assert result["jobs_for_mem"] == 0        # memory was trivially satisfied (0 needed)
    assert result["jobs_for_cpu"] == 2        # need both jobs for 96 CPUs
    assert result["min_jobs_needed"] == 2
    assert result["insufficient_cpus"] is False
```

#### Branch 5: GPU bottleneck only

```python
def test_gpu_bottleneck_only():
    """When GPUs are the binding constraint, min_jobs_needed is driven by GPU count."""
    pending = [{"job_id": "100", "cpus": "4", "mem": "10GB", "gpus": "4"}]
    terminatable = [
        {"job_id": "200", "cpus": "16", "mem": "30GB", "gpus": "1",
         "account": "shared:default@milano", "priority": "1", "nodes": ["gpu1"]},
        {"job_id": "201", "cpus": "16", "mem": "30GB", "gpus": "1",
         "account": "shared:default@milano", "priority": "2", "nodes": ["gpu1"]},
        {"job_id": "202", "cpus": "16", "mem": "30GB", "gpus": "1",
         "account": "shared:default@milano", "priority": "3", "nodes": ["gpu1"]},
        {"job_id": "203", "cpus": "16", "mem": "30GB", "gpus": "1",
         "account": "shared:default@milano", "priority": "4", "nodes": ["gpu1"]},
    ]
    node_mem = {"gpu1": {"free_mem_gb": 100.0, "allocated_mem_gb": 380.0, "total_mem_gb": 480.0}}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    assert result["jobs_for_gpu"] == 4        # need 4 jobs for 4 GPUs
    assert result["jobs_for_cpu"] == 1        # 1 job (16 CPUs) covers 4 CPUs needed
    assert result["min_jobs_needed"] == 4     # GPU is binding
    assert result["insufficient_gpus"] is False
```

#### Branch 6: Memory jobs alone satisfy CPU+GPU

```python
def test_memory_jobs_alone_satisfy_all():
    """When memory-required jobs also provide enough CPU+GPU, no additional jobs needed."""
    pending = [{"job_id": "100", "cpus": "32", "mem": "200GB", "gpus": "0"}]
    terminatable = [
        {"job_id": "200", "cpus": "48", "mem": "80GB", "gpus": "0",
         "account": "shared:default@milano", "priority": "1", "nodes": ["node1"]},
        {"job_id": "201", "cpus": "48", "mem": "80GB", "gpus": "0",
         "account": "shared:default@milano", "priority": "2", "nodes": ["node1"]},
    ]
    # free=50, need 200. Kill both (80+80=160), 50+160=210 >= 200.
    # non_terminatable = 270 - 160 = 110; fits: 110 + 200 = 310 <= 480
    # Memory jobs provide 48+48=96 CPUs >= 32 needed. Shortcut triggers.
    node_mem = {"node1": {"free_mem_gb": 50.0, "allocated_mem_gb": 270.0, "total_mem_gb": 480.0}}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    assert result["jobs_for_mem"] == 2
    assert result["min_jobs_needed"] == 2     # memory jobs alone cover everything
    assert result["insufficient_mem"] is False
```

#### Branch 7: Job array multiplies CPU/GPU but memory takes max

```python
def test_job_array_multiplies_resources():
    """Job arrays multiply CPU/GPU requirements but memory uses max (single node constraint)."""
    # Array of 5 tasks, each needing 8 CPUs and 30GB mem
    pending = [{"job_id": "100_[1-5]", "cpus": "8", "mem": "30GB", "gpus": "0"}]
    terminatable = [
        {"job_id": "200", "cpus": "48", "mem": "30GB", "gpus": "0",
         "account": "shared:default@milano", "priority": "2", "nodes": ["node1"]},
    ]
    node_mem = {"node1": {"free_mem_gb": 100.0, "allocated_mem_gb": 380.0, "total_mem_gb": 480.0}}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    # target_cpus_needed = 8 * 5 = 40 (summed across array tasks)
    assert result["total_cpus_needed"] == 40.0
    # target_mem_needed = max(30GB) = 30 (NOT multiplied — single node constraint)
    assert result["total_mem_needed"] == 30.0
    # 48 CPUs from 1 job >= 40 needed
    assert result["min_jobs_needed"] == 1
    assert result["insufficient_cpus"] is False
```

#### Branch 8: No terminatable jobs — all requirements unmet

```python
def test_no_terminatable_jobs():
    """With no terminatable jobs, all resource requirements are unmet."""
    pending = [{"job_id": "100", "cpus": "48", "mem": "30GB", "gpus": "1"}]
    terminatable = []
    node_mem = {"node1": {"free_mem_gb": 10.0, "allocated_mem_gb": 470.0, "total_mem_gb": 480.0}}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    assert result["min_jobs_needed"] == 0     # len([]) = 0
    assert result["insufficient_cpus"] is True
    assert result["insufficient_gpus"] is True
    # Memory: best_node_mem_freed=0 + max_free=10 = 10 < 30 → insufficient
    assert result["insufficient_mem"] is True
```

#### Branch 9 (CORRECTED): Empty node_mem_info with memory target

```python
def test_empty_node_mem_info_with_mem_target():
    """With empty node_mem_info and a memory requirement, memory is INSUFFICIENT (not satisfied).
    
    NOTE: The PRD incorrectly states 'memory treated as satisfied'. 
    Code: max_free_mem=0.0 when node_mem_info={}, so memory_already_satisfied=False 
    when target_mem > 0. insufficient_mem=True.
    """
    pending = [{"job_id": "100", "cpus": "48", "mem": "30GB", "gpus": "0"}]
    terminatable = [
        {"job_id": "200", "cpus": "48", "mem": "30GB", "gpus": "0",
         "account": "shared:default@milano", "priority": "2", "nodes": ["node1"]},
    ]
    node_mem = {}  # empty — no node memory info available

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    # With empty node_mem_info: max_free_mem=0, memory_already_satisfied=False
    # mem_needed_from_jobs = 30 - 0 = 30 > 0, but node_mem_info is empty so no node loop runs
    # best_node_for_mem stays None, best_node_mem_freed stays 0.0
    # insufficient_mem = (0 + 0 < 30) = True
    assert result["insufficient_mem"] is True
    assert result["best_node_for_mem"] is None
```

Additional Branch 9b: Empty node_mem_info with ZERO memory target (the actual "satisfied" case):

```python
def test_empty_node_mem_info_zero_mem_target():
    """With empty node_mem_info and zero memory requirement, memory IS trivially satisfied."""
    pending = [{"job_id": "100", "cpus": "48", "mem": "0", "gpus": "0"}]
    terminatable = [
        {"job_id": "200", "cpus": "48", "mem": "0", "gpus": "0",
         "account": "shared:default@milano", "priority": "2", "nodes": ["node1"]},
    ]
    node_mem = {}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    # target_mem_needed=0, so memory_already_satisfied=True
    assert result["insufficient_mem"] is False
    assert result["jobs_for_mem"] == 0
    assert result["min_jobs_needed"] == 1  # CPU drives it
```

---

## NOT In Scope

- Testing `is_facility_paused()` (calls `get_account_limits` — live Slurm I/O)
- Testing `expand_nodelist()` (calls subprocess or hostlist library — I/O boundary)
- Testing `select_jobs_to_terminate` further (existing 7 tests cover it adequately)
- Testing log output format (loguru configuration is not a regression risk)
- Coverage reporting (`--cov` flag) — can be added as a separate slice
- `process_partition()` orchestration (calls both `calculate_minimum_jobs_needed` and `select_jobs_to_terminate` — integration layer)

---

## Status: PASS WITH WARNINGS

### Warnings (must-fix before implementation):

1. **CORRECTNESS BUG in PRD Branch 9**: "empty node_mem_info={} → memory treated as satisfied" is wrong. With any target_mem > 0, memory is INSUFFICIENT. The implementation engineer must use the corrected test above (Branch 9 + 9b) or they will write a test that fails against the actual code.

2. **Missing `node_factory` helper**: The 9 `test_calculate_minimum.py` tests each construct similar `node_mem_info` dicts. A conftest helper like `def node(free=100.0, alloc=380.0, total=480.0)` would prevent copy-paste errors and make tests more readable.

3. **`parse_tres_value` test gap**: The PRD specifies 6 cases but the actual squeue output format is `"30.0GB"` (with decimal). Without an explicit `"30.0GB"` test case, a future refactor that breaks the decimal-point path would go undetected. The test plan above includes it — ensure the implementation uses it.

### Observations (non-blocking):

- The `test_select_jobs_to_terminate.py` `__main__` block (lines 490-501) is dead code once pytest runs the file. Not harmful but could be removed for consistency.
- `pytest-mock` in requirements-dev.txt is unused in this PR. Acceptable as documented in ADR-004-B trade-offs section.
- The existing `test_select_jobs_to_terminate.py` has `print()` statements that will produce noisy output under `pytest -v`. Consider adding `capsys` or removing prints (low priority).
