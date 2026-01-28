# Facility Pause Detection

## Overview

This document describes the facility pause detection feature in slurm-whacker. When a facility overruns externally set resource limits (CPU, memory, GPU), we implement a procedure to pause the entire facility's job queue by setting `GrpNodes=0` on the parent account. The slurm-whacker script now detects this condition and skips processing jobs from paused facilities.

## Account Hierarchy

Our Slurm system uses a hierarchical account structure:

- **Parent Account**: `<facility>:_regular_@<partition>`
  - This is the top-level account for each facility
  - Used to enforce facility-wide limits
  - When `GrpNodes=0`, the entire facility is paused

- **Child Accounts**: `<facility>:<repo>@<partition>`
  - These are where actual jobs are submitted
  - Each repo has its own resource limits
  - Inherit restrictions from parent account

### Example

```
Parent:  fpd:_regular_@milano        (GrpNodes=0 → facility paused)
  ├── Child: fpd:g4sim@milano        (jobs blocked by parent)
  ├── Child: fpd:default@milano      (jobs blocked by parent)
  └── Child: fpd:analysis@milano     (jobs blocked by parent)
```

## How Pause Detection Works

### 1. Function: `is_facility_paused(account: str)`

Located in `kill_preemptable_jobs.py`, this function checks if a facility is paused:

```python
def is_facility_paused(account: str) -> tuple[bool, Optional[str]]:
    """
    Check if a facility is paused by examining the parent account's GrpNodes.
    
    Args:
        account: Child account string (e.g., "fpd:g4sim@milano")
        
    Returns:
        Tuple of (is_paused: bool, reason: Optional[str])
    """
```

**Process:**
1. Parses the account to extract facility and cluster/partition
2. Constructs parent account name: `<facility>:_regular_@<partition>`
3. Calls `get_account_limits()` to fetch parent account limits from Slurm
4. Checks if `GrpNodes == 0` (indicates pause)
5. Returns boolean and reason string

### 2. Integration in `filter_pending_jobs_by_account_capacity()`

The pause check is integrated early in the job filtering pipeline:

```python
# First pass: check if facilities are paused, then check capacity
for account, jobs in pending_jobs_by_account.items():
    facility = get_facility_from_account(account)
    
    # Check facility pause status (cached per facility)
    if facility not in paused_facilities:
        is_paused, pause_reason = is_facility_paused(account)
        paused_facilities[facility] = (is_paused, pause_reason)
    
    is_paused, pause_reason = paused_facilities[facility]
    
    if is_paused:
        # Skip all jobs from paused facilities
        logger.info(f"Skipping account {account}: {pause_reason}")
        # ... add to jobs_in_paused_facilities list
        continue
    
    # Facility not paused - proceed with normal capacity check
    # ...
```

**Key Points:**
- Pause status is **cached per facility** to avoid redundant sacctmgr calls
- All jobs from paused facilities are immediately skipped
- Jobs are categorized separately from "at limit" jobs
- Paused jobs are marked with `blocking_resources: ["facility_paused"]`

## Job Categories

After filtering, jobs are classified into three mutually exclusive categories:

1. **`jobs_with_capacity_by_account`**: Jobs that can potentially run
2. **`jobs_at_limit`**: Jobs blocked by account resource limits (CPU, memory, GPU)
3. **`jobs_in_paused_facilities`**: Jobs blocked by facility pause (GrpNodes=0)

## Logging and Reporting

### Summary Log Line

The main log line includes pause statistics:

```
pending_jobs total_found=150 accounts=45 with_capacity=80 at_limit=50 paused=20 facilities=15 users=42 cpus=1200 mem_gb=2400.0 gpus=8
```

**New fields:**
- `paused=N`: Number of jobs (counting job arrays) from paused facilities

### Verbose Logging

When jobs from paused facilities are detected:

```
jobs_in_paused_facilities count=20 facilities=3 reason=facility_overrun_external_limits
```

### Account-Specific Logs

For each paused account:

```
INFO: Skipping account fpd:g4sim@milano: Facility 'fpd' is paused (parent account 'fpd:_regular_@milano' has GrpNodes=0)
```

### Capacity Table

In verbose mode (`-v`), the pending jobs table shows paused jobs:

```
Status    | Blocked
✗ PAUSED  | facility paused
```

## Pausing a Facility

To pause a facility when it overruns external limits:

```bash
# Set GrpNodes=0 on parent account
sacctmgr modify account fpd:_regular_@milano set GrpNodes=0

# Verify
sacctmgr show assoc account=fpd:_regular_@milano format=Account,GrpNodes --parsable2
```

## Unpausing a Facility

To restore normal operation:

```bash
# Remove the limit (unpause the facility)
sacctmgr modify account fpd:_regular_@milano set GrpNodes=-1

# Verify
sacctmgr show assoc account=fpd:_regular_@milano format=Account,GrpNodes --parsable2
```

## Testing

### Test Script

Use `tests/test_facility_pause.py` to test pause detection:

```bash
# Test a specific account
python3 tests/test_facility_pause.py fpd:g4sim@milano

# Test multiple accounts
python3 tests/test_facility_pause.py fpd:g4sim@milano atlas:atlas@roma
```

**Output includes:**
- Account structure (facility, repo, cluster)
- Parent account name
- Parent account limits (including GrpNodes)
- Pause status (paused or active)
- Interpretation and recommendations

### Manual Verification

Check parent account limits directly:

```bash
# View all parent accounts
sacctmgr show assoc format=Account,GrpNodes --parsable2 | grep ":_regular_@"

# Check specific parent account
sacctmgr show assoc account=fpd:_regular_@milano format=Account,Cluster,GrpNodes,GrpCPUs,GrpMem --parsable2
```

### Dry-Run Testing

Test the full script with paused facilities:

```bash
# Dry-run with verbose output
make dry-run-v

# Look for pause detection messages
python3 kill_preemptable_jobs.py --dry-run --verbose 2>&1 | grep -i "paused"
```

## Impact on Script Behavior

### When Facilities Are Paused

- **No preemptable jobs are killed** for pending jobs from paused facilities
- **Processing is skipped** entirely for those jobs
- **Resources are preserved** since those jobs can't run anyway
- **Log entries clearly indicate** which facilities are paused

### When Facilities Are Active

- Normal processing continues as before
- Account capacity checks proceed normally
- Preemptable jobs may be terminated to free resources

## Use Cases

### 1. Overrun External Limits

**Scenario**: A facility exceeds its external resource allocation (e.g., cloud credits, power budget)

**Action**:
1. Set `GrpNodes=0` on parent account to freeze all facility jobs
2. slurm-whacker automatically skips processing those jobs
3. No resources are wasted killing preemptable jobs that can't start anyway

### 2. Emergency Maintenance

**Scenario**: Urgent maintenance required on facility infrastructure

**Action**:
1. Pause facility temporarily with `GrpNodes=0`
2. Existing jobs continue running
3. New jobs are blocked at Slurm level
4. slurm-whacker respects the pause and doesn't process those jobs

### 3. Budget Management

**Scenario**: Monthly budget limits reached, need to pause until next cycle

**Action**:
1. Pause facility at end of month
2. Automatically resume at start of new month by restoring GrpNodes
3. Clean transition without manual intervention in slurm-whacker

## Design Decisions

### Why Check GrpNodes Instead of Other Limits?

- `GrpNodes=0` is an **explicit pause signal** (can't run any jobs)
- `GrpCPUs=0` or `GrpMem=0` could be legitimate values
- Node-level control is the most definitive way to stop all scheduling
- Consistent with our operational procedures

### Why Cache Pause Status?

- Multiple child accounts share the same parent account
- Avoids redundant `sacctmgr` calls (one call per facility instead of per account)
- Improves performance when many accounts from same facility are pending
- Example: If 10 repos from `fpd` facility have pending jobs, only 1 parent check

### Why Skip Instead of Kill?

- **Efficiency**: No point killing preemptable jobs if pending jobs can't start
- **Fairness**: Preserve running work when facility-wide pause is external decision
- **Clarity**: Separate "paused by policy" from "at resource limit"

## Troubleshooting

### Parent Account Not Found

**Symptom**: Script can't find parent account

**Possible causes:**
1. Parent account naming convention doesn't match `<facility>:_regular_@<partition>`
2. Parent account doesn't exist in Slurm database
3. Account hierarchy not configured

**Solution**:
```bash
# List all accounts to verify naming
sacctmgr show assoc format=Account,Cluster --parsable2 | sort | uniq

# Check if _regular_ accounts exist
sacctmgr show assoc format=Account --parsable2 | grep "_regular_"
```

### Facility Should Be Paused But Isn't Detected

**Symptom**: Jobs still being processed despite GrpNodes=0

**Debug steps:**
1. Run test script: `python3 tests/test_facility_pause.py <account>`
2. Verify parent account: `sacctmgr show assoc account=<facility>:_regular_@<partition>`
3. Check logs for pause detection messages
4. Ensure parent account name matches expected format

### False Positive Pause Detection

**Symptom**: Facility incorrectly marked as paused

**Debug steps:**
1. Check actual GrpNodes value: `sacctmgr show assoc account=<parent> format=GrpNodes`
2. Verify it's exactly 0 (not unset or -1)
3. Check if there's a different parent account naming convention

## Related Files

- **Implementation**: `kill_preemptable_jobs.py`
  - `is_facility_paused()` - Lines 857-900
  - `filter_pending_jobs_by_account_capacity()` - Lines 3404+

- **Testing**: `tests/test_facility_pause.py`
  - Standalone test script for pause detection
  - Shows parent and child account limits
  - Interprets pause status

- **Documentation**:
  - This file: `docs/facility_pause.md`
  - Main README: `README.md`
  - Quick Reference: `QUICK_REFERENCE.md`

## Future Enhancements

Potential improvements for consideration:

1. **Configurable parent account pattern**: Allow different naming conventions
2. **Pause reason metadata**: Store reason in account comment field
3. **Automatic notifications**: Alert when facilities are paused/unpaused
4. **Grace period**: Warn before enforcing pause
5. **Partial pause**: Pause only specific repos within a facility