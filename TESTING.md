# Testing Guide

## Automated Tests

Run the full suite — no Slurm installation required:

```bash
make test
# or directly:
python3 -m pytest tests/ -v
```

147 tests, under 0.5 seconds.

### Test files

| File | What it covers |
|---|---|
| `tests/test_helpers.py` | Pure parsing functions: `parse_account`, `parse_job_array_count`, `parse_tres_value`, `parse_memory_to_gb`, `parse_gpu_count_from_tres`, `convert_memory_to_gb`, `sort_jobs_by_priority`, `group_jobs_by_partition`, `account_matches_filter`, `get_facility_from_account`, `format_job_scope`, `format_account_user`, `format_partition_qos` |
| `tests/test_calculate_minimum.py` | All 10 branches of `calculate_minimum_jobs_needed` — the core resource analysis engine |
| `tests/test_select_jobs_to_terminate.py` | Job selection: insufficient-resource guards, viable-node filtering |
| `tests/test_node_capacity_check.py` | Node capacity validation: non-preemptable + pending job must fit within node total |
| `tests/test_business_logic.py` | End-to-end preemption decisions: correct job terminated, priority ordering, GPU/CPU limits, partition isolation, facility pause, job arrays |
| `tests/test_preemption_logic.py` | `check_account_capacity`, `is_facility_paused`, `get_nodes_with_only_preemptable_jobs`, `process_exclusive_pending_jobs`, `execute_account_terminations`, `kill_job` |
| `tests/test_run_command.py` | `SlurmCommandError` on timeout/failure/missing binary, `run_once` daemon resilience |

### Test infrastructure (`tests/conftest.py`)

An `autouse` fixture resets module-level state before and after each test:
- `logging_utils.VERBOSITY = 0`
- `slurm.nodes._nodelist_cache.clear()`

Shared factory helpers: `node()`, `pending_job()`, `running_job()`

### Input contract for `calculate_minimum_jobs_needed`

This function calls `parse_tres_value()` internally. Test inputs must use **string** TRES values matching what `squeue` actually returns:

```python
# CORRECT
{"job_id": "123", "cpus": "48", "mem": "30GB", "gpus": "0"}

# WRONG — parse_tres_value receives floats, returns 0.0 for memory
{"job_id": "123", "cpus": 48, "mem": 30.0, "gpus": 0}
```

### Mocking strategy

Business logic tests mock at the Slurm I/O boundary. The two functions called at the seam are:

```python
mocker.patch("slurm.accounts.get_account_limits", return_value=...)
mocker.patch("slurm.accounts.get_account_usage", return_value=...)
```

Patch at the module where a function is **called**, not where it is **defined**:

| What you're mocking | Patch target |
|---|---|
| `subprocess.run` inside `run_command` | `slurm.commands.subprocess.run` |
| `run_command` inside `slurm/jobs.py` | `slurm.jobs.run_command` |
| `expand_nodelist` inside `slurm/jobs.py` | `slurm.jobs.expand_nodelist` |
| `get_account_limits/usage` | `slurm.accounts.get_account_limits` / `slurm.accounts.get_account_usage` |
| `kill_job` (called in orchestrator) | `kill_preemptable_jobs.kill_job` |

---

## Manual / Live-Cluster Scripts

Scripts in `tests/manual/` require a running Slurm cluster. They are **not** collected by pytest.

```bash
python tests/manual/test_account_capacity.py ad:default@ampere
python tests/manual/test_facility_pause.py fpd:g4sim@milano
python tests/manual/test_pending_summary.py
python tests/manual/test_node_stats.py sdfmilan001,sdfmilan002
python tests/manual/test_account_limits.py atlas:atlas@roma
python tests/manual/test_account_usage.py atlas:atlas@roma
```

---

## Setup

```bash
# Install dev dependencies (includes pytest and pytest-mock)
pip install -r requirements-dev.txt

# Or use make
make venv
```

---

## Adding New Tests

1. **Pure functions** (no Slurm I/O): add to `tests/test_helpers.py` or create a new `tests/test_<module>.py`
2. **Business logic** (mocked Slurm): follow the pattern in `tests/test_business_logic.py` — mock `get_account_limits` and `get_account_usage` at `slurm.accounts.*`, then call the real pipeline
3. **Live-cluster scripts**: add to `tests/manual/`
4. Use the factory helpers from `conftest.py`: `pending_job()`, `running_job()`, `node()`
5. Always use **string** TRES values in job dicts: `"cpus": "48"` not `"cpus": 48`
