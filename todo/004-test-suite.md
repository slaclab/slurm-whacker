# TODO #004 — Automated Test Suite (pytest)

> **Priority:** 🟠 P1 — High
> **Status:** ✅ Complete
> **Branch:** main
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** 2026-06-14

---

## Problem & Goal

**Problem:** The only automated tests today are 7 tests for `select_jobs_to_terminate`. The tool's decision engine — which determines whether real Slurm jobs get killed — has zero test coverage on its most critical paths. Two bugs have already been fixed in `calculate_minimum_jobs_needed` (see git log). There is no `pytest` runner, no `make test` target, and several files in `tests/` fail to import due to stale references from a prior refactor.

**Goal:** A runnable `make test` that covers all pure-function logic with no live-cluster dependency, catches regressions before they reach production, and gives future contributors a clear pattern to follow.

**Success metric:** `make test` passes cleanly on a machine without Slurm installed. Coverage of all pure functions listed below reaches 100% branch coverage.

**Out of scope:**
- Testing Slurm I/O functions (`get_account_limits`, `get_account_usage`, `run_command`, etc.) — requires live cluster or heavy subprocess mocking.
- End-to-end integration tests against a real Slurm scheduler.
- `run_once()` / `main()` orchestration layer.

**Constraints:**
- Python 3.9 (existing venv). No new runtime dependencies — only dev dependencies.
- Must not require Slurm binaries to be installed.
- Two global state variables (`VERBOSITY = 0` at line 34, `_nodelist_cache: Dict` at line 1305) must be reset between tests or tests will be order-dependent and flaky.

---

## User Stories

1. As a contributor, I want `make test` to run all automated tests so I can verify my change didn't break anything before committing.
2. As a contributor, I want a failing test when I introduce a parsing regression so the bug is caught before it reaches the scheduler.
3. As a maintainer, I want `calculate_minimum_jobs_needed` branches covered by tests so I can safely refactor it.
4. As a new contributor, I want `tests/manual/` clearly separated from `pytest tests/` so I don't accidentally run live-cluster scripts locally.
5. As a contributor, I want `conftest.py` to reset global state automatically so tests don't interfere with each other.

---

## Functional Requirements

**FR-1:** `pytest tests/` discovers and runs all automated tests with zero failures on a machine without Slurm installed.

**FR-2:** `make test` in the Makefile invokes `pytest tests/ -v` (excluding `tests/manual/`).

**FR-3:** All pure functions in the table below have ≥1 test per documented edge case.

**FR-4:** `conftest.py` provides an autouse fixture that resets `VERBOSITY` to 0 and clears `_nodelist_cache` before each test.

**FR-5:** `conftest.py` uses `Path(__file__).parent.parent` for sys.path insertion (not bare `'.'`).

**FR-6:** `requirements-dev.txt` includes `-r requirements.txt` so that `click` and `loguru` (required to import the module) are pulled in alongside `pytest`.

**FR-7:** All existing files in `tests/` that reference dead imports (`display_pending_jobs_table`, `account_matches_filter(..., match_facility_only=...)`, `setup_logger(verbose=True)`) are fixed or moved to `tests/manual/`.

**FR-8:** `parse_tres_value` edge cases are covered in `test_helpers.py` (surfaced by arch review — it is called 15+ times in the decision engine).

---

## Non-Functional Requirements

**NFR-1:** Full test suite runs in under 10 seconds (no subprocess calls, no sleep).

**NFR-2:** Each test is independently runnable — no shared mutable state between tests.

**NFR-3:** Test inputs use plain Python dicts matching the exact contract of each function (string TRES values like `"30GB"`, not floats — `calculate_minimum_jobs_needed` calls `parse_tres_value` internally).

---

## Acceptance Criteria

**AC-1:** Given a clean checkout with `make venv`, when `make test` is run, then exit code is 0 and all tests are reported as passed.

**AC-2:** Given VERBOSITY is set to 2 by a previous test, when the next test runs, then VERBOSITY is 0 (reset by autouse fixture).

**AC-3:** Given `parse_job_array_count("12345_[1-10:2]")` is called, then it returns 5.

**AC-4:** Given `calculate_minimum_jobs_needed` is called with a pending job needing 200GB but no single node can provide it, then `insufficient_mem=True` is returned.

**AC-5:** Given `calculate_minimum_jobs_needed` is called with memory already available as free space, then `min_jobs_needed` reflects only CPU/GPU requirements (no memory jobs needed).

**AC-6:** Given `account_matches_filter("fpd:default@milano", {"fpd:g4sim@milano"})` is called, then it returns `False` (default repo exclusion).

**AC-7:** Given `pytest tests/manual/` is run, then pytest skips or ignores those files (they live outside the automated suite).

---

## Module Design

```
Module: conftest.py
  Responsibility: sys.path setup, global state reset fixture, shared job dict builders
  Interface: autouse fixture resets VERBOSITY + _nodelist_cache; job_factory() helper
  Status: New
  Testable in isolation: N/A (pytest infrastructure)

Module: tests/test_helpers.py
  Responsibility: Cover all pure parsing/utility functions
  Interface: parametrized pytest functions, no fixtures needed beyond conftest autouse
  Status: New
  Testable in isolation: Yes — zero I/O, zero mocking
  Functions covered: parse_account, parse_job_array_count, parse_tres_value,
                     sort_jobs_by_priority, group_jobs_by_partition,
                     account_matches_filter, get_facility_from_account,
                     format_job_scope, format_account_user, format_partition_qos
                     [+ parse_memory_to_gb, parse_gpu_count_from_tres once #001 lands]

Module: tests/test_calculate_minimum.py
  Responsibility: Cover all branches of calculate_minimum_jobs_needed
  Interface: parametrized pytest functions, plain dict inputs
  Status: New
  Testable in isolation: Yes — pure computation, calls parse_* internally (no I/O)
  Note: inputs must use string TRES values ("30GB", "48", "2") not floats

Module: tests/test_select_jobs_to_terminate.py
  Responsibility: Existing 7 tests (already passing)
  Status: Existing — no changes needed beyond conftest global-state fix

Module: tests/manual/
  Responsibility: Live-cluster diagnostic scripts (not part of pytest run)
  Status: Move from tests/ (rename directory, no content changes)
  Contains: test_account_capacity.py, test_facility_pause.py, test_node_stats.py,
            test_account_limits.py, test_account_usage.py, test_pending_summary.py
```

---

## System Design

### Component diagram

```
make test
    │
    ▼
pytest tests/   (excludes tests/manual/)
    │
    ├── conftest.py
    │     ├── sys.path: Path(__file__).parent.parent
    │     └── autouse fixture: reset VERBOSITY=0, _nodelist_cache.clear()
    │
    ├── test_helpers.py ──────────────────────────────────────────────────┐
    │     imports kill_preemptable_jobs (pure functions only)             │
    │     parse_account            → tests: 5 cases                      │
    │     parse_job_array_count    → tests: 7 cases (range/step/list)    │
    │     parse_tres_value         → tests: 6 cases (mem/cpu, N/A, "")   │
    │     sort_jobs_by_priority    → tests: 3 cases (priority, tie-break) │
    │     group_jobs_by_partition  → tests: 2 cases                      │
    │     account_matches_filter   → tests: 4 cases (default exclusion)  │
    │     get_facility_from_account → tests: 2 cases                     │
    │     format_job_scope         → tests: 3 cases (missing fields)     │
    │     format_account_user      → tests: 2 cases                      │
    │     format_partition_qos     → tests: 2 cases                      │
    │                                                                     │
    ├── test_calculate_minimum.py ────────────────────────────────────────┤
    │     imports kill_preemptable_jobs (calculate_minimum_jobs_needed)  │
    │     Branch 1: memory already satisfied (free mem ≥ target)         │
    │     Branch 2: memory needs killing (free mem < target, node viable) │
    │     Branch 3: node too small → insufficient_mem=True               │
    │     Branch 4: CPU bottleneck only (no memory constraint)            │
    │     Branch 5: GPU bottleneck only                                   │
    │     Branch 6: memory jobs alone satisfy CPU+GPU (shortcut)          │
    │     Branch 7: job array multiplies resource requirements            │
    │     Branch 8: no terminatable jobs → all requirements unmet         │
    │     Branch 9: empty node_mem_info → memory treated as satisfied     │
    │                                                                     │
    └── test_select_jobs_to_terminate.py ─────────────────────────────────┘
          (existing 7 tests — unchanged)
```

### Global state reset fixture (conftest.py)

```python
import kill_preemptable_jobs as kjp

@pytest.fixture(autouse=True)
def reset_global_state():
    kjp.VERBOSITY = 0
    kjp._nodelist_cache.clear()
    yield
    kjp.VERBOSITY = 0
    kjp._nodelist_cache.clear()
```

### TRES value contract

`calculate_minimum_jobs_needed` calls `parse_tres_value()` internally. Test inputs must match what the function actually receives from `squeue` — **string values, not floats**:

```python
# CORRECT — matches squeue output format
pending_job = {"job_id": "123", "cpus": "48", "mem": "30GB", "gpus": "0"}

# WRONG — would cause parse_tres_value to return 0.0 for memory
pending_job = {"job_id": "123", "cpus": 48, "mem": 30.0, "gpus": 0}
```

---

## ADRs

### ADR-004-A: sys.path over installable package

**Status:** Accepted

**Context:** `kill_preemptable_jobs.py` is a single script, not an installed package. Tests need to import it. Options are (a) `sys.path.insert` in conftest.py, (b) `pip install -e .` with a `pyproject.toml`, or (c) `PYTHONPATH` env var.

**Decision:** Use `sys.path.insert(0, str(Path(__file__).parent.parent))` in `conftest.py`. It is the lowest-friction approach for a single-file script and will be replaced by a proper package import once TODO #002 (module split) lands.

**Consequences:** Works immediately with no new files. Must use `Path(__file__).parent.parent` — not bare `'.'` — to be robust when pytest is invoked from a non-root directory.

---

### ADR-004-B: requirements-dev.txt includes -r requirements.txt

**Status:** Accepted

**Context:** Dev deps (pytest) must not pollute the production requirements. But `click` and `loguru` are imported at module level — tests fail at `import kill_preemptable_jobs` without them.

**Decision:** Create `requirements-dev.txt` containing `-r requirements.txt` followed by `pytest>=7.0` and `pytest-mock>=3.0`. Installing dev deps pulls in runtime deps automatically.

**Consequences:** One install command (`pip install -r requirements-dev.txt`) sets up everything. `make test` target uses the venv python with dev deps installed.

---

### ADR-004-C: tests/manual/ excluded from pytest autodiscovery

**Status:** Accepted

**Context:** Existing scripts in `tests/` make live Slurm calls. Running them under pytest would fail on any machine without cluster access.

**Decision:** Move live-cluster scripts to `tests/manual/`. pytest's default autodiscovery only collects `test_*.py` files — `tests/manual/` files will be collected if they match `test_*.py` naming. Add `pytest.ini` or `pyproject.toml` section with `testpaths = tests` and `norecursedirs = tests/manual` to explicitly exclude.

**Consequences:** `pytest tests/` is safe anywhere. `pytest tests/manual/test_account_capacity.py` still works for manual cluster diagnosis.

---

## Trade-offs

```
Choice: Cover pure functions only (vs. mock Slurm I/O layer)
  + Tests run anywhere — no Slurm, no subprocess, no network
  + Tests are fast (< 10s), stable, and deterministic
  + Covers the highest-value logic (the decision engine bugs have all been in pure functions)
  - squeue/sacctmgr parsing code remains untested until #001+#002 make it isolatable
  Decision: Pure functions only for this PR. I/O layer testing deferred to after module split.

Choice: autouse fixture vs. test-by-test setup/teardown
  + autouse guarantees every test runs in clean state — no test can poison another
  + No per-test boilerplate
  - Slightly slower (fixture runs for every test, including tests that don't touch global state)
  Decision: autouse. The correctness guarantee is worth the negligible overhead.

Choice: pytest-mock in dev deps vs. excluded
  + Available for future tests that need to mock subprocess
  - Adds a dependency nobody is using yet
  Decision: Include in requirements-dev.txt, do not import in any test this PR ships.
```

---

## Delivery Slices

```
Slice 1 (½ day): Infrastructure
  - requirements-dev.txt with pytest + pytest-mock + -r requirements.txt
  - conftest.py with sys.path fix + autouse global-state reset fixture
  - pytest.ini with testpaths + norecursedirs
  - make test target in Makefile
  - tests/manual/ directory created, live-cluster scripts moved
  - Verify: make test passes (only existing select_jobs tests run)

Slice 2 (1 day): test_helpers.py
  - parse_account: 5 cases
  - parse_job_array_count: 7 cases (range, step, list, combo, empty, single, no-array)
  - parse_tres_value: 6 cases (cpu count, memory GB, N/A, empty string, 0, float string)
  - sort_jobs_by_priority: 3 cases (ordering, tie-break on default repo)
  - group_jobs_by_partition: 2 cases (single partition, multi partition)
  - account_matches_filter: 4 cases (match, no-match, default exclusion, empty filter set)
  - get_facility_from_account: 2 cases
  - format_job_scope / format_account_user / format_partition_qos: 3+2+2 cases (including None inputs)
  - Verify: make test passes, all new tests green

Slice 3 (1 day): test_calculate_minimum.py
  - Branch 1: memory already satisfied — assert min_jobs_needed driven by CPU/GPU only
  - Branch 2: memory needs killing on best node — assert correct mem_job_ids set
  - Branch 3: node too small → insufficient_mem=True, returns max possible
  - Branch 4: CPU bottleneck only (target_mem_needed=0) — assert jobs_for_mem=0
  - Branch 5: GPU bottleneck only — assert jobs_for_gpu drives min_jobs_needed
  - Branch 6: memory jobs alone cover CPU+GPU — assert no extra jobs added
  - Branch 7: job array [1-10] → resources multiplied by 10
  - Branch 8: no terminatable jobs → all insufficient flags True
  - Branch 9: empty node_mem_info={} → memory treated as already satisfied
  - Verify: make test passes, all tests green

Slice 4 (½ day): Fix stale imports + docs
  - Fix setup_logger(verbose=True) → setup_logger(verbosity=1) in all test files
  - Remove dead display_pending_jobs_table import from test_pending_summary.py
  - Update TESTING.md to reflect new structure (make test, tests/manual/)
  - Final: make test clean, TESTING.md accurate
```

---

## Risk Register

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Global state not fully reset causes flaky ordering | Medium | High | autouse fixture clears both VERBOSITY and _nodelist_cache before and after each test |
| `calculate_minimum_jobs_needed` input contract mismatch (floats vs strings) | High | Medium | Document in conftest.py and in test file docstring; arch review flagged this explicitly |
| #001 (helper extraction) adds new functions before #004 ships | Medium | Low | test_helpers.py stubs for parse_memory_to_gb / parse_gpu_count_from_tres can be added as a Slice 5 follow-on |
| pytest autodiscovery picks up tests/manual/ | Low | Medium | pytest.ini norecursedirs guards against this |
| loguru logger emits to stderr during tests (noisy output) | Low | Low | conftest.py can suppress with `logger.disable("")` or redirect to /dev/null |

---

## Implementation Checklist

- [ ] `requirements-dev.txt` created with `-r requirements.txt`, `pytest>=7.0`, `pytest-mock>=3.0`
- [ ] `pytest.ini` created with `testpaths = tests` and `norecursedirs = tests/manual`
- [ ] `make test` target added to Makefile (`$(VENV_PYTHON) -m pytest tests/ -v`)
- [ ] `tests/manual/` directory created, all 6 live-cluster scripts moved
- [ ] `conftest.py` created: sys.path + autouse global-state reset
- [ ] Stale imports fixed in test files (`display_pending_jobs_table`, `match_facility_only`, `setup_logger` signature)
- [ ] `tests/test_helpers.py` written — all functions + edge cases from Slice 2
- [ ] `tests/test_calculate_minimum.py` written — all 9 branches from Slice 3
- [ ] `TESTING.md` updated to reflect new structure
- [ ] `make test` runs clean with exit code 0

---

## Problems & Solutions

*(Add entries as encountered during implementation.)*

---

## Open Questions

*(None — all resolved by exploration and arch review.)*

---

## Relationship to Other Tasks

- **#001 (helper-extraction):** Once `parse_memory_to_gb` and `parse_gpu_count_from_tres` are extracted, add them to `test_helpers.py` as a follow-on (Slice 5). This PR should not wait for #001.
- **#002 (module-split):** `conftest.py` sys.path approach is explicitly interim — replaced by package imports when #002 lands.
- **#003 (slurm-command-error):** If `SlurmCommandError` lands before this PR, add 3 tests for `run_command` failure paths to `test_helpers.py` (mock subprocess.run raising TimeoutExpired, CalledProcessError, FileNotFoundError).
