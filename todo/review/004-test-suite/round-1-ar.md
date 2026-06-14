Review written to `/sdf/home/y/ytl/k8s/slurm/slurm-whacker/todo/review/004-test-suite/round-1-ar.md`.

**Status: PASS WITH WARNINGS**

Key findings:

1. **Global state risk (VERBOSITY, _nodelist_cache)** -- must add an autouse fixture in conftest.py to reset between tests, otherwise test ordering will cause flakiness.

2. **sys.path.insert is correct interim choice** -- but use `Path(__file__).parent.parent` not bare `'.'`. Will be replaced by #002 module-split.

3. **requirements-dev.txt must include `-r requirements.txt`** -- click and loguru are required just to import the module. Tests fail at import without them.

4. **pytest-mock is not needed for round 1** -- all proposed tests work with pure dict inputs. Include in dev deps for future use, do not import.

5. **`calculate_minimum_jobs_needed` is testable with dicts** -- but tests must pass string TRES values (e.g., `"30GB"` not `30.0`) because the function calls `parse_tres_value` internally. This is the correct contract.

6. **Missing from plan: `parse_tres_value` tests** -- this parser has edge cases (`"N/A"`, `""`, `"30GB"`, `"0"`) and should be covered in test_helpers.py.

3 ADRs drafted inline covering: sys.path interim approach, dev requirements separation, and global state reset fixture.
