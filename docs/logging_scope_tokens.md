# Logging Scope Tokens

This document describes the condensed scope token formats used throughout the slurm-whacker logging output to reduce verbosity and improve readability.

## Overview

Instead of repeating multiple fields like `facility=... repo=... user=... partition=... qos=...` in every log line, we now use condensed scope tokens that pack related information into compact, human-readable strings.

## Token Formats

### Full Job Scope Token

**Format:** `<facility>:<repo>/<user>@<partition>^<qos>`

**Example:** `fpd:g4sim/alice@milano^preemptable`

**When used:**
- Job termination logs (`job_to_kill`, `job_canceled`, `job_cancel_failed`)
- Job intent logs (`job_canceled_intent`)
- Any log where all 5 fields are available

**Fields:**
- `facility`: Extracted from Slurm account (part before `:`)
- `repo`: Extracted from Slurm account (part between `:` and `@`)
- `user`: Job owner username
- `partition`: Slurm partition name
- `qos`: Quality of Service

**Log example:**
```
2024-01-15T10:30:45Z | INFO     | job_canceled scope=fpd:g4sim/alice@milano^preemptable job_id=12345 nodelist=node[01-05] intended_pending_jobs=3
```

### Account/User Token

**Format:** `<facility>:<repo>/<user>`

**Example:** `fpd:g4sim/alice`

**When used:**
- When we have account and user but not partition/qos
- Debug logs showing job details per node
- Account usage summaries

**Log example:**
```
2024-01-15T10:30:45Z | DEBUG    | account_usage account=fpd:g4sim jobs=10 cpus=320 mem_gb=1024.0 gpus=8 nodes=4
```

### Partition/QoS Token

**Format:** `<partition>^<qos>`

**Example:** `milano^preemptable`

**When used:**
- When we have partition and qos but not account/user
- Resource analysis contexts where partition/qos are relevant

**Log example:**
```
2024-01-15T10:30:45Z | DEBUG    | insufficient_resources facility=fpd partition=milano cpus=128_needed/64_available
```

## Helper Functions

Three helper functions generate these tokens:

### `format_job_scope(*, account, user, partition, qos)`

Returns the full scope token or `None` if any required field is missing.

```python
scope = format_job_scope(
    account="fpd:g4sim@milano",
    user="alice",
    partition="milano",
    qos="preemptable"
)
# Returns: "fpd:g4sim/alice@milano^preemptable"
```

### `format_account_user(*, account, user)`

Returns the account/user token or `None` if account or user is missing.

```python
account_user = format_account_user(
    account="fpd:g4sim@milano",
    user="alice"
)
# Returns: "fpd:g4sim/alice"
```

### `format_partition_qos(*, partition, qos)`

Returns the partition/qos token or `None` if partition or qos is missing.

```python
part_qos = format_partition_qos(
    partition="milano",
    qos="preemptable"
)
# Returns: "milano^preemptable"
```

## Usage in Logs

### Before (Verbose)
```
job_canceled job_id=12345 user=alice account=fpd:g4sim@milano facility=fpd partition=milano priority=100 nodes=5
```

### After (Condensed)
```
job_canceled scope=fpd:g4sim/alice@milano^preemptable job_id=12345 priority=100 nodes=5
```

### Benefits

1. **Reduced line length**: 30-40% shorter log lines in many cases
2. **Improved readability**: Related fields grouped together
3. **Pattern matching**: Easy to grep for specific combinations
   - `grep "fpd:g4sim/"` - all jobs from this repo
   - `grep "@milano\^"` - all jobs in milano partition
   - `grep "/alice@"` - all jobs by alice
4. **Structured but human-friendly**: Still key-value pairs, but more compact
5. **No redundancy**: Facility, repo, user, partition, and qos are only in the scope token

## Log Examples by Category

### Job Termination Logs

```
# Job marked for termination
job_to_kill scope=fpd:g4sim/alice@milano^preemptable job_id=12345 priority=100 cpus=64 mem=256GB gpus=2 node_count=4 nodelist=node[01-04] dry_run=false

# Job successfully canceled
job_canceled scope=fpd:g4sim/alice@milano^preemptable job_id=12345 nodelist=node[01-04] intended_pending_jobs=3 intended_pending_job_ids=67890,67891,67892

# Job cancellation failed
job_cancel_failed scope=fpd:g4sim/alice@milano^preemptable job_id=12345 nodelist=node[01-04] intended_pending_jobs=3 intended_pending_job_ids=67890,67891,67892
```

### Intent Logs (Verbose Mode)

```
# Shows which pending job caused this cancellation
job_canceled_intent scope=atlas:data/bob@roma^normal canceled_job_id=12345 pending_job_id=67890 pending_reason=Priority pending_cpus=128 pending_mem=512GB pending_gpus=4 pending_exclusive=True
```

### Account Processing Logs

```
# Account summary
process_account account=fpd:g4sim pending=5 preemptable=20 to_terminate=3 at_limit=false limit_type=none

# Account usage
account_usage account=fpd:g4sim jobs=10 cpus=320 mem_gb=1024.0 gpus=8 nodes=4

# Account limits
account_limits account=fpd:g4sim nodes=100 cpus=3200 mem_gb=10240.0 gpus=64
```

### Facility Processing Logs

```
# Facility summary
facility_process facility=fpd accounts=5 pending=25 preemptable=100 to_terminate=10

# Node distribution
node_distribution facility=fpd total_nodes=50 single_account=35 multi_account=15 fragmentation=0.30

# Fragmentation status
fragmentation_high facility=fpd status=multiple_accounts_sharing_nodes
```

### System Logs

```
# Startup
slurm_whacker_start dry_run=false verbosity=2 exclusive=true grpnodelimit=true max_terminate=10

# Completion
slurm_whacker_complete status=finished elapsed=12.34s

# Termination summary
termination_result dry_run=false success=8 failed=0 total=8
```

## Migration Guide

If you have existing log parsers or dashboards:

### Old Pattern
```bash
grep 'user=alice' | grep 'account=fpd:g4sim'
```

### New Pattern
```bash
grep 'scope=fpd:g4sim/alice'
```

### Mixed Pattern (During Transition)
```bash
grep -E '(scope=fpd:g4sim/alice|user=alice.*account=fpd:g4sim)'
```

## Notes

1. **Fallback behavior**: If any required field is `None`, the helper returns `None` and logs fall back to individual fields
2. **Still key-value**: The tokens appear as values in key-value pairs (e.g., `scope=...`), maintaining structured logging
3. **No redundancy**: When scope is present, we don't repeat facility, partition, user, or account fields
4. **Backward compatible**: All original fields are still present in the job dictionaries; only the log output format changed