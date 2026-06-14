# slurm-whacker Architecture

## Overview

slurm-whacker is a Slurm preemption manager. It runs periodically (one-shot or daemonized) to identify pending jobs that are stalled due to resource limits and terminates lower-priority preemptable jobs to free up resources for them.

## Module Structure

```
kill_preemptable_jobs.py   Orchestrator — run_once(), main(), CLI only
helpers.py                 Pure parsing utilities (no I/O, no display)
logging_utils.py           VERBOSITY global, verbose/debug/trace_log, setup_logger
slurm/
  commands.py              SlurmCommandError, run_command(), kill_job()
  accounts.py              get_account_limits/usage, check_account_capacity, is_facility_paused
  jobs.py                  get_pending_jobs_*, get_preemptable_jobs_*, TRES lookups
  nodes.py                 expand_nodelist, get_node_memory_info, get_node_job_statistics
analysis/
  resources.py             calculate_minimum_jobs_needed, select_jobs_to_terminate,
                           parse_tres_value, sort_jobs_by_priority, group_jobs_by_partition
  facilities.py            process_facility_consolidation, analyze_facility_node_distribution
display/
  formatting.py            convert_memory_to_gb, format_job_scope, format_account_user, format_partition_qos
  tables.py                TableColumn, display_table, all display_* functions
```

Dependency direction: `orchestrator → analysis → slurm → helpers/logging_utils` and `display → helpers/logging_utils`. No cycles.

---

## Job Classifications

### Pending jobs that trigger analysis (demand side)

| Trigger | Condition |
|---|---|
| `AssocGrpNodeLimit` | Pending job's wait reason contains `AssocGrpNodeLimit` and its QoS does **not** contain `preempt` |
| `Priority` (exclusive only) | Pending job's wait reason is exactly `Priority`, its QoS is non-preemptable, **and** it has `OverSubscribe=USER` or `OverSubscribe=NO` (exclusive node request) |

`<facility>:default@<partition>` accounts are always excluded — those jobs are never counted against the facility's `AssocGrpNodeLimit`.

### Running jobs eligible for termination (supply side)

Any running job whose QoS contains `"preempt"` (case-insensitive) is a termination candidate.

---

## Main Logic Flow

```
main()
│
├── [daemonize mode] loop every N seconds
│
└── run_once()                              kill_preemptable_jobs.py
    ├── try: _run_once_inner(...)
    └── except SlurmCommandError → log error, skip iteration (daemon continues)

    _run_once_inner()
    │
    ├── 1. get_pending_jobs_with_assocgrpnodelimit()   slurm/jobs.py
    │   ├── squeue --states=PENDING
    │   ├── Keep jobs with reason: AssocGrpNodeLimit OR Priority
    │   ├── Exclude QoS containing "preemptable"
    │   ├── For Priority jobs: fetch ReqTRES via scontrol to check OverSubscribe
    │   └── Discard non-exclusive Priority jobs
    │       → pending_jobs_by_account: Dict[account → [jobs]]
    │
    ├── 2. filter_pending_jobs_by_account_capacity()   kill_preemptable_jobs.py
    │   ├── is_facility_paused() per facility (cached)         slurm/accounts.py
    │   │   └── sacctmgr → parent account GrpNodes; 0 = paused, skip facility
    │   ├── check_account_capacity() per account               slurm/accounts.py
    │   │   ├── get_account_limits() → sacctmgr GrpTRES (CPUs, mem, GPUs; NOT nodes)
    │   │   ├── get_account_usage()  → squeue RUNNING current usage
    │   │   └── At/over limit → exclude from actionable set
    │   └── → filtered pending_jobs_by_account
    │
    ├── 3. Classify: exclusive_jobs_by_account (OverSubscribe=USER|NO)
    │              vs non_exclusive_jobs_by_account
    │
    ├── 4. display_pending_jobs_summary()  [verbose only]       display/tables.py
    │
    ├── 5. process_exclusive_pending_jobs()  [if exclusive jobs]  kill_preemptable_jobs.py
    │   ├── get_nodes_with_only_preemptable_jobs(partition)     slurm/jobs.py
    │   │   └── squeue RUNNING on partition → each node:
    │   │       - ANY non-preemptable job → excluded
    │   │       - ONLY preemptable jobs   → candidate
    │   ├── Select best node: fewest jobs → lowest total priority
    │   └── → exclusive_jobs_to_terminate: Dict[account → [jobs]]
    │
    ├── 6. Process non-exclusive pending jobs           kill_preemptable_jobs.py
    │   ├── get_nodes_for_pending_jobs()
    │   │   ├── get_nodes_by_account()  squeue RUNNING       slurm/jobs.py
    │   │   ├── Scoped to partitions where facility has pending jobs
    │   │   └── → account_nodes: Dict[account → Set[nodes]]
    │   │
    │   ├── get_and_filter_preemptable_jobs()
    │   │   ├── get_preemptable_jobs_on_nodes(all_nodes)     slurm/jobs.py
    │   │   │   └── squeue RUNNING --nodelist=... → keep QoS ∋ "preempt"
    │   │   └── Filter to partitions with pending jobs
    │   │
    │   ├── get_node_memory_info(all_nodes)               slurm/nodes.py
    │   │   ├── sinfo → node partition mapping
    │   │   └── scontrol show node -o → RealMemory, AllocMem
    │   │
    │   └── process_accounts()                           kill_preemptable_jobs.py
    │       └── process_account(account, pending, preemptable, node_mem_info)
    │           ├── get_account_limits()    slurm/accounts.py → sacctmgr
    │           ├── get_account_usage()     slurm/accounts.py → squeue
    │           ├── sort_jobs_by_priority() analysis/resources.py
    │           ├── group_jobs_by_partition()
    │           └── Per partition:
    │               ├── calculate_minimum_jobs_needed()  analysis/resources.py
    │               │   ├── Phase 1: Aggregate resource targets
    │               │   │   CPUs/GPUs summed; memory = largest job (must fit one node)
    │               │   ├── Phase 2: Per-node memory analysis
    │               │   │   free_mem + killable preemptable mem on each node
    │               │   │   Validate: non-preemptable + pending job ≤ node total
    │               │   │   Select best node (fewest kills)
    │               │   ├── Phase 3: CPU & GPU analysis (aggregate across nodes)
    │               │   └── Phase 4: min_jobs = max(jobs_for_cpu, jobs_for_mem, jobs_for_gpu)
    │               │       Any resource unsatisfiable → return insufficient flag
    │               │
    │               └── select_jobs_to_terminate()      analysis/resources.py
    │                   ├── insufficient_mem|cpus|gpus → return [] (kill nothing)
    │                   ├── Add jobs needed for memory (must be on best_node_for_mem)
    │                   ├── If memory jobs cover CPU+GPU too → done
    │                   └── Otherwise add more from same/viable nodes
    │
    ├── 7. Merge exclusive + non-exclusive lists (deduplicate by job_id)
    │
    ├── 8. process_facility_consolidation()  [informational]  analysis/facilities.py
    │   └── Node fragmentation analysis per facility (no kill decisions)
    │
    ├── 9.  display_summary()                         display/tables.py
    ├── 10. display_consolidated_preemptable_jobs()   display/tables.py
    │
    └── 11. execute_account_terminations()            kill_preemptable_jobs.py
        ├── Deduplicate candidates across accounts
        ├── Cap at --max-jobs-to-terminate (default 10)
        ├── Log causal intent (which pending jobs each cancellation serves)
        └── kill_job() → scancel <job_id>  [skipped if --dry-run]  slurm/commands.py
```

---

## Key Design Decisions

### Node-limit checks are intentionally skipped

`check_account_capacity()` checks CPUs, memory, and GPU limits only. Node limits (`GrpNodes`) are explicitly not checked — the script exists to handle jobs blocked by TRES-based limits, not node counts.

### Facility pause via GrpNodes=0

A facility can be paused by setting `GrpNodes=0` on the parent account `<facility>:_regular_@<cluster>`. All pending jobs from that facility are skipped without triggering any preemption.

### Exclusive vs. non-exclusive split

These two paths are handled separately because the resource models differ:

- **Non-exclusive jobs** share nodes — analysis is resource-arithmetic (CPUs, mem, GPUs freed across nodes).
- **Exclusive jobs** need an entire empty node — the only path forward is finding a node occupied solely by preemptable jobs and clearing it entirely.

### Memory is per-node, CPUs/GPUs are aggregate

A pending job's memory must fit on a single node after preemption. CPUs and GPUs can be satisfied across multiple nodes. This asymmetry drives the two-phase analysis in `calculate_minimum_jobs_needed`.

### Causal intent tracking

`execute_account_terminations` records which pending jobs each cancellation is intended to serve (`jobs_to_terminate_intent`), logged as `intended_pending_job_ids`. This preserves an audit trail linking every `scancel` to the blocked work it is clearing space for.

### Account format

Accounts follow the pattern `<facility>:<repo>@<cluster>`. The facility is the primary grouping key for node scoping and fragmentation analysis. `<facility>:default@...` accounts are excluded from preemption triggers (those jobs don't count against `AssocGrpNodeLimit`).

---

## CLI Options

| Flag | Default | Effect |
|---|---|---|
| `--dry-run` | off | Log what would be done; no `scancel` calls |
| `-v` / `-vv` / `-vvv` | off | Verbosity: tables → debug analysis → trace commands |
| `--daemonize [SECONDS]` | off | Loop continuously, sleeping N seconds between iterations (default 60) |
| `--disable-exclusive-processing` | off | Skip the exclusive-job / full-node-clear path |
| `--disable-grpnodelimit-processing` | off | Skip the `AssocGrpNodeLimit` pending job path |
| `--max-jobs-to-terminate` | 10 | Hard cap on `scancel` calls per run |

---

## External Commands Used

| Command | Purpose |
|---|---|
| `squeue` | Query pending jobs, running jobs, node assignments |
| `scontrol show job -o` | Batch fetch `ReqTRES` / `AllocTRES` / `OverSubscribe` |
| `scontrol show node -o` | Batch fetch node memory (`RealMemory`, `AllocMem`) |
| `scontrol show hostname` | Expand Slurm nodelist notation (fallback if `python-hostlist` absent) |
| `sacctmgr show assoc` | Fetch account TRES limits (`GrpTRES`, `GrpNodes`, etc.) |
| `sinfo` | Node partition mapping, CPU/GPU/memory totals |
| `scancel` | Terminate a job by ID |
