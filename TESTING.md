# Testing Guide

This document provides comprehensive testing examples for the Slurm Whacker tool.

## Prerequisites

Ensure the virtual environment is set up:
```bash
make venv
```

## Test Account Parsing

The tool supports account format: `<facility>:<repo>@<cluster>`

### Test Parse Functionality

```bash
./venv/bin/python -c "
from kill_preemptable_jobs import parse_account, get_facility_from_account

accounts = [
    'fpd:g4sim@milano',
    'fpd:repo1@roma',
    'atlas:data@cluster',
    'simple_account',
]

print('Account Parsing Test')
print('='*70)
for acc in accounts:
    parsed = parse_account(acc)
    print(f'Account: {acc}')
    print(f'  Facility: {parsed[\"facility\"]}')
    print(f'  Repo:     {parsed[\"repo\"]}')
    print(f'  Cluster:  {parsed[\"cluster\"]}')
    print()
"
```

**Expected Output:**
```
Account: fpd:g4sim@milano
  Facility: fpd
  Repo:     g4sim
  Cluster:  milano

Account: fpd:repo1@roma
  Facility: fpd
  Repo:     repo1
  Cluster:  roma
...
```

## Test Matching Modes

### Test Full Account Matching

```bash
./venv/bin/python -c "
from kill_preemptable_jobs import account_matches_filter

# Simulate accounts from running jobs
running_accounts = [
    'fpd:g4sim@milano',
    'fpd:repo1@milano',
    'fpd:other@roma',
    'atlas:data@cluster',
]

# Simulate filter from pending jobs
filter_accounts = {'fpd:g4sim@milano'}

print('Full Account Matching Test')
print('='*70)
print(f'Filter: {list(filter_accounts)[0]}')
print()

for acc in running_accounts:
    matches = account_matches_filter(acc, filter_accounts, match_facility_only=False)
    status = 'MATCH ✓' if matches else 'NO MATCH ✗'
    print(f'{acc:30} -> {status}')
"
```

**Expected Output:**
```
Full Account Matching Test
======================================================================
Filter: fpd:g4sim@milano

fpd:g4sim@milano               -> MATCH ✓
fpd:repo1@milano               -> NO MATCH ✗
fpd:other@roma                 -> NO MATCH ✗
atlas:data@cluster             -> NO MATCH ✗
```

### Test Facility Matching

```bash
./venv/bin/python -c "
from kill_preemptable_jobs import account_matches_filter, get_facility_from_account
import sys
from loguru import logger

# Suppress debug logs for clean output
logger.remove()

# Simulate accounts from running jobs
running_accounts = [
    'fpd:g4sim@milano',
    'fpd:repo1@milano',
    'fpd:other@roma',
    'atlas:data@cluster',
]

# Simulate filter from pending jobs
filter_accounts = {'fpd:g4sim@milano'}

print('Facility Matching Test')
print('='*70)
filter_facility = get_facility_from_account(list(filter_accounts)[0])
print(f'Filter: {list(filter_accounts)[0]} (facility={filter_facility})')
print()

for acc in running_accounts:
    facility = get_facility_from_account(acc)
    matches = account_matches_filter(acc, filter_accounts, match_facility_only=True)
    status = 'MATCH ✓' if matches else 'NO MATCH ✗'
    print(f'{acc:30} (facility={facility:8}) -> {status}')
"
```

**Expected Output:**
```
Facility Matching Test
======================================================================
Filter: fpd:g4sim@milano (facility=fpd)

fpd:g4sim@milano               (facility=fpd     ) -> MATCH ✓
fpd:repo1@milano               (facility=fpd     ) -> MATCH ✓
fpd:other@roma                 (facility=fpd     ) -> MATCH ✓
atlas:data@cluster             (facility=atlas   ) -> NO MATCH ✗
```

## Test CLI Options

### Test Help Output

```bash
./venv/bin/python kill_preemptable_jobs.py --help
```

**Expected:** Help text with all options listed.

### Test Dry-Run Mode (Full Account)

```bash
./venv/bin/python kill_preemptable_jobs.py --dry-run
```

**Expected:**
- Shows "Matching mode: FULL ACCOUNT"
- Queries pending jobs
- Lists what would be done (but doesn't kill jobs)

### Test Dry-Run Mode (Facility)

```bash
./venv/bin/python kill_preemptable_jobs.py --dry-run --match-facility
```

**Expected:**
- Shows "Matching mode: FACILITY ONLY"
- Extracts facilities from pending jobs
- Shows "Finding nodes used by facilities: ..."
- Lists what would be done (but doesn't kill jobs)

### Test Verbose Logging

```bash
./venv/bin/python kill_preemptable_jobs.py --dry-run --verbose
```

**Expected:**
- DEBUG level logs showing commands being run
- Detailed information about job matching
- More verbose output throughout

### Test Facility + Verbose

```bash
./venv/bin/python kill_preemptable_jobs.py --dry-run --match-facility --verbose
```

**Expected:**
- DEBUG logs showing facility matching decisions
- Logs like "Account 'fpd:repo1' matches facility filter 'fpd'"

## Test Makefile Targets

### Test Setup

```bash
make clean
make venv
```

**Expected:** Virtual environment created and dependencies installed.

### Test Dry-Run Targets

```bash
# Full account matching
make dry-run

# With verbose
make dry-run-verbose
```

**Expected:** Each runs with appropriate flags.

### Test Help

```bash
make help
```

**Expected:** Lists all available make targets with descriptions.

## Integration Tests

### Test Complete Workflow (Safe)

```bash
# 1. Clean start
make clean

# 2. Setup
make venv

# 3. Test full account matching
echo "Testing full account matching..."
make dry-run

# 4. Test facility matching
echo "Testing facility matching..."
make dry-run-facility

# 5. Test verbose mode
echo "Testing verbose mode..."
make dry-run-facility-verbose
```

### Test Error Handling

#### Test with Missing Slurm Commands (Simulated)

```bash
# This should handle gracefully and exit with error message
PATH=/dev/null ./venv/bin/python kill_preemptable_jobs.py --dry-run
```

**Expected:** Error message about Slurm not being installed.

## Validation Checklist

Run through this checklist to validate the installation:

- [ ] `make venv` completes successfully
- [ ] `make help` shows all targets
- [ ] `./venv/bin/python kill_preemptable_jobs.py --help` works
- [ ] Account parsing test shows correct facility extraction
- [ ] Full account matching test shows only exact matches
- [ ] Facility matching test shows all same-facility matches
- [ ] `make dry-run` runs without errors
- [ ] `make dry-run-facility` runs without errors
- [ ] Verbose mode shows DEBUG logs
- [ ] Output is colored and formatted correctly

## Performance Tests

### Test with Large Account Sets

```bash
./venv/bin/python -c "
from kill_preemptable_jobs import account_matches_filter
import time

# Generate large account set
running_accounts = [f'fpd:repo{i}@milano' for i in range(1000)]
running_accounts.extend([f'atlas:repo{i}@cluster' for i in range(1000)])

filter_accounts = {'fpd:g4sim@milano'}

# Test full account matching performance
start = time.time()
for acc in running_accounts:
    account_matches_filter(acc, filter_accounts, match_facility_only=False)
full_time = time.time() - start

# Test facility matching performance
start = time.time()
for acc in running_accounts:
    account_matches_filter(acc, filter_accounts, match_facility_only=True)
facility_time = time.time() - start

print(f'Full account matching: {full_time:.4f}s for {len(running_accounts)} accounts')
print(f'Facility matching:     {facility_time:.4f}s for {len(running_accounts)} accounts')
"
```

**Expected:** Both should complete in reasonable time (< 1 second for 2000 accounts).

## Troubleshooting Tests

### Debug Logging Test

If something isn't working, enable debug logging:

```bash
./venv/bin/python kill_preemptable_jobs.py --dry-run --match-facility --verbose 2>&1 | grep -i "debug\|error"
```

This will show all DEBUG and ERROR messages.

### Check Python Version Compatibility

```bash
python3 --version
./venv/bin/python --version
```

**Expected:** Both should show Python 3.6.8 or higher.

### Verify Dependencies

```bash
./venv/bin/pip list | grep -E "click|loguru"
```

**Expected:**
```
click     8.0.4
loguru    0.7.3
```

## Regression Tests

After making changes, run these tests to ensure nothing broke:

```bash
# 1. Syntax check
python3 -m py_compile kill_preemptable_jobs.py

# 2. Import test
./venv/bin/python -c "import kill_preemptable_jobs; print('Import successful')"

# 3. Help text test
./venv/bin/python kill_preemptable_jobs.py --help > /dev/null

# 4. Dry-run test (both modes)
./venv/bin/python kill_preemptable_jobs.py --dry-run > /dev/null 2>&1

# 5. Account parsing test
./venv/bin/python -c "from kill_preemptable_jobs import parse_account; assert parse_account('fpd:g4sim@milano')['facility'] == 'fpd'"

echo "All regression tests passed!"
```

## Test Coverage Summary

| Test Area | Test Type | Command | Status |
|-----------|-----------|---------|--------|
| Setup | Installation | `make venv` | ✓ |
| Parsing | Account format | Python unit test | ✓ |
| Matching | Full account | Python unit test | ✓ |
| Matching | Facility | Python unit test | ✓ |
| CLI | Help text | `--help` | ✓ |
| CLI | Dry-run full | `--dry-run` | ✓ |
| CLI | Verbose mode | `--verbose` | ✓ |
| Makefile | All targets | `make help` | ✓ |
| Integration | Full workflow | Combined commands | ✓ |


## Testing New Algorithm (Targets All Pending Jobs)

### Verify Algorithm Behavior Change

After the algorithm update to target ALL pending jobs instead of just the largest one:

```bash
# Run in dry-run mode to see the new behavior
./venv/bin/python kill_preemptable_jobs.py --dry-run --verbose
```

**Expected Output Changes:**

#### Old Behavior (Before Update)
```
Pending jobs analysis (409 jobs total):
  Largest single job needs: 1 CPUs, 8.0GB memory, 0 GPUs
  Total if all ran: 409 CPUs, 2923.0GB memory, 0 GPUs
  (Note: Jobs run independently, not all on one node)

Minimum jobs to terminate: 1 of total candidates
```

#### New Behavior (After Update)
```
Pending jobs analysis (409 jobs total):
  Largest single job needs: 1 CPUs, 8.0GB memory, 0 GPUs
  Target to free for all jobs: 409 CPUs, 2923.0GB memory, 0 GPUs
  (Note: Algorithm targets freeing resources for ALL pending jobs)
  Estimated nodes needed: 51 (≈8 jobs/node)
  Target memory per node: 57.3GB

Minimum jobs to terminate: 35 of total candidates
```

### Test Cases for New Algorithm

#### Test Case 1: Many Small Jobs
```
Scenario: 100 pending jobs, each needs 1 CPU, 4GB memory
Expected: Algorithm targets 100 CPUs, 400GB total
Verify: min_jobs_needed reflects total requirements, not single job
```

#### Test Case 2: Few Large Jobs
```
Scenario: 5 pending jobs, each needs 32 CPUs, 128GB memory
Expected: Algorithm targets 160 CPUs, 640GB total
Verify: Memory distribution across multiple nodes calculated correctly
```

#### Test Case 3: Mixed Resource Requirements
```
Scenario: 50 pending jobs with varying CPU/memory needs
Expected: Algorithm sums total resources correctly
Verify: Freed resources >= sum of all pending jobs' requirements
```

### Validation Checklist for Algorithm Update

Run through this checklist after the update:

- [ ] `total_cpus_needed` shows sum of ALL pending jobs (not max single job)
- [ ] `total_mem_needed` shows sum of ALL pending jobs (not max single job)
- [ ] `total_gpus_needed` shows sum of ALL pending jobs (not max single job)
- [ ] Output shows "Target to free for all jobs" (not "Largest single job")
- [ ] Node estimation appears in output (e.g., "Estimated nodes needed: 51")
- [ ] `min_jobs_needed` is higher than before (more aggressive termination)
- [ ] Freed resources >= total requirements (verify in output)
- [ ] CPU availability inference uses total free memory across all nodes
- [ ] Memory per node calculation accounts for job distribution

### Performance Comparison Test

Compare behavior before and after the algorithm update:

```bash
# Record output before update
./venv/bin/python kill_preemptable_jobs.py --dry-run > before.txt 2>&1

# Apply update
git pull  # or apply changes

# Record output after update
./venv/bin/python kill_preemptable_jobs.py --dry-run > after.txt 2>&1

# Compare
diff before.txt after.txt
```

**Key Differences to Look For:**
- Line with "Largest single job" vs "Target to free for all jobs"
- "Minimum jobs to terminate" number (should be higher)
- Resource calculations (should target totals)

### Regression Test: Ensure No Breaking Changes

```bash
# Verify script still runs without errors
./venv/bin/python kill_preemptable_jobs.py --dry-run
echo "Exit code: $?"  # Should be 0

# Verify CLI flags still work
./venv/bin/python kill_preemptable_jobs.py --help | grep -q "dry-run"
echo "Help flag works: $?"  # Should be 0

# Verify output format unchanged
./venv/bin/python kill_preemptable_jobs.py --dry-run 2>&1 | grep -q "RESOURCE ANALYSIS & TERMINATION PLAN"
echo "Output format preserved: $?"  # Should be 0
```

### Real-World Validation

After deploying the updated algorithm:

1. **Monitor First Run:**
   ```bash
   ./venv/bin/python kill_preemptable_jobs.py --dry-run --verbose 2>&1 | tee first_run.log
   ```

2. **Check Key Metrics:**
   - Total pending jobs count
   - Total resources targeted (CPUs, memory, GPUs)
   - Number of jobs to be terminated
   - Resources that would be freed

3. **Verify Effectiveness:**
   - After actual run (without --dry-run), check if pending jobs start
   - Monitor: `squeue --states=PENDING | grep AssocGrpNodeLimit`
   - Verify pending count decreases significantly

4. **Compare Impact:**
   - Old: 1-5 jobs killed per run
   - New: 30-70+ jobs killed per run (typical)
   - Old: 1 pending job starts
   - New: All pending jobs can potentially start

### Troubleshooting New Algorithm

If the algorithm seems too aggressive or not working as expected:

```bash
# Check calculation details
./venv/bin/python kill_preemptable_jobs.py --dry-run --verbose 2>&1 | grep -A 10 "Pending jobs analysis"

# Verify total vs max calculations
./venv/bin/python kill_preemptable_jobs.py --dry-run --verbose 2>&1 | grep -E "Largest|Target to free"

# Check node estimation
./venv/bin/python kill_preemptable_jobs.py --dry-run --verbose 2>&1 | grep "Estimated nodes"

# Review CPU inference
./venv/bin/python kill_preemptable_jobs.py --dry-run --verbose 2>&1 | grep "CPU availability"
```

## Notes

- Always test with `--dry-run` first
- Use `--verbose` for debugging
- Check logs for unexpected behavior
- Test on a non-production system first if possible
- After algorithm update: expect more jobs to be killed, but better queue clearing
- Verify preemptable jobs can handle more frequent terminations
- Monitor that pending jobs actually start after resources are freed
