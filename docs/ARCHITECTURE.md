# slurm-whacker Architecture

## Overview

`kill_preemptable_jobs.py` is a Slurm preemption manager. It runs periodically (one-shot or daemonized) to identify pending jobs that are stalled due to resource limits and terminates lower-priority preemptable jobs to free up resources for them.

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
└── run_once()
    │
    ├── Step 1: get_pending_jobs_with_assocgrpnodelimit()
    │   ├── squeue --states=PENDING
    │   ├── Keep jobs with reason: AssocGrpNodeLimit OR Priority
    │   ├── Exclude QoS containing "preemptable"
    │   ├── For Priority jobs: fetch ReqTRES via scontrol to check OverSubscribe
    │   └── Discard non-exclusive Priority jobs
    │       → pending_jobs_by_account: Dict[account → [jobs]]
    │
    ├── Step 2: filter_pending_jobs_by_account_capacity()
    │   ├── Check facility pause status (GrpNodes=0 on <facility>:_regular_@<cluster>)
    │   │   └── Skip all jobs from paused facilities
    │   ├── check_account_capacity() per account
    │   │   ├── sacctmgr → account GrpTRES limits (CPUs, mem, GPUs; NOT nodes)
    │   │   ├── squeue RUNNING → current account usage
    │   │   └── If account is at/over limit → exclude from actionable jobs
    │   └── → filtered pending_jobs_by_account (only accounts with room to grow)
    │
    ├── Step 3: Classify pending jobs
    │   ├── exclusive_jobs_by_account  (OverSubscribe=USER|NO)
    │   └── non_exclusive_jobs_by_account
    │
    ├── Step 4: [verbose] display_pending_jobs_summary()
    │
    ├── Step 5: process_exclusive_pending_jobs()  [if exclusive jobs exist]
    │   ├── For each exclusive pending job, get its partition
    │   ├── get_nodes_with_only_preemptable_jobs(partition)
    │   │   └── squeue RUNNING on partition → classify each node:
    │   │       - node has ANY non-preemptable job → excluded
    │   │       - node has ONLY preemptable jobs   → candidate
    │   ├── Select best node to clear:
    │   │   1. Fewest jobs to terminate (least disruptive)
    │   │   2. Lowest total priority (prefer killing lowest-priority jobs)
    │   └── → exclusive_jobs_to_terminate: Dict[account → [jobs]]
    │
    ├── Step 6: Process non-exclusive pending jobs
    │   ├── get_nodes_for_pending_jobs()
    │   │   ├── squeue RUNNING → find nodes used by matching facilities
    │   │   ├── Filter to partitions where the facility has pending jobs
    │   │   └── → account_nodes: Dict[account → Set[nodes]]
    │   │
    │   ├── get_and_filter_preemptable_jobs()
    │   │   ├── get_preemptable_jobs_on_nodes(all_nodes)
    │   │   │   └── squeue RUNNING --nodelist=... → keep QoS containing "preempt"
    │   │   ├── Filter to partitions that have pending jobs
    │   │   └── → preemptable_jobs: List[job]
    │   │
    │   ├── get_node_memory_info(all_nodes)
    │   │   ├── sinfo → node partition mapping
    │   │   └── scontrol show node -o → RealMemory, AllocMem per node
    │   │
    │   └── process_accounts()  [one per account]
    │       └── process_account(account, pending_jobs, preemptable_jobs, node_mem_info)
    │           ├── get_account_limits() via sacctmgr
    │           ├── get_account_usage() via squeue
    │           ├── sort_jobs_by_priority()  → ascending priority, "default" repo first
    │           ├── group_jobs_by_partition()
    │           └── For each partition:
    │               ├── calculate_minimum_jobs_needed()
    │               │   ├── STEP 1: Aggregate resource requirements across pending jobs
    │               │   │   (CPUs/GPUs summed; memory = largest single job, must fit one node)
    │               │   ├── STEP 2: Per-node memory analysis
    │               │   │   ├── For each node: free_mem + killable preemptable mem
    │               │   │   ├── Validate: non-preemptable + pending job ≤ node capacity
    │               │   │   └── Select best node (fewest kills needed)
    │               │   ├── STEP 3: CPU & GPU analysis (aggregate across nodes)
    │               │   │   └── Iterate sorted preemptable jobs until CPUs + GPUs satisfied
    │               │   └── STEP 4: Determine minimum job set
    │               │       max(jobs_for_cpu, jobs_for_mem, jobs_for_gpu)
    │               │       If any resource cannot be satisfied → return 0 (kill nothing)
    │               │
    │               └── select_jobs_to_terminate()
    │                   ├── If insufficient_mem|cpus|gpus → return [] (abort)
    │                   ├── Add jobs required for memory (must be on best_node_for_mem)
    │                   ├── If memory jobs alone cover CPU+GPU → done
    │                   ├── Else try to satisfy remaining on single node
    │                   └── Fall back to multi-node viable nodes only
    │
    ├── Step 7: Merge exclusive + non-exclusive termination lists (deduplicate by job_id)
    │
    ├── Step 8: process_facility_consolidation()  [informational, no kills]
    │   └── Analyze node fragmentation across accounts within same facility
    │
    ├── Step 9: display_summary()
    ├── Step 10: display_consolidated_preemptable_jobs()
    │
    └── Step 11: execute_account_terminations()
        ├── Deduplicate candidates across accounts
        ├── Cap at --max-jobs-to-terminate (default 10)
        ├── Log causal intent: which pending jobs each cancellation serves
        └── scancel <job_id>  [skipped if --dry-run]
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
