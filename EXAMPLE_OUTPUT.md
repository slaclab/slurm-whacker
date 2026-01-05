# Example Output

This document shows examples of the enhanced output from Slurm Whacker 

## Table of Contents

- [Pending Jobs Table](#pending-jobs-table)
- [Terminatable Jobs Summary](#terminatable-jobs-summary)
- [Terminatable Jobs Detailed List](#terminatable-jobs-detailed-list)
- [Dry-Run Mode](#dry-run-mode)
- [Execution Mode](#execution-mode)

---

## Pending Jobs Table

The tool shows pending jobs blocked by AssocGrpNodeLimit in a formatted table:

```
Found 31 pending job(s) with AssocGrpNodeLimit:

#    Job ID         User       Account                        Facility   Repo         CPUs  Mem      GPUs  Partition    QoS
--------------------------------------------------------------------------------------------------------------------------------------------
1    18417766       user2      ssrl:smbxas@milano             ssrl       smbxas       16    8.8GB    0     milano       normal
2    18417765       user2      ssrl:smbxas@milano             ssrl       smbxas       16    8.8GB    0     milano       normal
3    18417764       user2      ssrl:smbxas@milano             ssrl       smbxas       16    8.8GB    0     milano       normal
4    18417763       user2      ssrl:smbxas@milano             ssrl       smbxas       16    8.8GB    0     milano       normal
5    18417762       user2      ssrl:smbxas@milano             ssrl       smbxas       16    8.8GB    0     milano       normal
...
```

**Information Provided (per line):**
- Job number (#)
- Job ID
- Username
- Full account name
- Facility (extracted from account)
- Repo (extracted from account)
- **CPUs** - Number of CPUs requested
- **Mem** - Memory requested in GB (e.g., 8.8GB, 16.0GB)
- **GPUs** - Number of GPUs requested
- Partition
- QoS (Quality of Service)

**Benefits:**
- Consistent format with terminatable jobs list
- Easy to identify which jobs are blocked
- **See resource requirements** - Know what CPUs/Memory/GPUs are needed
- Can assess if killing jobs will free enough resources
- Scannable table format with complete resource information

---

## Terminatable Jobs Summary

The tool provides a comprehensive summary showing the breakdown of jobs to be terminated:

```
======================================================================
TERMINATABLE JOBS SUMMARY
======================================================================
Total jobs to be killed: 18

Breakdown by Facility:
  shared                10 job(s)
  kipac                  6 job(s)
  facet                  1 job(s)
  fpd                    1 job(s)

Breakdown by User:
  user1                 10 job(s)
  user3                  6 job(s)
  user4                  1 job(s)
  user5                  1 job(s)

Breakdown by Account:
  shared:default@milano                10 job(s) (facility: shared)
  kipac:default@milano                  6 job(s) (facility: kipac)
  facet:default@milano                  1 job(s) (facility: facet)
  fpd:g4sim@milano                      1 job(s) (facility: fpd)
```

**Benefits:**
- Quick overview of impact across facilities
- See which users are affected
- Understand account distribution
- Assess scope before execution

---

## All Terminatable Jobs with Kill/Preserve Status

The new unified table displays **ALL** preemptable jobs in a single view, with visual indicators showing which jobs will be killed (★) vs preserved (○):

```
======================================================================
ALL TERMINATABLE JOBS (Sorted by Priority)
======================================================================
Total preemptable jobs: 18
  → WILL BE KILLED: 12 jobs (marked with ★)
  → PRESERVED:      6 jobs (marked with ○)

Status  #    Job ID         User       Account                        Facility   Repo         Priority CPUs  Mem      GPUs  Nodes Nodelist
----------------------------------------------------------------------------------------------------------------------------------------------------------------
★ KILL  1    18416464       user1      shared:default@milano          shared     default      2        32    30.0GB   0     1     sdfmilan054
★ KILL  2    18416400       user1      shared:default@milano          shared     default      2        32    30.0GB   0     1     sdfmilan066
★ KILL  3    18415283       user1      shared:default@milano          shared     default      2        32    30.0GB   0     1     sdfmilan054
★ KILL  4    18415232       user1      shared:default@milano          shared     default      2        48    30.0GB   0     1     sdfmilan162
★ KILL  5    18415233       user1      shared:default@milano          shared     default      2        32    30.0GB   0     1     sdfmilan169
★ KILL  6    18415235       user1      shared:default@milano          shared     default      2        64    30.0GB   0     1     sdfmilan238
★ KILL  7    18415120       user1      shared:default@milano          shared     default      2        80    30.0GB   0     1     sdfmilan038
★ KILL  8    18398466       user1      shared:default@milano          shared     default      2        32    30.0GB   0     1     sdfmilan058
★ KILL  9    18387795       user1      shared:default@milano          shared     default      2        32    30.0GB   0     1     sdfmilan172
★ KILL  10   18387136       user1      shared:default@milano          shared     default      2        48    30.0GB   0     1     sdfmilan172
★ KILL  11   18398156       user3      kipac:default@milano           kipac      default      9565     48    150.0GB  0     1     sdfmilan169
★ KILL  12   18398152       user3      kipac:default@milano           kipac      default      9565     48    150.0GB  0     1     sdfmilan145
○ KEEP  13   18398153       user3      kipac:default@milano           kipac      default      9565     48    150.0GB  0     1     sdfmilan145
○ KEEP  14   18398154       user3      kipac:default@milano           kipac      default      9565     48    150.0GB  0     1     sdfmilan164
○ KEEP  15   18398155       user3      kipac:default@milano           kipac      default      9565     48    150.0GB  0     1     sdfmilan164
○ KEEP  16   18398149       user3      kipac:default@milano           kipac      default      9565     48    150.0GB  0     1     sdfmilan058
○ KEEP  17   18380354_35    user4      fpd:g4sim@milano               fpd        g4sim        9614     10    3.0GB    0     1     sdfmilan104
○ KEEP  18   18417206       user5      facet:default@milano           facet      default      9928     35    24.0GB   0     1     sdfmilan104
```

**Information Provided (per line):**
- **Status** - Visual indicator: ★ KILL (will be terminated) or ○ KEEP (preserved)
- Job number (#) - Sequential position in sorted list
- Job ID (including array job indices)
- Username
- Full account name
- Facility (extracted from account)
- Repo (extracted from account)
- Priority value
- **CPUs** - Number of CPUs allocated
- **Mem** - Memory allocated in GB (e.g., 30.0GB, 150.0GB)
- **GPUs** - Number of GPUs allocated
- Node count
- Node list (truncated if too long)

**Key Features:**
- **Unified View:** See all terminatable jobs at once, not split into separate sections
- **Clear Visual Indicators:** ★ marks jobs to be killed, ○ marks preserved jobs
- **Resource-Driven Selection:** Only kills the minimum set needed to satisfy pending resource requirements
- **Color Coding:** Jobs marked ★ KILL are displayed in warning color (typically yellow/orange)
- **Smart Sorting:** Priority-based (lowest first), with 'default' repos preferred at same priority

**Sorting Logic:**
- **Primary:** Priority (lowest first) - jobs with priority 2 come before priority 9565
- **Secondary:** Repo name - 'default' repos killed before other repos at same priority
- **Result:** The minimum set of jobs needed to free sufficient CPU, Memory, and GPU resources

**Benefits:**
- **At-a-glance understanding** of which jobs are at risk vs safe
- **Complete picture** - no need to cross-reference multiple sections
- **Resource optimization** - see exactly where the cutoff occurs
- **Easy to verify** - quickly count jobs in each category
- **Justification visible** - understand why certain jobs are preserved

---

## Dry-Run Mode

In dry-run mode, you get all the details before any action:

```
======================================================================
DRY-RUN MODE: Would cancel the following jobs:
======================================================================
  [1] Job 18416464: user=user1, facility=shared, account=shared:default@milano, priority=2
  [2] Job 18416400: user=user1, facility=shared, account=shared:default@milano, priority=2
  [3] Job 18415283: user=user1, facility=shared, account=shared:default@milano, priority=2
  [4] Job 18415232: user=user1, facility=shared, account=shared:default@milano, priority=2
  [5] Job 18415235: user=user1, facility=shared, account=shared:default@milano, priority=2
  [6] Job 18415120: user=user1, facility=shared, account=shared:default@milano, priority=2
  [7] Job 18398466: user=user1, facility=shared, account=shared:default@milano, priority=2
  [8] Job 18387795: user=user1, facility=shared, account=shared:default@milano, priority=2
  [9] Job 18387136: user=user1, facility=shared, account=shared:default@milano, priority=2
  [10] Job 18398156: user=user3, facility=kipac, account=kipac:default@milano, priority=9565
  [11] Job 18398152: user=user3, facility=kipac, account=kipac:default@milano, priority=9565
  [12] Job 18398153: user=user3, facility=kipac, account=kipac:default@milano, priority=9565
  [13] Job 18398154: user=user3, facility=kipac, account=kipac:default@milano, priority=9565
  [14] Job 18398155: user=user3, facility=kipac, account=kipac:default@milano, priority=9565
  [15] Job 18398149: user=user3, facility=kipac, account=kipac:default@milano, priority=9565
  [16] Job 18380354_35: user=user4, facility=fpd, account=fpd:g4sim@milano, priority=9614
  [17] Job 18417206: user=user5, facility=facet, account=facet:default@milano, priority=9928

Run without --dry-run to actually cancel these jobs.
```

**Safety Features:**
- Clear "DRY-RUN MODE" warning
- Numbered list for easy reference
- Full details for each job
- Instruction to remove --dry-run flag

---

## Execution Mode

When actually killing jobs, progress is tracked with detailed output:

```
======================================================================
Proceeding to cancel preemptable jobs...
======================================================================
[1/18] Canceling job 18416464:
  User: user1, Account: shared:default@milano (facility=shared)
  Priority: 2, Nodes: 1
  ✓ Successfully canceled

[2/18] Canceling job 18416400:
  User: user1, Account: shared:default@milano (facility=shared)
  Priority: 2, Nodes: 1
  ✓ Successfully canceled

[3/18] Canceling job 18415283:
  User: user1, Account: shared:default@milano (facility=shared)
  Priority: 2, Nodes: 1
  ✓ Successfully canceled

[4/18] Canceling job 18415232:
  User: user1, Account: shared:default@milano (facility=shared)
  Priority: 2, Nodes: 1
  ✓ Successfully canceled

...

[18/18] Canceling job 18417206:
  User: user5, Account: facet:default@milano (facility=facet)
  Priority: 9928, Nodes: 1
  ✓ Successfully canceled

======================================================================
FINAL SUMMARY: 18 job(s) canceled successfully, 0 failed
======================================================================
```

**Features:**
- Progress counter ([X/Total])
- Detailed job info as each is canceled
- Success/failure indicators (✓/✗)
- Final summary with counts
- Clear visual separation

---

## Complete Flow Example

Here's a complete example from start to finish:

### 1. Initial Status

```
2026-01-04 22:50:02 | INFO     | ======================================================================
2026-01-04 22:50:02 | INFO     | Slurm Preemptable Job Manager
2026-01-04 22:50:02 | INFO     | ======================================================================
2026-01-04 22:50:02 | INFO     | Matching mode: FACILITY ONLY (default)
2026-01-04 22:50:02 | INFO     |
2026-01-04 22:50:02 | INFO     | Querying pending jobs with AssocGrpNodeLimit...
```

### 2. Pending Jobs Found (Table Format)

```
2026-01-04 22:50:02 | SUCCESS  | Found 33 pending job(s) with AssocGrpNodeLimit:
2026-01-04 22:50:02 | INFO     |
2026-01-04 23:01:38 | INFO     | #    Job ID         User       Account                        Facility   Repo         CPUs  Mem      GPUs  Partition    QoS
2026-01-04 23:01:38 | INFO     | --------------------------------------------------------------------------------------------------------------------------------------------
2026-01-04 23:01:38 | INFO     | 1    18417766       user2      ssrl:smbxas@milano             ssrl       smbxas       16    8.8GB    0     milano       normal
2026-01-04 23:01:38 | INFO     | 2    18417765       user2      ssrl:smbxas@milano             ssrl       smbxas       16    8.8GB    0     milano       normal
2026-01-04 23:01:38 | INFO     | 3    18417764       user2      ssrl:smbxas@milano             ssrl       smbxas       16    8.8GB    0     milano       normal
...
```

### 3. Facility Extraction (if default mode)

```
2026-01-04 22:50:02 | INFO     | Extracted facilities: ssrl
2026-01-04 22:50:02 | INFO     |
2026-01-04 22:50:02 | INFO     | Finding nodes used by facilities: ssrl
```

### 4. Node and Job Discovery

```
2026-01-04 22:50:02 | SUCCESS  | Found 12 node(s) in use by these accounts.
2026-01-04 22:50:02 | INFO     | Finding preemptable jobs on 12 nodes...
2026-01-04 22:50:11 | SUCCESS  | Found 18 preemptable job(s) on these nodes.
```

### 5. Statistics and Detailed Job List

(See sections above for full output)

---

## Command Variations

### Default (Facility Matching)

```bash
python kill_preemptable_jobs.py --dry-run
```

Output shows:
- "Matching mode: FACILITY ONLY (default)"
- Extracted facilities listed
- Broader scope (all repos in facility)

### Full Account Matching

```bash
python kill_preemptable_jobs.py --dry-run --match-full-account
```

Output shows:
- "Matching mode: FULL ACCOUNT"
- No facility extraction
- Narrower scope (specific account only)

### Verbose Mode

```bash
python kill_preemptable_jobs.py --dry-run --verbose
```

Adds DEBUG logs:
- Command execution details
- Account matching decisions
- Node expansion details

---

## Color Coding

The output uses color coding (via loguru):

- **INFO** (white/default) - General information
- **SUCCESS** (green) - Positive outcomes (found jobs, successful cancellation)
- **WARNING** (yellow) - Dry-run notices, important alerts
- **ERROR** (red) - Failed operations
- **DEBUG** (blue) - Detailed troubleshooting info (with --verbose)

---

## Understanding the Output

### Priority Values

- Lower priority = killed first
- Jobs are sorted ascending by priority
- Priority 0-100 typically = system/admin priority
- Priority 9000+ = normal user priority

### Facility vs Account

- **Facility**: The organization/group (e.g., `fpd`, `kipac`, `ssrl`)
- **Repo**: The specific repository/project (e.g., `g4sim`, `default`)
- **Account**: Full string `facility:repo@cluster`

### Node Count

- Shows how many nodes each job is using
- Helps understand resource consumption
- Multi-node jobs show full nodelist

---

## Tips for Reading Output

1. **Check Pending Jobs Table**: See what's blocked and why
2. **Review Terminatable Jobs Summary**: Get a high-level view of impact
3. **Examine Terminatable Jobs Detailed List**: Understand each job's details and resource usage
4. **Assess Resource Impact**: Check CPU/Memory/GPU allocations
5. **Look at Dry-Run List**: Final check before execution
6. **Watch Progress Counter**: Track execution in real-time

---

## Example: Finding Specific Information

### "Which user has the most jobs being killed?"

Look at the "Breakdown by User" section in Terminatable Jobs Summary:
```
Breakdown by User:
  user1                 10 job(s)  ← Most jobs
  user3                  6 job(s)
  user4                  1 job(s)
  user5                  1 job(s)
```

### "Which facility is most affected?"

Look at the "Breakdown by Facility" section in Terminatable Jobs Summary:
```
Breakdown by Facility:
  shared                10 job(s)  ← Most affected
  kipac                  6 job(s)
  facet                  1 job(s)
  fpd                    1 job(s)
```

### "What are the lowest priority jobs?"

Look at the first few entries in the Terminatable Jobs Detailed List (they're sorted lowest priority first, with 'default' repos preferred).

### "Why are 'default' repos killed first?"

Within the same priority level, 'default' repos are terminated before other repos:
```
Priority 2:  shared:default, kipac:default (killed first)
Priority 9614: fpd:g4sim (non-default, preserved longer)
Priority 9928: facet:default (killed at its priority level)
```
This helps preserve specialized project repositories when possible.

### "Which jobs are using the most resources?"

Look at the CPUs, Mem, and GPUs columns in the Terminatable Jobs Detailed List:
```
#    Job ID         User       Account                        Facility   Repo         Priority CPUs  Mem      GPUs  Nodes Nodelist
7    18415120       user1      shared:default@milano          shared     default      2        80    30.0GB   0     1     sdfmilan038  ← Most CPUs
11   18398156       user3      kipac:default@milano           kipac      default      9565     48    150.0GB  0     1     sdfmilan169  ← Most Memory
```

### "What resources do pending jobs need?"

Look at the CPUs, Mem, and GPUs columns in the Pending Jobs Table:
```
#    Job ID         User       Account                        Facility   Repo         CPUs  Mem      GPUs  Partition    QoS
1    18417766       user2      ssrl:smbxas@milano             ssrl       smbxas       16    8.8GB    0     milano       normal  ← Each needs 16 CPUs, 8.8GB
```

### "Will killing these jobs free enough resources?"

Compare pending jobs requirements vs. terminatable jobs resources:
```
Pending: 30 jobs × 16 CPUs = 480 CPUs needed, 30 × 8.8GB = 264GB needed
Terminatable: ~770 CPUs, ~1200GB being freed
→ Yes, more than enough resources will be freed!
```

---

## Summary

The enhanced output provides:

✓ **Pending Jobs Table** - See what's blocked with TRES requirements (CPU/Mem/GPU)
✓ **Terminatable Jobs Summary** - Quick impact assessment by facility/user/account
✓ **Terminatable Jobs Detailed List** - Full information per job including TRES (CPU/Mem/GPU)
✓ **Complete Resource Visibility** - See CPU, memory, and GPU for both pending and terminatable jobs
✓ **Resource Comparison** - Compare what's needed vs. what will be freed
✓ **Progress Tracking** - Real-time execution status
✓ **Clear Organization** - Easy to navigate and understand

Always test with `--dry-run` first to review all information before executing!
