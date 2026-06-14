# Log Parsing Examples

Quick reference for parsing slurm-whacker logs with the new condensed scope tokens.

## Scope Token Format

```
<facility>:<repo>/<user>@<partition>^<qos>
```

Example: `fpd:g4sim/alice@milano^preemptable`

## Common Grep Patterns

### Find All Jobs by Facility

```bash
# All fpd facility jobs
grep "scope=fpd:" slurm-whacker.log

# All atlas facility jobs
grep "scope=atlas:" slurm-whacker.log
```

### Find All Jobs by Repo

```bash
# All g4sim repo jobs (any facility)
grep "scope=[^:]*:g4sim/" slurm-whacker.log

# All jobs from a specific facility:repo combination
grep "scope=fpd:g4sim/" slurm-whacker.log
```

### Find All Jobs by User

```bash
# All jobs by alice (any facility/repo)
grep "/alice " slurm-whacker.log

# All jobs by alice in fpd:g4sim
grep "scope=fpd:g4sim/alice" slurm-whacker.log
```

### Find All Jobs by Partition

```bash
# All jobs in milano partition
grep "@milano\^" slurm-whacker.log

# All jobs in roma partition
grep "@roma\^" slurm-whacker.log
```

### Find All Jobs by QoS

```bash
# All preemptable jobs
grep "\^preemptable" slurm-whacker.log

# All normal priority jobs
grep "\^normal" slurm-whacker.log
```

### Combined Filters

```bash
# All preemptable jobs in milano partition
grep "@milano\^preemptable" slurm-whacker.log

# All alice's jobs in milano
grep "/alice@milano" slurm-whacker.log

# All fpd:g4sim preemptable jobs
grep "scope=fpd:g4sim/[^@]*@[^/]*\^preemptable" slurm-whacker.log
```

## Job Termination Events

### Find All Canceled Jobs

```bash
# All successfully canceled jobs
grep "job_canceled " slurm-whacker.log

# Canceled jobs with their scope
grep "job_canceled scope=" slurm-whacker.log

# Canceled jobs for specific facility:repo/user
grep "job_canceled scope=fpd:g4sim/alice" slurm-whacker.log
```

### Find Failed Cancellations

```bash
# All failed job cancellations
grep "job_cancel_failed" slurm-whacker.log

# Failed cancellations with details
grep "job_cancel_failed scope=" slurm-whacker.log
```

### Find Jobs Marked for Termination

```bash
# All jobs marked for termination
grep "job_to_kill" slurm-whacker.log

# Jobs marked for termination in dry-run mode
grep "job_to_kill.*dry_run=true" slurm-whacker.log
```

## Account and Facility Patterns

### Account Processing

```bash
# All account processing summaries
grep "process_account" slurm-whacker.log

# Accounts at resource limits
grep "process_account.*at_limit=true" slurm-whacker.log

# Specific facility:repo account
grep "process_account account=fpd:g4sim" slurm-whacker.log
```

### Account Usage

```bash
# Account usage for specific repo
grep "account_usage account=fpd:g4sim" slurm-whacker.log

# High GPU usage (>10 GPUs)
grep "account_usage" slurm-whacker.log | awk '$NF > 10 {print}' 
```

### Facility Processing

```bash
# All facility-level processing
grep "facility_process" slurm-whacker.log

# Facility with jobs to terminate
grep "facility_process.*to_terminate=[1-9]" slurm-whacker.log

# Specific facility
grep "facility_process facility=fpd" slurm-whacker.log
```

### Fragmentation Analysis

```bash
# High fragmentation facilities
grep "fragmentation_high" slurm-whacker.log

# All fragmentation reports
grep "node_distribution" slurm-whacker.log
```

## System Events

### Run Lifecycle

```bash
# All runs (start to finish)
grep "slurm_whacker_start\|slurm_whacker_complete" slurm-whacker.log

# Successful completions
grep "slurm_whacker_complete status=finished" slurm-whacker.log

# No jobs to terminate
grep "slurm_whacker_complete status=no_jobs_to_terminate" slurm-whacker.log
```

### Termination Results

```bash
# Overall termination results
grep "termination_result" slurm-whacker.log

# Successful terminations (not dry-run)
grep "termination_result dry_run=false" slurm-whacker.log

# Dry-run terminations
grep "termination_result dry_run=true" slurm-whacker.log
```

### Paused Facilities

```bash
# Jobs from paused facilities
grep "paused_facilities" slurm-whacker.log

# Specific paused facility
grep "Skipping account.*facility.*paused" slurm-whacker.log
```

## AWK Processing Examples

### Extract Job IDs for Specific Scope

```bash
# Get all job IDs canceled for alice in fpd:g4sim
grep "job_canceled scope=fpd:g4sim/alice" slurm-whacker.log | \
  awk -F'job_id=' '{print $2}' | awk '{print $1}'
```

### Count Jobs by Facility

```bash
# Count canceled jobs per facility
grep "job_canceled scope=" slurm-whacker.log | \
  sed 's/.*scope=\([^:]*\):.*/\1/' | \
  sort | uniq -c
```

### Extract Cancellation Intent

```bash
# Show which pending jobs caused cancellations
grep "job_canceled_intent" slurm-whacker.log | \
  awk '{print "Canceled:", $5, "→ For pending:", $7}'
```

### Calculate Total Resources Freed

```bash
# Sum CPUs freed across all cancellations
grep "job_canceled.*cpus=" slurm-whacker.log | \
  sed 's/.*cpus=\([0-9]*\).*/\1/' | \
  awk '{sum+=$1} END {print "Total CPUs freed:", sum}'
```

## JSON Processing (with jq)

If you're logging to JSON format, you can use `jq`:

```bash
# Extract all scopes from job_canceled events
jq -r 'select(.event == "job_canceled") | .scope' slurm-whacker.json

# Group by facility and count
jq -r 'select(.event == "job_canceled") | .scope | split(":")[0]' \
  slurm-whacker.json | sort | uniq -c

# Find jobs with high resource usage
jq 'select(.event == "job_to_kill" and .cpus > 64)' slurm-whacker.json
```

## Time-Based Analysis

### Jobs Canceled in Last Hour

```bash
# Last hour (requires ISO timestamp in log)
grep "job_canceled" slurm-whacker.log | \
  awk -v cutoff="$(date -u -d '1 hour ago' '+%Y-%m-%dT%H')" '$1 >= cutoff'
```

### Daily Summary

```bash
# Count cancellations per day
grep "job_canceled " slurm-whacker.log | \
  cut -d'T' -f1 | uniq -c
```

## Monitoring & Alerting

### Check for Failed Cancellations

```bash
# Alert if any cancellations failed
if grep -q "job_cancel_failed" slurm-whacker.log; then
    echo "ALERT: Job cancellation failures detected!"
    grep "job_cancel_failed" slurm-whacker.log | tail -5
fi
```

### Check for High Termination Rate

```bash
# Alert if more than 10 jobs terminated
count=$(grep -c "job_canceled " slurm-whacker.log)
if [ "$count" -gt 10 ]; then
    echo "ALERT: High termination rate ($count jobs)"
fi
```

### Watch for Paused Facilities

```bash
# Real-time monitoring for paused facilities
tail -f slurm-whacker.log | grep --line-buffered "paused_facilities"
```

## Regex Patterns (Advanced)

### Match Specific Patterns

```bash
# Jobs with scope matching pattern: facility starts with 'f', user is 3 chars
grep -E "scope=f[^:]*:[^/]*/[a-z]{3}@" slurm-whacker.log

# Any job in milano or roma partitions
grep -E "@(milano|roma)\^" slurm-whacker.log

# Jobs with 4+ GPUs
grep "job_to_kill" slurm-whacker.log | grep -E "gpus=[4-9][0-9]*"
```

### Extract and Reformat

```bash
# Convert scope to CSV: facility,repo,user,partition,qos
grep "scope=" slurm-whacker.log | \
  sed -E 's/.*scope=([^:]*):([^/]*)\/([^@]*)@([^\^]*)\^([^ ]*).*/\1,\2,\3,\4,\5/'
```

## Performance Analysis

### Average Execution Time

```bash
# Calculate average run time
grep "elapsed=" slurm-whacker.log | \
  sed 's/.*elapsed=\([0-9.]*\)s.*/\1/' | \
  awk '{sum+=$1; count++} END {print "Average:", sum/count, "seconds"}'
```

### Jobs Per Run

```bash
# Show jobs terminated per run
grep "termination_result.*success=" slurm-whacker.log | \
  sed 's/.*success=\([0-9]*\).*/\1/'
```

## Troubleshooting Patterns

### Find Jobs That Couldn't Be Terminated

```bash
# Jobs marked for termination but not in canceled list
comm -23 \
  <(grep "job_to_kill" slurm-whacker.log | grep -oP 'job_id=\K[0-9]+' | sort) \
  <(grep "job_canceled " slurm-whacker.log | grep -oP 'job_id=\K[0-9]+' | sort)
```

### Check Resource Calculation Accuracy

```bash
# Compare requested vs freed resources
grep "resource_analysis" slurm-whacker.log | \
  grep -oP '(cpus|mem|gpus)_freed=[0-9.]+/[0-9.]+'
```

## Tips

1. **Escape special characters**: Use `\^` for `^` and `\@` for `@` in some shells
2. **Case sensitivity**: Add `-i` to `grep` for case-insensitive matching
3. **Context lines**: Use `grep -A 5 -B 5` to see surrounding lines
4. **Color output**: Add `--color=always` to `grep` for colored matches
5. **Performance**: Use `grep -F` for fixed strings (faster than regex)

## Example Dashboard Query

```bash
#!/bin/bash
# Quick status dashboard

echo "=== Slurm Whacker Status ==="
echo ""
echo "Last run:"
grep "slurm_whacker_complete" slurm-whacker.log | tail -1
echo ""
echo "Jobs canceled (last 24h):"
grep "job_canceled " slurm-whacker.log | tail -24 | wc -l
echo ""
echo "Top facilities (last run):"
grep "facility_process" slurm-whacker.log | tail -10 | \
  awk '{print $4, $6}' | column -t
echo ""
echo "Paused facilities:"
grep "paused_facilities" slurm-whacker.log | tail -5
echo ""
echo "Failed cancellations:"
grep "job_cancel_failed" slurm-whacker.log | tail -5
```
