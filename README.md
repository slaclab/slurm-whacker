# slurm-whacker

A Python tool to manage preemptable Slurm jobs blocking pending jobs due to `AssocGrpNodeLimit` or exclusive `Priority` constraints.

slurm-whacker runs periodically — one-shot or as a daemon — to identify pending jobs stalled on resource limits and terminates the lowest-priority preemptable jobs to free space for them.

> This is an interim solution while working with SchedMD on a permanent fix for `AssocGrpNodeLimit`-blocked jobs not triggering Slurm's native preemption.

## Requirements

- Python 3.9+
- Slurm (`squeue`, `scontrol`, `sacctmgr`, `sinfo`, `scancel` in PATH)
- Read permission for all accounts; cancel permission for preemptable jobs

## Setup

```bash
make          # create venv, install dependencies
make test     # run automated test suite (no Slurm required)
```

## Usage

**Always dry-run first.** Dry-run shows exactly which jobs would be killed without touching anything.

```bash
# Dry-run: see what would happen
make dry-run          # summaries only
make dry-run-v        # summaries + resource tables
make dry-run-vv       # summaries + tables + debug logs

# Execute: actually kill jobs
make run
make run-v
make run-vv
```

Or directly:

```bash
source venv/bin/activate
python kill_preemptable_jobs.py --help
python kill_preemptable_jobs.py --dry-run -v
python kill_preemptable_jobs.py --daemonize 60     # loop every 60s
```

## CLI Options

| Flag | Default | Effect |
|---|---|---|
| `--dry-run` | off | Log decisions without calling `scancel` |
| `-v` / `-vv` / `-vvv` | off | Verbosity: tables → debug analysis → trace commands |
| `--daemonize [SECONDS]` | off | Run continuously, sleeping N seconds between iterations (default: 60) |
| `--disable-exclusive-processing` | off | Skip the exclusive-job / full-node-clear path |
| `--disable-grpnodelimit-processing` | off | Skip the `AssocGrpNodeLimit` pending job path |
| `--max-jobs-to-terminate` | 10 | Hard cap on `scancel` calls per run |

## How It Works

### Which jobs trigger analysis

| Trigger | Condition |
|---|---|
| `AssocGrpNodeLimit` | Pending job's wait reason contains `AssocGrpNodeLimit`; QoS does **not** contain `preempt` |
| `Priority` (exclusive only) | Wait reason is exactly `Priority`; QoS is non-preemptable; `OverSubscribe=USER` or `NO` |

`<facility>:default@<cluster>` accounts are always excluded — those jobs don't count against `AssocGrpNodeLimit`.

### Which jobs are eligible for termination

Any running job whose QoS contains `"preempt"` (case-insensitive).

### Processing pipeline

```
1. Query pending jobs (squeue PENDING → AssocGrpNodeLimit + exclusive Priority)
2. Filter by account capacity
   ├─ Check facility pause status (GrpNodes=0 on <facility>:_regular_@<cluster> → skip)
   └─ Check account TRES limits — skip accounts already at/over limit
3. Classify: exclusive jobs vs non-exclusive jobs
4. [exclusive path] Find nodes with only preemptable jobs; clear the least-disruptive one
5. [non-exclusive path]
   ├─ Find nodes used by pending accounts (partition-scoped)
   ├─ Get preemptable jobs on those nodes
   ├─ Get node memory info (scontrol)
   └─ Per account, per partition: calculate minimum kills needed
        CPUs/GPUs: summed across nodes
        Memory:    largest job must fit on a single node after preemption
6. Merge exclusive + non-exclusive termination lists (deduplicate)
7. Cap at --max-jobs-to-terminate; log causal intent; scancel (or dry-run)
```

### Priority ordering

Preemptable jobs are sorted: **lowest priority first**, then `default` repo before other repos at equal priority.

### Facility pause

A facility can be paused by setting `GrpNodes=0` on its parent account (`<facility>:_regular_@<cluster>`). slurm-whacker detects this and skips all pending jobs from that facility — no preemption is triggered for work that can't run anyway.

```bash
# Pause
sacctmgr modify account fpd:_regular_@milano set GrpNodes=0

# Unpause
sacctmgr modify account fpd:_regular_@milano set GrpNodes=-1
```

See [`docs/facility_pause.md`](docs/facility_pause.md) for details.

## Account Name Format

`<facility>:<repo>@<cluster>` — e.g. `fpd:g4sim@milano`

The **facility** prefix is the primary grouping key. The **repo** distinguishes workloads within a facility. `<facility>:default@...` accounts are never preemption triggers.

## Resource Calculation

- **CPUs & GPUs**: Aggregated across all nodes (a job may span multiple nodes)
- **Memory**: Per-node constraint — the largest pending job's memory must fit on one node after preemption, alongside remaining non-preemptable work

## Project Structure

```
slurm-whacker/
├── kill_preemptable_jobs.py   # Orchestrator: run_once(), main(), CLI
├── helpers.py                 # Pure parsing utilities (no I/O)
├── logging_utils.py           # VERBOSITY global, log helpers, setup_logger
├── slurm/
│   ├── commands.py            # SlurmCommandError, run_command(), kill_job()
│   ├── accounts.py            # get_account_limits/usage, check_account_capacity, is_facility_paused
│   ├── jobs.py                # get_pending_jobs_*, get_preemptable_jobs_*, TRES lookups
│   └── nodes.py               # expand_nodelist, get_node_memory_info, get_node_job_statistics
├── analysis/
│   ├── resources.py           # calculate_minimum_jobs_needed, select_jobs_to_terminate
│   └── facilities.py          # process_facility_consolidation, fragmentation analysis
├── display/
│   ├── formatting.py          # format_job_scope, format_account_user, convert_memory_to_gb
│   └── tables.py              # TableColumn, display_table, all display_* functions
├── tests/
│   ├── conftest.py            # autouse fixture (global state reset), shared helpers
│   ├── test_helpers.py        # Pure parser unit tests
│   ├── test_calculate_minimum.py  # Resource analysis engine (all branches)
│   ├── test_select_jobs_to_terminate.py
│   ├── test_node_capacity_check.py
│   ├── test_business_logic.py # End-to-end preemption decisions (mocked Slurm I/O)
│   ├── test_preemption_logic.py   # check_account_capacity, kill_job, exclusive path
│   ├── test_run_command.py    # SlurmCommandError, timeout, run_once resilience
│   └── manual/                # Live-cluster scripts (not collected by pytest)
├── docs/
│   ├── ARCHITECTURE.md        # Logic flow diagram and design decisions
│   ├── facility_pause.md      # Facility pause: operations guide
│   ├── logging_scope_tokens.md # Log format reference
│   └── log_parsing_examples.md # Grep/awk patterns for log analysis
├── requirements.txt
├── requirements-dev.txt       # + pytest, pytest-mock
├── Makefile
└── TESTING.md                 # Test suite guide
```

## Dependencies

- **click** `>=8.0.4,<8.1.0` — CLI framework
- **loguru** `>=0.7.0` — structured logging with colour
- **python-hostlist** `>=1.21` — fast Slurm nodelist parsing (subprocess fallback if absent)

## Safety Notes

- Always use `--dry-run` first and review the job list before executing
- Only jobs with QoS containing `"preempt"` are ever targeted
- `--max-jobs-to-terminate` (default 10) limits blast radius per run
- Failed `scancel` calls are logged but do not abort the run
- Slurm command timeouts (default 30s) raise `SlurmCommandError`; a failed iteration is logged and the daemon continues
