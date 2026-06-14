Now I have all the information needed. Here is the architecture review.

---

## Step 0: Architecture Scope Assessment

**Core structural claim:** The test suite adds pytest infrastructure (conftest.py, requirements-dev.txt, pytest.ini, Makefile target) and two new test modules covering all pure functions in a 4600-line monolithic script, using plain dict inputs with no Slurm subprocess dependencies.

**Locked-in decisions:**
- sys.path insertion over installable package (ADR-004-A)
- requirements-dev.txt includes runtime deps (ADR-004-B)
- tests/manual/ excluded via pytest.ini norecursedirs (ADR-004-C)
- autouse fixture for global state reset
- String TRES values in test inputs (matches squeue contract)

**Implicit decisions (ADR candidates):**
- Whether to strip the per-file `sys.path.insert` from test_select_jobs_to_terminate.py (line 22-25) once conftest.py handles it -- harmless duplication but inconsistent
- Whether `convert_memory_to_gb` (line 220) is in scope (it is pure, untested, and sits between squeue output and the decision engine)
- Loguru output suppression strategy during test runs (risk register mentions it but no ADR)

**Complexity check:** Low. This is test infrastructure for a single-file script. No service boundaries, no async, no network I/O, no database. The hardest part is correctly representing the input contract for `calculate_minimum_jobs_needed`.

---

## Service Boundary Diagram

```
make test
  |
  v
pytest tests/ -v  (norecursedirs = tests/manual)
  |
  +-- conftest.py
  |     |-- sys.path.insert(0, Path(__file__).parent.parent)
  |     |-- import kill_preemptable_jobs as kjp
  |     +-- @fixture(autouse=True): kjp.VERBOSITY=0, kjp._nodelist_cache.clear()
  |
  +-- test_helpers.py
  |     |
  |     +---> parse_account(str)                    [line 265, pure]
  |     +---> parse_job_array_count(str)            [line 292, pure, internal `import re`]
  |     +---> parse_tres_value(str, bool)           [line 2340, pure]
  |     +---> sort_jobs_by_priority(List[Dict])     [line 2701, calls parse_account]
  |     +---> group_jobs_by_partition(List[Dict])   [line 3250, pure]
  |     +---> account_matches_filter(str, Set)      [line 969, calls parse_account + get_facility_from_account]
  |     +---> get_facility_from_account(str)        [line 918, calls parse_account]
  |     +---> format_job_scope(**kwargs)            [line 48, calls parse_account]
  |     +---> format_account_user(**kwargs)         [line 73, calls parse_account]
  |     +---> format_partition_qos(**kwargs)        [line 94, pure]
  |
  +-- test_calculate_minimum.py
  |     |
  |     +---> calculate_minimum_jobs_needed(        [line 2367]
  |     |       pending_jobs: List[Dict[str,str]],
  |     |       terminatable_jobs: List[Dict[str,str]],
  |     |       node_mem_info: Dict[str, Dict[str,float]]
  |     |     )
  |     |     internally calls:
  |     |       parse_tres_value -------+
  |     |       parse_job_array_count --+-- all pure
  |     |       parse_account ----------+
  |     |       debug_log  --> reads VERBOSITY (global, reset by fixture)
  |     |       defaultdict (stdlib, no global state)
  |     |
  |     +--- GLOBAL STATE DEPENDENCY:
  |           VERBOSITY (line 34) -- debug_log/verbose_log use it for output gating
  |           _nodelist_cache (line 1305) -- NOT touched by calculate_minimum_jobs_needed
  |
  +-- test_select_jobs_to_terminate.py  [existing, 7 tests, already passing]
        |
        +---> select_jobs_to_terminate(List[Dict], Dict, Optional[Dict])  [line 2960]
              internally calls: debug_log --> reads VERBOSITY
```

---

## Issues Found

### Issue 1: `test_node_capacity_check.py` missing from manual/ move list

**Severity:** Low (will cause test discovery failure if it makes live Slurm calls)

**Description:** The PRD (line 124) lists 6 files to move to `tests/manual/`: test_account_capacity.py, test_facility_pause.py, test_node_stats.py, test_account_limits.py, test_account_usage.py, test_pending_summary.py. However, `tests/test_node_capacity_check.py` also exists on disk and is not mentioned anywhere in the PRD. If it makes subprocess calls to Slurm, it will break `pytest tests/` on a non-cluster machine.

**Recommendation:** Audit `test_node_capacity_check.py` and either add it to the manual/ move list or confirm it's safe for automated runs.

---

### Issue 2: `convert_memory_to_gb` (line 220) omitted from test plan

**Severity:** Medium (coverage gap on a parser feeding the decision engine)

**Description:** `convert_memory_to_gb` is a pure function that normalises raw squeue memory strings ("30G", "9000M", "16000", "N/A") into the "30.0GB" format that `parse_tres_value` then consumes. It has 5 branches and an exception handler. It is NOT listed in test_helpers.py's function coverage table. A bug here would silently produce wrong TRES strings that `parse_tres_value` would then misparse.

**Recommendation:** Add `convert_memory_to_gb` to Slice 2 / test_helpers.py coverage table. It is fully pure (no globals, no I/O). Suggested cases: "30G" with num_cores=1, "9000M" with num_cores=2, "16000" plain number, "N/A", "K" suffix, empty string, invalid string.

---

### Issue 3: Redundant sys.path.insert in existing test file

**Severity:** Informational (no functional impact)

**Description:** `test_select_jobs_to_terminate.py` lines 22-25 already has `sys.path.insert(0, str(Path(__file__).parent.parent))`. Once conftest.py handles this, the per-file insert is redundant. The PRD says "no changes needed beyond conftest global-state fix" for this file.

**Recommendation:** Either (a) remove the per-file sys.path in a follow-on cleanup, or (b) document that duplicated sys.path inserts are harmless and will be cleaned up with #002 module-split. Not blocking.

---

### Issue 4: Loguru stderr noise during pytest has no concrete mitigation

**Severity:** Low (noisy but correct)

**Description:** Risk register (line 314) notes "loguru logger emits to stderr during tests" and suggests `logger.disable("")` in conftest.py. However, the conftest design (line 175-185) does not include this suppression. Because `calculate_minimum_jobs_needed` calls `debug_log` extensively and `VERBOSITY` is reset to 0 (so `debug_log` at verbosity>=2 is gated), the actual noise is minimal. But if any test temporarily sets VERBOSITY=2 to exercise a branch, loguru will emit to stderr intermingled with pytest output.

**Recommendation:** Add `logger.disable("kill_preemptable_jobs")` to the autouse fixture (or to conftest.py module-level). Re-enable in tests that specifically want to assert on log output. This is a "nice to have" not a blocker.

---

### Issue 5: `calculate_minimum_jobs_needed` Branch 9 test assumption needs verification

**Severity:** Medium (incorrect test assertion risk)

**Description:** PRD Branch 9 (line 294): "empty node_mem_info={} -> memory treated as already satisfied". Looking at the actual code (line 2458-2467):

```python
max_free_mem = (
    max(node_mem_info[n]["free_mem_gb"] for n in node_mem_info)
    if node_mem_info
    else 0.0
)
mem_needed_from_jobs = target_mem_needed - max_free_mem
memory_already_satisfied = (
    (max_free_mem >= target_mem_needed) if target_mem_needed > 0 else True
)
```

When `node_mem_info={}`, `max_free_mem=0.0`. If `target_mem_needed > 0`, then `memory_already_satisfied = (0.0 >= target_mem_needed)` which is **False** (memory is NOT treated as satisfied). The PRD's assertion "memory treated as already satisfied" is only correct if `target_mem_needed=0` (i.e., pending jobs request no memory). If a pending job requests memory and node_mem_info is empty, the function will set `insufficient_mem=True` (line 2672-2676) because `best_node_mem_freed=0.0 + max_free_mem=0.0 < target_mem_needed`.

**Recommendation:** The Branch 9 test must carefully pair `node_mem_info={}` with EITHER (a) pending jobs requesting 0 memory (then memory_already_satisfied=True) OR (b) pending jobs requesting memory (then insufficient_mem=True). The PRD's one-liner description is ambiguous. Clarify the expected behavior and split into two sub-cases if needed.

---

### Issue 6: `format_job_scope`, `format_account_user` use keyword-only arguments

**Severity:** Informational (test authoring guidance)

**Description:** Both `format_job_scope` (line 48) and `format_account_user` (line 73) use `*` to enforce keyword-only arguments: `format_job_scope(*, account, user, partition, qos)`. Test cases must use keyword syntax. The PRD doesn't call this out and someone writing tests from the PRD alone might write positional calls that fail.

**Recommendation:** Add a note to the test_helpers.py module design that these functions require keyword-only arguments in test calls. Example: `format_job_scope(account="fpd:g4sim@milano", user="ytl", partition="milano", qos="normal")`.

---

## Decisions Required

### Decision 1: Include `convert_memory_to_gb` in Slice 2?

**Context:** Pure function (line 220) that normalises squeue memory strings before they reach `parse_tres_value`. Has 5 branches + exception handler. Currently omitted from test plan.

**Options:**
- A) Add to Slice 2 (7 test cases, ~30 min effort)
- B) Defer to a follow-on Slice 5 alongside #001 functions
- C) Out of scope (it's in the I/O parsing layer, not the decision engine)

**Recommendation:** Option A. It is trivially testable, fully pure, and forms the first link in the data pipeline that feeds the decision engine. A bug here is invisible until production.

---

### Decision 2: Handle `test_node_capacity_check.py`

**Context:** File exists in tests/ but is not mentioned in the PRD. Unknown whether it makes live Slurm calls.

**Options:**
- A) Audit and add to manual/ move list
- B) Assume it's a manual script and add to the list now

**Recommendation:** Option A. Takes 2 minutes to read the file header and determine.

---

## ADRs

### ADR-004-D: Loguru suppression during automated tests

**Status:** Proposed

**Context:** `calculate_minimum_jobs_needed` and `select_jobs_to_terminate` call `debug_log`/`verbose_log` which emit to stderr via loguru when VERBOSITY is non-zero. During pytest runs, this output intermingles with pytest's own capture/reporting.

**Decision:** Add `logger.disable("kill_preemptable_jobs")` to the autouse fixture in conftest.py. Tests that need to assert on log output can call `logger.enable("kill_preemptable_jobs")` within their scope.

**Consequences:** Clean pytest output by default. Log-assertion tests opt-in explicitly. No production behavior change.

---

## Did round-1 findings get addressed?

| # | Round-1 Finding | Addressed? | Where |
|---|---|---|---|
| 1 | Global state risk -- autouse fixture needed | YES | FR-4, conftest.py design (lines 173-185), AC-2 |
| 2 | sys.path must use Path not bare dot | YES | FR-5, ADR-004-A |
| 3 | requirements-dev.txt must include -r requirements.txt | YES | FR-6, ADR-004-B |
| 4 | pytest-mock not needed for round 1 | YES | Trade-offs section: "Include in requirements-dev.txt, do not import in any test this PR ships" |
| 5 | calculate_minimum_jobs_needed testable with string TRES dicts | YES | NFR-3, TRES value contract section (lines 187-197) |
| 6 | parse_tres_value tests missing from original plan | YES | FR-8, test_helpers.py line 103: "parse_tres_value -> tests: 6 cases (mem/cpu, N/A, "")" |

**All 6 findings fully addressed.**

---

## NOT In Scope

- I/O functions (get_account_limits, get_account_usage, run_command, expand_nodelist) -- require subprocess mocking or live cluster
- End-to-end integration tests
- run_once() / main() orchestration
- Module split (#002) -- this test suite is explicitly interim
- SlurmCommandError tests (#003) -- deferred pending that PR
- Coverage tooling (pytest-cov configuration) -- not mentioned and not needed for the stated goal
- CI/CD pipeline integration (GitHub Actions / GitLab CI)

---

## Status: PASS WITH WARNINGS

The PRD is thorough, well-structured, and addresses all round-1 findings. The three warnings that prevent a clean PASS:

1. **`test_node_capacity_check.py` not accounted for** -- potential test discovery failure on non-cluster machines (Issue 1)
2. **`convert_memory_to_gb` omitted** -- a pure parser in the critical data path with no planned coverage (Issue 2)
3. **Branch 9 test assumption is likely wrong** -- "empty node_mem_info treated as memory satisfied" contradicts the code when pending jobs request memory (Issue 5)

None of these are structural blockers. Fix the Branch 9 description, audit the missing test file, and decide on `convert_memory_to_gb` scope, then this is ready for implementation.
