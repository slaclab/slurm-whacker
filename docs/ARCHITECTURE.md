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
├── [one-shot] run_once() → exit
│
└── [daemonize] loop every N seconds
    ├── run_once()
    │   ├── try: _run_once_inner(...)
    │   └── except SlurmCommandError → log slurm_command_failed, skip iteration
    └── except Exception → log daemon error, continue to next iteration

_run_once_inner()
│
├── 1. get_pending_jobs_with_assocgrpnodelimit()           slurm/jobs.py
│   ├── squeue --states=PENDING
│   ├── Keep: reason=AssocGrpNodeLimit [gated by --disable-grpnodelimit-processing]
│   │         OR reason=Priority (exclusive jobs only; see below)
│   ├── Exclude: QoS containing "preemptable", <facility>:default@... accounts
│   ├── Priority candidates: fetch ReqTRES via scontrol → keep only if
│   │   OverSubscribe=USER|NO (exclusive node request); discard shared jobs
│   └── → pending_jobs_by_account: Dict[account → [jobs]]
│
│   ══ EARLY EXIT if no pending jobs found ══════════════════════════════════
│
├── 2. filter_pending_jobs_by_account_capacity()          kill_preemptable_jobs.py
│   │
│   ├── Per facility (cached — one sacctmgr call per facility):
│   │   is_facility_paused()  slurm/accounts.py
│   │   └── sacctmgr → <facility>:_regular_@<cluster> GrpNodes
│   │       GrpNodes=0  → skip all jobs from this facility (log: account_paused)
│   │       GrpNodes>0  → proceed to capacity check
│   │
│   ├── Per account (not paused):
│   │   check_account_capacity()  slurm/accounts.py
│   │   ├── get_account_limits() → sacctmgr GrpTRES (CPUs, mem, GPUs; node limits ignored)
│   │   ├── get_account_usage()  → squeue RUNNING
│   │   └── At/over limit → exclude account (log: account_at_limit)
│   │
│   └── → filtered pending_jobs_by_account (only accounts with room to grow)
│
│   ══ EARLY EXIT if all accounts filtered out ══════════════════════════════
│
├── 3. Classify pending jobs
│   ├── exclusive_jobs_by_account    (OverSubscribe=USER|NO — need full node)
│   └── non_exclusive_jobs_by_account  (shared node jobs)
│
├── 4. [verbose] display_pending_jobs_summary()
│
├── ──────────────────── EXCLUSIVE PATH ────────────────────────────────────
│   [only if exclusive_jobs_by_account AND --disable-exclusive-processing not set]
│
├── 5. process_exclusive_pending_jobs()                   kill_preemptable_jobs.py
│   │   Per pending exclusive job (not per-account):
│   │
│   ├── get_nodes_with_only_preemptable_jobs(partition)  slurm/jobs.py
│   │   └── squeue RUNNING on partition → classify each node:
│   │       ANY non-preemptable job present → excluded
│   │       ALL jobs preemptable            → candidate
│   │
│   ├── Select best node from candidates not already being cleared:
│   │   1st: fewest preemptable jobs (least disruptive)
│   │   2nd: lowest summed priority (tiebreaker)
│   │   No viable node available → log exclusive_cannot_serve, skip this job
│   │
│   ├── Mark selected node as being cleared (prevent double-assignment)
│   │
│   └── → (exclusive_jobs_to_terminate: Dict[account → [jobs]],
│           exclusive_intent: Dict[job_id → [pending_jobs]])
│
├── ──────────────────── NON-EXCLUSIVE PATH ─────────────────────────────────
│   [only if non_exclusive_jobs_by_account is non-empty]
│
├── 6. Non-exclusive processing                          kill_preemptable_jobs.py
│   │
│   ├── get_nodes_for_pending_jobs()
│   │   ├── Find all nodes used by any account in the SAME FACILITY as pending
│   │   │   accounts (not just exact account match — facility-scoped discovery)
│   │   ├── Scoped to partitions where the facility has pending demand
│   │   └── → account_nodes: Dict[account → Set[nodes]]
│   │       NULL → skip non-exclusive path entirely
│   │
│   ├── get_and_filter_preemptable_jobs(account_nodes)
│   │   ├── get_preemptable_jobs_on_nodes(all_nodes)    slurm/jobs.py
│   │   │   └── squeue RUNNING --nodelist=... → keep QoS ∋ "preempt"
│   │   ├── Filter to partitions that have pending jobs
│   │   └── → preemptable_jobs: List[job]
│   │       EMPTY → skip non-exclusive path entirely
│   │
│   ├── get_node_memory_info(all_nodes)                 slurm/nodes.py
│   │   └── scontrol show node -o → RealMemory, AllocMem per node
│   │
│   └── process_accounts()  [one call per account]      kill_preemptable_jobs.py
│       └── process_account(account, pending, ALL_preemptable, node_mem_info)
│           │   NOTE: receives the FULL cross-account preemptable list —
│           │   jobs from any account can be selected; dedup in step 8 resolves
│           │   overlapping selections across accounts.
│           │
│           ├── get_account_limits()  slurm/accounts.py → sacctmgr
│           │   NULL → skip this account
│           ├── get_account_usage()   slurm/accounts.py → squeue
│           ├── sort_jobs_by_priority()   ascending; "default" repo first at ties
│           ├── group_jobs_by_partition()
│           │
│           └── Per partition (where pending jobs exist):
│               │
│               ├── calculate_minimum_jobs_needed()     analysis/resources.py
│               │   ├── Phase 1: Resource targets
│               │   │   CPUs/GPUs: summed across all pending jobs
│               │   │   Memory: largest single pending job (must fit on one node)
│               │   ├── Phase 2: Per-node memory analysis
│               │   │   For each node: free_mem + mem freed by killing preemptables
│               │   │   Validate: non-preemptable + pending job ≤ node total capacity
│               │   │   → best_node_for_mem (fewest kills), or insufficient_mem flag
│               │   ├── Phase 3: CPU & GPU (aggregate across nodes)
│               │   │   Iterate sorted preemptable jobs until CPUs + GPUs satisfied
│               │   │   → insufficient_cpus or insufficient_gpus flag if unsatisfiable
│               │   └── Phase 4: min_jobs needed
│               │       If memory kills alone cover CPU+GPU → min_jobs = jobs_for_mem
│               │       Otherwise → min_jobs = max(jobs_for_cpu, jobs_for_mem, jobs_for_gpu)
│               │
│               └── select_jobs_to_terminate()          analysis/resources.py
│                   ├── Any insufficient flag set → return [] (log: skip_termination)
│                   │
│                   ├── [memory kills required path]
│                   │   Add jobs on best_node_for_mem first (memory is per-node)
│                   │   If those jobs also cover CPU+GPU → done
│                   │   Otherwise add more jobs from same node, then other viable nodes
│                   │
│                   └── [memory already satisfied path — common case]
│                       Find one node that can satisfy CPU+GPU alone (single-node optimal)
│                       If found → use only those jobs
│                       Otherwise → fill from best_node_for_mem, then any viable node
│
├── 7. Merge exclusive + non-exclusive termination lists
│   ├── Deduplicate by job_id (same job may appear in both paths)
│   └── Merge intent maps for accurate causal logging
│
│   ══ EARLY EXIT if merged list is empty ════════════════════════════════════
│
├── 8. [if non-exclusive preemptable jobs were found]
│   process_facility_consolidation()  [informational, no kill decisions]
│   └── Fragmentation analysis: single- vs multi-account node sharing per facility
│
├── 9. display results  [verbose only]
│   └── display_summary() + display_consolidated_preemptable_jobs()
│
└── 10. execute_account_terminations()                   kill_preemptable_jobs.py
    ├── Deduplicate candidates across accounts
    ├── Cap at --max-jobs-to-terminate (default 10)
    ├── Log job_to_kill with causal pending job IDs before each scancel
    ├── [dry-run] log would_cancel count, return without killing
    └── [live] kill_job() → scancel <job_id>          slurm/commands.py
        ├── Success → log job_canceled with intent (which pending jobs benefited)
        └── Failure → log job_cancel_failed, continue with remaining jobs
        Final: log termination_result success=N failed=N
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

### Cross-account preemption

Each account's analysis receives the full cross-account preemptable job list — not just its own account's jobs. A preemptable job from `fpd:sim@milano` can be terminated to free resources for `fpd:g4sim@milano`. The grouping is by **facility** and **partition**, not by exact account. Deduplication in `execute_account_terminations` ensures a job selected by multiple accounts is only killed once.

### Causal intent tracking

`execute_account_terminations` records which pending jobs each cancellation is intended to serve (`jobs_to_terminate_intent`), logged as `for_pending=` in `job_to_kill` and as `job_canceled_intent` lines at `-v`. This preserves an audit trail linking every `scancel` to the blocked work it is clearing space for. The exclusive path also populates intent since `process_exclusive_pending_jobs` returns `(jobs, intent)` as a tuple.

### Known limitations

**`jobs[0]` as representative for account capacity check**

`filter_pending_jobs_by_account_capacity` calls `check_account_capacity(account, jobs[0])` and applies the result to all jobs in the account. If `jobs[0]` is the largest job and the account is at its limit, smaller jobs that could benefit from preemption are also skipped. `jobs` is in squeue output order, which is not sorted by job size. Effect: under-action only — no pointless kills, but some opportunities missed.

**Viable-node restriction in the no-memory-kills path**

In `select_jobs_to_terminate`, when memory is already satisfied, `viable_nodes` is restricted to nodes with current free memory >= the pending job's memory requirement. Preemptable jobs on nodes where current free memory is tight are excluded from CPU/GPU kill consideration, even though killing them would free both CPUs and their memory. Effect: under-action only in heterogeneous-memory partitions.

---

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
