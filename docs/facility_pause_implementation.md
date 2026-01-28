# Facility Pause Implementation Summary

## Overview

This document summarizes the code changes made to detect and skip processing of jobs from paused facilities. When a facility overruns external resource limits, we set `GrpNodes=0` on the parent account `<facility>:_regular_@<partition>` to pause the queue. The slurm-whacker script now detects this condition and skips those jobs.

## Code Changes

### 1. New Function: `is_facility_paused()` 

**Location**: `kill_preemptable_jobs.py` lines ~857-900

**Purpose**: Check if a facility is paused by examining parent account's GrpNodes value

**Signature**:
```python
def is_facility_paused(account: str) -> tuple[bool, Optional[str]]:
```

**Logic**:
1. Parse account to extract facility and cluster/partition
2. Construct parent account: `<facility>:_regular_@<partition>`
3. Query parent account limits using `get_account_limits()`
4. Check if `grp_nodes == 0` (pause indicator)
5. Return tuple: (is_paused: bool, reason: Optional[str])

**Example**:
```python
# Input: "fpd:g4sim@milano"
# Parent account: "fpd:_regular_@milano"
# If parent has GrpNodes=0, returns:
(True, "Facility 'fpd' is paused (parent account 'fpd:_regular_@milano' has GrpNodes=0)")

# If parent has GrpNodes>0 or not set, returns:
(False, None)
```

### 2. Modified Function: `get_facility_from_account()`

**Location**: `kill_preemptable_jobs.py` lines ~851-856

**Change**: Added type safety guard for facility extraction

**Before**:
```python
def get_facility_from_account(account: str) -> str:
    parsed = parse_account(account)
    return parsed["facility"]
```

**After**:
```python
def get_facility_from_account(account: str) -> str:
    parsed = parse_account(account)
    facility = parsed["facility"]
    # Facility should never be None in practice, but handle for type safety
    return facility if facility else account
```

**Reason**: Satisfy type checker since `parse_account()` returns `Dict[str, Optional[str]]`

### 3. Modified Function: `filter_pending_jobs_by_account_capacity()`

**Location**: `kill_preemptable_jobs.py` lines ~3404-3620

**Major Changes**: Integrated facility pause detection before capacity checks

#### Added Variables

```python
# Track paused facilities (cached to avoid redundant checks)
paused_facilities = {}  # {facility: (is_paused, reason)}

# List of jobs from paused facilities
jobs_in_paused_facilities = []
```

#### Modified Processing Loop

**Before**: Directly checked account capacity for each account

**After**: First checks facility pause status, then capacity

```python
# First pass: check if facilities are paused, then check capacity
for account, jobs in pending_jobs_by_account.items():
    # Check if the facility is paused (GrpNodes=0 on parent account)
    facility = get_facility_from_account(account)
    
    # Check facility pause status (cached per facility)
    if facility not in paused_facilities:
        is_paused, pause_reason = is_facility_paused(account)
        paused_facilities[facility] = (is_paused, pause_reason)
    
    is_paused, pause_reason = paused_facilities[facility]
    
    if is_paused:
        # Skip all jobs from paused facilities
        logger.info(f"Skipping account {account}: {pause_reason}")
        for job in jobs:
            jobs_in_paused_facilities.append(job)
            # Create a special capacity check result for paused facilities
            job_capacity_checks[job["job_id"]] = {
                "has_capacity": False,
                "limits": None,
                "usage": None,
                "available": {},
                "required": {},
                "blocking_resources": ["facility_paused"],
                "reason": pause_reason,
            }
        continue
    
    # Facility not paused - proceed with normal capacity check
    # ... (existing code)
```

**Key Features**:
- **Caching**: Facility pause status cached per facility (not per account)
- **Early skip**: Paused jobs skip all capacity checks
- **Special marker**: Jobs marked with `blocking_resources: ["facility_paused"]`
- **Logging**: Info log for each skipped account

#### Modified Job Collection for Table

**Before**: 
```python
all_pending_jobs = []
for account, jobs in pending_jobs_by_account.items():
    all_pending_jobs.extend(jobs)
```

**After**:
```python
# Collect all jobs from all three categories (avoiding duplicates)
all_pending_jobs = []
all_pending_jobs.extend(jobs_at_limit)
all_pending_jobs.extend(jobs_in_paused_facilities)
for jobs in jobs_with_capacity_by_account.values():
    all_pending_jobs.extend(jobs)
```

**Reason**: Jobs are now split into three mutually exclusive lists

#### Modified Table Display

**Added**: Special status for paused jobs

```python
if capacity_check["has_capacity"]:
    status = "✓ OK"
    blocked_by = "-"
elif "facility_paused" in capacity_check["blocking_resources"]:
    status = "✗ PAUSED"
    blocked_by = "facility paused"
else:
    status = "✗ AT LIMIT"
    blocked_by = ", ".join(capacity_check["blocking_resources"])
```

#### Modified Summary Statistics

**Added**: Calculation for paused jobs

```python
total_jobs_paused = sum(parse_job_array_count(job['job_id']) for job in jobs_in_paused_facilities)
```

**Modified**: Log line to include pause count

```python
# Before:
logger.info(f"pending_jobs total_found={...} accounts={...} with_capacity={...} at_limit={...} ...")

# After:
logger.info(f"pending_jobs total_found={...} accounts={...} with_capacity={...} at_limit={...} paused={total_jobs_paused} ...")
```

**Added**: Verbose log for paused jobs

```python
if jobs_in_paused_facilities:
    num_paused_facilities = len([f for f, (paused, _) in paused_facilities.items() if paused])
    verbose_log(f"jobs_in_paused_facilities count={total_jobs_paused} facilities={num_paused_facilities} reason=facility_overrun_external_limits")
```

**Modified**: Account counting to include all categories

```python
# Count unique accounts across all categories
all_accounts = set()
all_accounts.update(jobs_with_capacity_by_account.keys())
all_accounts.update(job["account"] for job in jobs_at_limit)
all_accounts.update(job["account"] for job in jobs_in_paused_facilities)
```

## New Files

### 1. Test Script: `tests/test_facility_pause.py`

**Purpose**: Test facility pause detection for specific accounts

**Usage**:
```bash
python3 tests/test_facility_pause.py fpd:g4sim@milano
```

**Features**:
- Shows account structure (facility, repo, cluster)
- Displays parent account name
- Shows parent account limits
- Reports pause status
- Provides interpretation and recommendations
- Can test multiple accounts at once

### 2. Documentation: `docs/facility_pause.md`

**Contents**:
- Overview of account hierarchy
- How pause detection works
- Job categorization
- Logging and reporting
- Instructions for pausing/unpausing facilities
- Testing procedures
- Troubleshooting guide
- Use cases and examples

### 3. Implementation Summary: `docs/facility_pause_implementation.md`

**Contents**: This file - technical summary of code changes

## Job Flow Changes

### Before Changes

```
Pending Jobs
    ↓
Check Account Capacity
    ↓
├─→ Has Capacity → Process
└─→ At Limit → Skip
```

### After Changes

```
Pending Jobs
    ↓
Check Facility Pause Status (cached per facility)
    ↓
├─→ Paused → Skip (jobs_in_paused_facilities)
│
└─→ Active → Check Account Capacity
              ↓
              ├─→ Has Capacity → Process (jobs_with_capacity_by_account)
              └─→ At Limit → Skip (jobs_at_limit)
```

## Performance Considerations

### Caching Strategy

The facility pause status is cached per facility, not per account:

**Example**: If facility `fpd` has 10 child accounts with pending jobs:
- **Without caching**: 10 calls to `get_account_limits()` for parent account
- **With caching**: 1 call to `get_account_limits()` for parent account

**Implementation**:
```python
if facility not in paused_facilities:
    is_paused, pause_reason = is_facility_paused(account)
    paused_facilities[facility] = (is_paused, pause_reason)
```

### Additional Overhead

- **One additional sacctmgr call per unique facility** with pending jobs
- Early exit for paused facilities saves capacity check overhead
- Net impact: Negligible to positive (especially when facilities are paused)

## Testing Checklist

- [ ] Test with paused facility (GrpNodes=0)
- [ ] Test with active facility (GrpNodes>0)
- [ ] Test with multiple accounts from same paused facility
- [ ] Test with mix of paused and active facilities
- [ ] Verify caching works (only 1 call per facility)
- [ ] Check log output includes pause statistics
- [ ] Verify table shows "✗ PAUSED" status
- [ ] Test with parent account that doesn't exist
- [ ] Test dry-run mode with paused facilities
- [ ] Test actual run mode (no jobs should be killed for paused facilities)

## Backward Compatibility

### No Breaking Changes

- Existing functionality unchanged when no facilities are paused
- If parent accounts don't exist, assumes not paused (safe default)
- Log format extended but not changed (added `paused=N` field)
- Table format extended with new status type

### Safe Defaults

- Parent account not found → Not paused (continue normal processing)
- GrpNodes not set → Not paused (continue normal processing)
- Only GrpNodes=0 triggers pause detection

## Example Output

### Normal Operation (No Paused Facilities)

```
INFO: pending_jobs total_found=150 accounts=45 with_capacity=80 at_limit=70 paused=0 facilities=15 users=42 cpus=1200 mem_gb=2400.0 gpus=8
```

### With Paused Facilities

```
INFO: Skipping account fpd:g4sim@milano: Facility 'fpd' is paused (parent account 'fpd:_regular_@milano' has GrpNodes=0)
INFO: Skipping account fpd:default@milano: Facility 'fpd' is paused (parent account 'fpd:_regular_@milano' has GrpNodes=0)
INFO: Skipping account fpd:analysis@milano: Facility 'fpd' is paused (parent account 'fpd:_regular_@milano' has GrpNodes=0)
...
INFO: pending_jobs total_found=150 accounts=45 with_capacity=80 at_limit=50 paused=20 facilities=15 users=42 cpus=1200 mem_gb=2400.0 gpus=8
DEBUG: jobs_in_paused_facilities count=20 facilities=1 reason=facility_overrun_external_limits
```

### Verbose Table Output

```
Job ID          | Count | User    | Account                | Status    | Blocked         | CPU-Req | Mem-Req | ...
----------------|-------|---------|------------------------|-----------|-----------------|---------|---------|
12345           | 1     | alice   | fpd:g4sim@milano       | ✗ PAUSED  | facility paused | 48      | 96.0GB  | ...
12346           | 5     | bob     | fpd:default@milano     | ✗ PAUSED  | facility paused | 24      | 48.0GB  | ...
12347           | 1     | carol   | atlas:atlas@roma       | ✓ OK      | -               | 32      | 64.0GB  | ...
12348           | 1     | dave    | ad:analysis@ampere     | ✗ AT LIMIT| cpus            | 128     | 256.0GB | ...
```

## Related Commands

### Check Parent Account
```bash
sacctmgr show assoc account=fpd:_regular_@milano format=Account,Cluster,GrpNodes,GrpCPUs,GrpMem --parsable2
```

### Pause a Facility
```bash
sacctmgr modify account fpd:_regular_@milano set GrpNodes=0
```

### Unpause a Facility
```bash
sacctmgr modify account fpd:_regular_@milano set GrpNodes=-1
```

### List All Parent Accounts
```bash
sacctmgr show assoc format=Account,GrpNodes --parsable2 | grep ":_regular_@"
```

## Summary

The facility pause detection feature adds minimal overhead while providing important functionality:

1. **Detects paused facilities** via parent account GrpNodes=0
2. **Skips processing** for jobs from paused facilities
3. **Caches results** to minimize sacctmgr calls
4. **Reports clearly** in logs and tables
5. **Maintains compatibility** with existing behavior
6. **Provides testing tools** for validation

The implementation is efficient, non-breaking, and follows existing code patterns.