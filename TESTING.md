# Testing Guide

## Automated Tests (no Slurm required)

Run the full automated suite with a single command:

```bash
make test
```

Or directly:

```bash
python3 -m pytest tests/ -v
```

Tests run in under 1 second and require no Slurm installation.

### Test files

| File | What it covers |
|---|---|
| `tests/test_helpers.py` | All pure parsing/utility functions: `parse_account`, `parse_job_array_count`, `parse_tres_value`, `convert_memory_to_gb`, `sort_jobs_by_priority`, `group_jobs_by_partition`, `account_matches_filter`, `get_facility_from_account`, `format_job_scope`, `format_account_user`, `format_partition_qos` |
| `tests/test_calculate_minimum.py` | All 10 branches of `calculate_minimum_jobs_needed` — the core resource analysis engine |
| `tests/test_select_jobs_to_terminate.py` | Job selection logic including insufficient-resource guards and viable-node filtering |
| `tests/test_node_capacity_check.py` | Node capacity validation: non-preemptable + pending job must fit within node total |

### Input contract for `calculate_minimum_jobs_needed`

This function calls `parse_tres_value()` internally. Test inputs must use **string** TRES values matching what `squeue` actually returns:

```python
# CORRECT
{"job_id": "123", "cpus": "48", "mem": "30GB", "gpus": "0"}

# WRONG — parse_tres_value receives floats, returns 0.0 for memory
{"job_id": "123", "cpus": 48, "mem": 30.0, "gpus": 0}
```

### Global state

Two module-level variables are reset automatically before each test by the `autouse` fixture in `conftest.py`:
- `VERBOSITY = 0` (line 34 in `kill_preemptable_jobs.py`)
- `_nodelist_cache = {}` (line 1305)

---

## Manual / Live-Cluster Scripts

Scripts in `tests/manual/` require a running Slurm cluster. They are **not** collected by pytest.

Run them directly:

```bash
# Check account capacity against live cluster
python tests/manual/test_account_capacity.py ad:default@ampere

# Test facility pause detection
python tests/manual/test_facility_pause.py fpd:g4sim@milano

# Show pending jobs summary
python tests/manual/test_pending_summary.py

# Show node statistics
python tests/manual/test_node_stats.py sdfmilan001,sdfmilan002

# Check account limits
python tests/manual/test_account_limits.py atlas:atlas@roma

# Check account usage
python tests/manual/test_account_usage.py atlas:atlas@roma
```

---

## Setup

```bash
# Install dev dependencies (includes pytest)
pip install -r requirements-dev.txt

# Or use make
make venv
```

## Adding new tests

1. For pure functions (no Slurm I/O): add to `tests/test_helpers.py` or create a new `tests/test_<name>.py`
2. For live-cluster manual scripts: add to `tests/manual/`
3. Use the helpers from `conftest.py` to build job dicts: `pending_job()`, `running_job()`, `node()`
4. Always use **string** TRES values in job dicts: `"cpus": "48"` not `"cpus": 48`
