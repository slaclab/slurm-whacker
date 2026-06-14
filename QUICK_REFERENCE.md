# Quick Reference

## Account Format

```
<facility>:<repo>@<cluster>
```

Examples: `fpd:g4sim@milano`, `atlas:data@roma`, `ad:default@ampere`

The facility (prefix before `:`) is the primary grouping key. `<facility>:default@...` accounts are excluded from preemption triggers.

---

## Common Commands

### Dry-run (always start here)

```bash
make dry-run       # summaries only
make dry-run-v     # + resource tables
make dry-run-vv    # + debug analysis logs
```

### Execute (kills jobs)

```bash
make run           # summaries only
make run-v         # + resource tables
make run-vv        # + debug analysis logs
```

### Daemon mode

```bash
python kill_preemptable_jobs.py --daemonize 60    # loop every 60s
python kill_preemptable_jobs.py --daemonize       # default: 60s interval
```

### Tests

```bash
make test          # 147 automated tests, no Slurm required
```

---

## Verbosity Levels

| Flag | What you see |
|---|---|
| _(none)_ | Summaries and key status lines only — recommended for daemon mode |
| `-v` | + Resource tables, pending job details, node breakdowns |
| `-vv` | + Debug logs: resource calculations, account analysis, decision logic |
| `-vvv` | + Trace logs: every Slurm command executed |

---

## All CLI Options

```
--dry-run                        Show decisions without killing anything
-v / -vv / -vvv                  Increase verbosity (repeatable)
--daemonize [SECONDS]            Run continuously (default interval: 60s)
--disable-exclusive-processing   Skip full-node-clear path for exclusive jobs
--disable-grpnodelimit-processing  Skip AssocGrpNodeLimit pending job path
--max-jobs-to-terminate N        Cap scancel calls per run (default: 10)
```

---

## What Gets Killed

- Only jobs with QoS containing `"preempt"` (case-insensitive)
- Lowest priority first; `default` repo before other repos at equal priority
- Only on nodes/partitions relevant to the pending jobs being served

## What Never Gets Killed

- Jobs with non-preemptable QoS
- Jobs in `<facility>:default@...` accounts (these don't trigger analysis either)
- Jobs in paused facilities (`GrpNodes=0` on parent account)

---

## Facility Pause

To stop slurm-whacker from processing a facility (e.g. it has overrun external limits):

```bash
# Pause — slurm-whacker will skip all pending jobs from this facility
sacctmgr modify account fpd:_regular_@milano set GrpNodes=0

# Unpause
sacctmgr modify account fpd:_regular_@milano set GrpNodes=-1
```

See `docs/facility_pause.md` for full details.

---

## Troubleshooting

**Nothing happens / no jobs found**
- Check for pending jobs: `squeue --states=PENDING --format="%i %r %q" | grep AssocGrpNodeLimit`
- Run with `-v` to see filtering steps
- Verify account format: should be `<facility>:<repo>@<cluster>`

**Fewer jobs targeted than expected**
- Check if the relevant facility is paused: `sacctmgr show assoc format=Account,GrpNodes --parsable2 | grep "_regular_"`
- Check if the account is already at/over its TRES limit (shown in `-v` capacity table)
- Run with `-vv` to see the resource calculations per partition

**Want to limit impact**
- Use `--max-jobs-to-terminate N` to cap kills per run (default: 10)
- Use `--disable-exclusive-processing` to skip the full-node-clear path
- Use `--disable-grpnodelimit-processing` to skip AssocGrpNodeLimit jobs

---

## Key Log Lines to Watch

```bash
# Run lifecycle
grep "slurm_whacker_start\|slurm_whacker_complete" slurm-whacker.log

# What got killed and why
grep "job_canceled\|job_cancel_failed" slurm-whacker.log

# Paused facilities
grep "Skipping account" slurm-whacker.log

# Accounts at resource limit
grep "process_account.*at_limit=true" slurm-whacker.log

# Overall termination count
grep "termination_result" slurm-whacker.log
```

See `docs/log_parsing_examples.md` for comprehensive grep/awk patterns.
