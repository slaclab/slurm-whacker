#!/usr/bin/env python3
"""
Slurm Preemptable Job Manager

This script identifies pending jobs blocked by AssocGrpNodeLimit and finds
preemptable jobs that can be killed to free up resources.

Usage:
    python3 kill_preemptable_jobs.py [--dry-run] [--verbose]
    python3 kill_preemptable_jobs.py --daemonize [SECONDS]

Options:
    --daemonize, -d [SECONDS]  Run continuously in the background (default: 60s)
"""

import time
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

import click
from loguru import logger

from logging_utils import is_verbose, verbose_log, debug_log, trace_log, setup_logger  # noqa: F401
from helpers import (  # noqa: F401
    parse_account, parse_job_array_count, parse_memory_to_gb,
    parse_gpu_count_from_tres, account_matches_filter,
)
from display.formatting import (  # noqa: F401
    convert_memory_to_gb, format_job_scope, format_account_user, format_partition_qos,
)
from display.tables import (  # noqa: F401
    TableColumn, display_table,
    display_node_job_statistics, display_pending_jobs_summary, display_resource_analysis,
    display_all_jobs_with_status, display_facility_node_analysis,
    display_summary, display_consolidated_preemptable_jobs,
)
from slurm.commands import SlurmCommandError, run_command, kill_job  # noqa: F401
from slurm.nodes import (  # noqa: F401
    _nodelist_cache, expand_nodelist, get_node_memory_info, get_node_job_statistics,
)
from slurm.accounts import (  # noqa: F401
    get_account_limits, get_account_usage, get_account_usage_batch,
    get_facility_from_account, is_facility_paused, check_account_capacity,
    clear_sacctmgr_cache,
)
from slurm.jobs import (  # noqa: F401
    get_jobs_reqtres, get_alloc_tres_batch, get_alloc_tres_from_scontrol,
    get_pending_jobs_with_assocgrpnodelimit, get_nodes_by_account,
    get_preemptable_jobs_on_nodes, get_nodes_with_only_preemptable_jobs,
    get_partition_counts, clear_scontrol_cache,
)
from analysis.resources import (  # noqa: F401
    parse_tres_value, sort_jobs_by_priority, group_jobs_by_partition,
    calculate_minimum_jobs_needed, select_jobs_to_terminate,
)
from analysis.facilities import (  # noqa: F401
    analyze_facility_node_distribution, process_facility, process_facility_consolidation,
)


# ---------------------------------------------------------------------------
# Orchestration — coordinates across all layers
# ---------------------------------------------------------------------------

def filter_pending_jobs_by_account_capacity(
    pending_jobs_by_account: Dict[str, List[Dict[str, Any]]],
    usage_batch: Optional[Dict[str, Optional[Dict[str, Any]]]] = None,
) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, Dict]]:
    """Filter pending jobs to only those whose accounts have remaining capacity.

    usage_batch: optional pre-fetched usage dict from get_account_usage_batch.
        When provided, check_account_capacity uses the pre-fetched value instead
        of issuing a per-account squeue call. Must be called BEFORE this function.

    Returns:
        (jobs_with_capacity_by_account, account_capacity_cache)
        account_capacity_cache maps account -> check_account_capacity() result dict,
        containing "limits" and "usage" keys for reuse by process_account.
        Paused-facility accounts are NOT included in the cache.
    """
    trace_log("Checking account capacity for pending jobs...")

    jobs_with_capacity_by_account = {}
    jobs_at_limit = []
    account_capacity_cache = {}
    job_capacity_checks = {}
    paused_facilities = {}
    jobs_in_paused_facilities = []

    for account, jobs in pending_jobs_by_account.items():
        facility = get_facility_from_account(account)

        if facility not in paused_facilities:
            is_paused, pause_reason = is_facility_paused(account)
            paused_facilities[facility] = (is_paused, pause_reason)

        is_paused, pause_reason = paused_facilities[facility]

        if is_paused:
            # Gap 3.3 — structured log with job count
            logger.info(
                f"account_paused account={account} jobs={len(jobs)} "
                f"facility={facility} reason=facility_paused"
            )
            for job in jobs:
                jobs_in_paused_facilities.append(job)
                job_capacity_checks[job["job_id"]] = {
                    "has_capacity": False,
                    "limits": None, "usage": None,
                    "available": {}, "required": {},
                    "blocking_resources": ["facility_paused"],
                    "reason": pause_reason,
                }
            continue

        if jobs:
            from slurm.accounts import _USAGE_NOT_PROVIDED
            precomputed = (
                usage_batch.get(account, _USAGE_NOT_PROVIDED)
                if usage_batch is not None
                else _USAGE_NOT_PROVIDED
            )
            capacity_check = check_account_capacity(account, jobs[0],
                                                    precomputed_usage=precomputed)
            account_capacity_cache[account] = capacity_check

            if capacity_check["has_capacity"]:
                jobs_with_capacity_by_account[account] = jobs
                for job in jobs:
                    job_capacity_checks[job["job_id"]] = capacity_check
            else:
                # Gap 3.1 — per-account at-limit INFO (not just the aggregate at end)
                logger.info(
                    f"account_at_limit account={account} "
                    f"blocking={','.join(capacity_check['blocking_resources'])} "
                    f"jobs_skipped={len(jobs)}"
                )
                for job in jobs:
                    jobs_at_limit.append(job)
                    job_capacity_checks[job["job_id"]] = capacity_check

    all_pending_jobs = []
    all_pending_jobs.extend(jobs_at_limit)
    all_pending_jobs.extend(jobs_in_paused_facilities)
    for jobs in jobs_with_capacity_by_account.values():
        all_pending_jobs.extend(jobs)

    if all_pending_jobs:
        rows = []
        for job in all_pending_jobs:
            capacity_check = job_capacity_checks[job["job_id"]]

            if capacity_check["has_capacity"]:
                status = "✓ OK"
                blocked_by = "-"
            elif "facility_paused" in capacity_check["blocking_resources"]:
                status = "✗ PAUSED"
                blocked_by = "facility paused"
            else:
                status = "✗ AT LIMIT"
                blocked_by = ", ".join(capacity_check["blocking_resources"])

            req = capacity_check["required"]
            avail = capacity_check["available"]

            avail_cpus_str = "∞" if avail.get("cpus") == "unlimited" else str(avail.get("cpus", "N/A"))
            avail_mem_str = "∞" if avail.get("mem_gb") == "unlimited" else (f"{avail['mem_gb']:.1f}GB" if "mem_gb" in avail else "N/A")
            avail_gpus_str = "∞" if avail.get("gpus") == "unlimited" else str(avail.get("gpus", "N/A"))

            job_count = parse_job_array_count(job['job_id'])
            is_exclusive = "Y" if job.get("exclusive", False) else "N"

            partition = job.get('partition', '?')
            account_user = format_account_user(account=job['account'], user=job['user'])
            if not account_user:
                account_user = f"{job['account'][:15]}../{job['user']}"
            scope = f"{account_user}@{partition}"
            if len(scope) > 28:
                scope = scope[:25] + "..."

            rows.append([
                job['job_id'], job_count, scope,
                status[:8], blocked_by[:8], is_exclusive,
                req.get('cpus', 'N/A'),
                f"{req['mem_gb']:.0f}" if 'mem_gb' in req else 'N/A',
                req.get('gpus', 'N/A'),
                avail_cpus_str, avail_mem_str, avail_gpus_str,
            ])

        columns = [
            TableColumn("Job ID", 14, "left"),
            TableColumn("Cnt", 3, "right"),
            TableColumn("Scope", 28, "left"),
            TableColumn("Status", 8, "left"),
            TableColumn("Blocked", 8, "left"),
            TableColumn("Ex", 2, "center"),
            TableColumn("C-Req", 5, "right"),
            TableColumn("M-Req", 5, "right"),
            TableColumn("G-Req", 5, "right"),
            TableColumn("C-Avl", 5, "right"),
            TableColumn("M-Avl", 5, "right"),
            TableColumn("G-Avl", 5, "right"),
        ]

        total_job_count = sum(parse_job_array_count(job['job_id']) for job in all_pending_jobs)
        display_table(
            f"PENDING JOBS CAPACITY CHECK ({total_job_count} total jobs, {len(all_pending_jobs)} entries)",
            columns, rows, log_level="debug", separator_width=109, separator_char="-",
        )

    total_jobs_with_capacity = sum(
        parse_job_array_count(job['job_id'])
        for jobs in jobs_with_capacity_by_account.values()
        for job in jobs
    )
    total_jobs_at_limit = sum(parse_job_array_count(job['job_id']) for job in jobs_at_limit)
    total_jobs_paused = sum(parse_job_array_count(job['job_id']) for job in jobs_in_paused_facilities)

    total_cpus = 0
    total_mem_gb = 0.0
    total_gpus = 0
    total_exclusive_jobs = 0
    unique_facilities: Set[str] = set()
    unique_users: Set[str] = set()

    for jobs in jobs_with_capacity_by_account.values():
        for job in jobs:
            job_count = parse_job_array_count(job.get("job_id", ""))
            parsed = parse_account(job["account"])
            unique_facilities.add(parsed["facility"])
            unique_users.add(job["user"])

            try:
                cpus = int(job.get("cpus", 0))
            except (ValueError, TypeError):
                cpus = 0

            mem_gb = parse_memory_to_gb(job.get("mem", "0") if isinstance(job.get("mem"), str) else "0")

            try:
                gpus = int(job.get("gpus", 0))
            except (ValueError, TypeError):
                gpus = 0

            total_cpus += cpus * job_count
            total_mem_gb += mem_gb * job_count
            total_gpus += gpus * job_count

            if job.get("exclusive", False):
                total_exclusive_jobs += job_count

    original_total = total_jobs_with_capacity + total_jobs_at_limit + total_jobs_paused
    all_accounts: Set[str] = set()
    all_accounts.update(jobs_with_capacity_by_account.keys())
    all_accounts.update(job["account"] for job in jobs_at_limit)
    all_accounts.update(job["account"] for job in jobs_in_paused_facilities)
    logger.info(
        f"pending_jobs total_found={original_total} accounts={len(all_accounts)} "
        f"with_capacity={total_jobs_with_capacity} at_limit={total_jobs_at_limit} "
        f"paused={total_jobs_paused} exclusive={total_exclusive_jobs} "
        f"facilities={len(unique_facilities)} users={len(unique_users)} "
        f"cpus={total_cpus} mem_gb={total_mem_gb:.1f} gpus={total_gpus}"
    )

    if jobs_in_paused_facilities:
        num_paused = len([f for f, (p, _) in paused_facilities.items() if p])
        verbose_log(f"paused_facilities jobs={total_jobs_paused} facilities={num_paused} reason=external_limits")

    if jobs_at_limit:
        num_at_limit = len(set(job["account"] for job in jobs_at_limit))
        verbose_log(f"at_limit jobs={total_jobs_at_limit} accounts={num_at_limit} reason=account_limits_exceeded")
        # Gap 3.2 — at-limit job IDs searchable at -v
        at_limit_ids = ",".join(j["job_id"] for j in jobs_at_limit[:10])
        if len(jobs_at_limit) > 10:
            at_limit_ids += f",...(+{len(jobs_at_limit) - 10})"
        verbose_log(f"at_limit_job_ids ids={at_limit_ids}")

    if not jobs_with_capacity_by_account:
        logger.info("no_actionable_jobs reason=all_pending_jobs_at_account_limits")

    return jobs_with_capacity_by_account, account_capacity_cache


def get_nodes_for_pending_jobs(
    pending_jobs_by_account: Dict[str, List[Dict[str, Any]]]
) -> Optional[Dict[str, Set[str]]]:
    """Get nodes currently used by accounts that have pending jobs."""
    accounts = set(pending_jobs_by_account.keys())

    pending_partitions_by_facility: Dict[str, Set[str]] = defaultdict(set)
    for account, jobs in pending_jobs_by_account.items():
        facility = get_facility_from_account(account)
        for job in jobs:
            if job.get("partition"):
                pending_partitions_by_facility[facility].add(job["partition"])

    trace_log(f"Pending partitions by facility: {dict(pending_partitions_by_facility)}")

    account_nodes = get_nodes_by_account(accounts, pending_partitions_by_facility)

    if not account_nodes:
        logger.info("no_nodes_in_use reason=no_running_jobs_for_pending_accounts")
        return None

    all_nodes: Set[str] = set()
    for nodes in account_nodes.values():
        all_nodes.update(nodes)

    partition_info = ", ".join(
        f"{part}: {count}"
        for part, count in sorted(get_partition_counts(all_nodes).items())
    )
    verbose_log(f"Found {len(all_nodes)} node(s) in use by accounts that have pending jobs. ({partition_info})")
    verbose_log(f"Nodes by account: {', '.join(f'{acc}: {len(nodes)}' for acc, nodes in sorted(account_nodes.items()))}")

    return account_nodes


def get_and_filter_preemptable_jobs(
    account_nodes: Dict[str, Set[str]],
    pending_jobs_by_account: Dict[str, List[Dict[str, Any]]],
) -> Optional[List[Dict[str, Any]]]:
    """Get preemptable jobs on the given nodes, filtered to partitions where pending jobs exist."""
    all_nodes: Set[str] = set()
    for nodes in account_nodes.values():
        all_nodes.update(nodes)

    preemptable_jobs = get_preemptable_jobs_on_nodes(all_nodes)
    if not preemptable_jobs:
        logger.info("no_preemptable_jobs reason=none_on_target_nodes")
        return None

    logger.info(f"preemptable_jobs_on_nodes count={len(preemptable_jobs)} nodes={len(all_nodes)}")

    pending_partitions = {
        job["partition"]
        for jobs in pending_jobs_by_account.values()
        for job in jobs
    }
    before = len(preemptable_jobs)
    preemptable_jobs = [j for j in preemptable_jobs if j["partition"] in pending_partitions]

    filtered = before - len(preemptable_jobs)
    if filtered > 0:
        trace_log(f"Filtered out {filtered} job(s) on different partitions")

    if not preemptable_jobs:
        logger.info("no_preemptable_jobs reason=none_on_same_partition_as_pending")
        return None

    return preemptable_jobs


def process_account(
    account: str,
    pending_jobs: List[Dict[str, Any]],
    preemptable_jobs: List[Dict[str, Any]],
    node_mem_info: Dict[str, Dict[str, float]],
    limits: Optional[Dict[str, Any]] = None,
    usage: Optional[Dict[str, Any]] = None,
) -> Dict:
    """Process a single account: determine which preemptable jobs to terminate.

    limits and usage may be supplied from the capacity_cache to avoid re-fetching
    data already retrieved during filter_pending_jobs_by_account_capacity.
    """
    verbose_log(f"Processing account: {account} with {len(pending_jobs)} pending jobs")

    account_limits = limits if limits is not None else get_account_limits(account)
    if not account_limits:
        logger.warning(f"Could not retrieve limits for account: {account}")
        return {
            "account": account,
            "pending_count": len(pending_jobs),
            "preemptable_count": 0,
            "jobs_to_terminate": [],
            "jobs_to_terminate_intent": {},
            "analysis": None,
            "limits": None,
            "usage": None,
        }

    account_usage = usage if usage is not None else get_account_usage(account)
    if not account_usage:
        trace_log(f"No current usage for account: {account}")
        account_usage = {
            "account": account, "total_jobs": 0, "total_cpus": 0,
            "total_mem_gb": 0.0, "total_gpus": 0, "total_nodes": 0,
            "nodes": [], "jobs": [],
        }

    account_preemptable = preemptable_jobs
    verbose_log(f"Total preemptable jobs available: {len(account_preemptable)}")

    if not account_preemptable:
        verbose_log(f"no_preemptable_jobs account={account} reason=none_available")
        return {
            "account": account,
            "pending_count": len(pending_jobs),
            "preemptable_count": 0,
            "jobs_to_terminate": [],
            "jobs_to_terminate_intent": {},
            "analysis": None,
            "limits": account_limits,
            "usage": account_usage,
        }

    parsed_limits = account_limits.get("parsed_limits", {})
    parsed = parse_account(account)
    facility = parsed.get("facility", "unknown")
    repo = parsed.get("repo", "unknown")
    debug_log(f"account_limits account={facility}:{repo} nodes={parsed_limits.get('nodes', 0)} cpus={parsed_limits.get('cpus', 0)} mem_gb={parsed_limits.get('mem_gb', 0):.1f} gpus={parsed_limits.get('gpus', 0)}")
    debug_log(f"account_usage account={facility}:{repo} nodes={account_usage['total_nodes']} cpus={account_usage['total_cpus']} mem_gb={account_usage['total_mem_gb']:.1f} gpus={account_usage['total_gpus']}")

    at_limit = False
    limit_type = None
    if parsed_limits.get('nodes', 0) > 0 and account_usage['total_nodes'] >= parsed_limits['nodes']:
        at_limit, limit_type = True, "nodes"
    elif parsed_limits.get('cpus', 0) > 0 and account_usage['total_cpus'] >= parsed_limits['cpus']:
        at_limit, limit_type = True, "cpus"
    elif parsed_limits.get('mem_gb', 0) > 0 and account_usage['total_mem_gb'] >= parsed_limits['mem_gb']:
        at_limit, limit_type = True, "memory"
    elif parsed_limits.get('gpus', 0) > 0 and account_usage['total_gpus'] >= parsed_limits['gpus']:
        at_limit, limit_type = True, "gpus"

    debug_log(f"Account is {'at or over' if at_limit else 'within'} limit" + (f" for: {limit_type}" if at_limit else ""))

    sorted_jobs = sort_jobs_by_priority(account_preemptable)
    pending_by_partition = group_jobs_by_partition(pending_jobs)
    preemptable_by_partition = group_jobs_by_partition(sorted_jobs)

    partition_analyses = {}
    all_jobs_to_terminate = []
    jobs_to_terminate_intent: Dict[str, List] = defaultdict(list)

    for partition in sorted(pending_by_partition.keys()):
        partition_pending = pending_by_partition[partition]
        partition_preemptable = preemptable_by_partition.get(partition, [])

        if not partition_preemptable:
            debug_log(f"  Partition '{partition}': No preemptable jobs available")
            continue

        debug_log(f"  Partition '{partition}': {len(partition_pending)} pending, {len(partition_preemptable)} preemptable")

        analysis = calculate_minimum_jobs_needed(partition_pending, partition_preemptable, node_mem_info)
        partition_analyses[partition] = analysis

        partition_jobs_to_terminate = select_jobs_to_terminate(partition_preemptable, analysis, node_mem_info)
        all_jobs_to_terminate.extend(partition_jobs_to_terminate)

        # Gap 1.6 — per-partition decision visible at INFO
        if partition_jobs_to_terminate:
            binding = max(
                {"cpu": analysis["jobs_for_cpu"], "mem": analysis["jobs_for_mem"], "gpu": analysis["jobs_for_gpu"]},
                key=lambda k: {"cpu": analysis["jobs_for_cpu"], "mem": analysis["jobs_for_mem"], "gpu": analysis["jobs_for_gpu"]}[k],
            )
            pending_ids = ",".join(p.get("job_id", "?") for p in partition_pending[:5])
            if len(partition_pending) > 5:
                pending_ids += f",...(+{len(partition_pending) - 5})"
            logger.info(
                f"partition_decision account={facility}:{repo} partition={partition} "
                f"pending={len(partition_pending)} pending_ids={pending_ids} "
                f"to_kill={len(partition_jobs_to_terminate)} binding_constraint={binding}"
            )

        for j in partition_jobs_to_terminate:
            jobs_to_terminate_intent[j.get("job_id")].extend(partition_pending)
            # Gap 1.5 — log the causal intent at decision time (not just at execution time)
            pending_ids = ",".join(p.get("job_id", "?") for p in partition_pending[:5])
            if len(partition_pending) > 5:
                pending_ids += f",...(+{len(partition_pending) - 5})"
            verbose_log(
                f"intent job_id={j.get('job_id')} partition={partition} "
                f"serves_pending={len(partition_pending)} pending_ids={pending_ids} "
                f"priority={j.get('priority', '?')} cpus={j.get('cpus', '?')} "
                f"mem={j.get('mem', '?')} gpus={j.get('gpus', '?')}"
            )

    deduped_intent = {}
    for job_id, pjs in jobs_to_terminate_intent.items():
        uniq: Dict[str, Any] = {}
        for pj in pjs:
            pj_id = pj.get("job_id")
            if pj_id and pj_id not in uniq:
                uniq[pj_id] = pj
        deduped_intent[job_id] = list(uniq.values())

    relevant_partitions = set(pending_by_partition.keys())
    relevant_preemptable = [j for j in account_preemptable if j.get("partition") in relevant_partitions]

    account_nodes: Set[str] = set()
    for job in relevant_preemptable:
        account_nodes.update(job.get("nodes", []))
    if account_nodes:
        nodes_by_partition: Dict[str, Set[str]] = {}
        accounts_by_partition: Dict[str, Set[str]] = {}
        for job in relevant_preemptable:
            part = job.get("partition", "unknown")
            if part not in nodes_by_partition:
                nodes_by_partition[part] = set()
                accounts_by_partition[part] = set()
            nodes_by_partition[part].update(job.get("nodes", []))
            accounts_by_partition[part].add(job.get("account", "unknown"))

        summaries = [
            f"{part}: {', '.join(sorted(nodes_by_partition[part]))} ({', '.join(sorted(accounts_by_partition[part]))})"
            for part in sorted(nodes_by_partition)
        ]
        debug_log(f"Nodes being considered ({len(account_nodes)} total): {' | '.join(summaries)}")

    logger.info(
        f"process_account account={facility}:{repo} pending={len(pending_jobs)} "
        f"preemptable={len(account_preemptable)} to_terminate={len(all_jobs_to_terminate)} "
        f"at_limit={at_limit} limit_type={limit_type or 'none'}"
    )

    return {
        "account": account,
        "pending_jobs": pending_jobs,
        "pending_count": len(pending_jobs),
        "preemptable_count": len(account_preemptable),
        "jobs_to_terminate": all_jobs_to_terminate,
        "jobs_to_terminate_intent": deduped_intent,
        "sorted_jobs": sorted_jobs,
        "analysis": partition_analyses,
        "limits": account_limits,
        "usage": account_usage,
        "at_limit": at_limit,
        "limit_type": limit_type,
    }


def process_accounts(
    pending_jobs_by_account: Dict[str, List[Dict[str, Any]]],
    preemptable_jobs: List[Dict[str, Any]],
    node_mem_info: Dict[str, Dict[str, float]],
    capacity_cache: Optional[Dict[str, Dict]] = None,
) -> List[Dict]:
    """Process each account independently and return list of results."""
    accounts = sorted(pending_jobs_by_account.keys())
    logger.info(f"account_processing accounts={len(accounts)} account_list={','.join(accounts)}")

    account_results = []
    for account in accounts:
        cached = capacity_cache.get(account, {}) if capacity_cache else {}
        result = process_account(
            account,
            pending_jobs_by_account[account],
            preemptable_jobs,
            node_mem_info if node_mem_info else {},
            limits=cached.get("limits"),
            usage=cached.get("usage"),
        )
        account_results.append(result)

        if result["analysis"]:
            for partition, analysis in result["analysis"].items():
                if analysis:
                    display_resource_analysis(analysis, partition=partition, account=account)

    return account_results


def execute_account_terminations(
    account_results: List[Dict],
    dry_run: bool,
    max_jobs_to_terminate: int = 10,
) -> None:
    """Execute or simulate job termination for all accounts."""
    all_jobs_dict: Dict[str, Any] = {}
    for result in account_results:
        for job in result["jobs_to_terminate"]:
            if job["job_id"] not in all_jobs_dict:
                all_jobs_dict[job["job_id"]] = job

    all_jobs_to_terminate = list(all_jobs_dict.values())

    if len(all_jobs_to_terminate) > max_jobs_to_terminate:
        logger.info(f"termination_limit total_candidates={len(all_jobs_to_terminate)} max_allowed={max_jobs_to_terminate}")
        all_jobs_to_terminate = all_jobs_to_terminate[:max_jobs_to_terminate]

    if not all_jobs_to_terminate:
        logger.info("termination_result action=none reason=no_jobs_selected")
        return

    # Build intent map first so job_to_kill logs can include pending job IDs (Gap 4.1)
    intent_by_job_id: Dict[str, List] = defaultdict(list)
    for result in account_results:
        for job_id, pjs in (result.get("jobs_to_terminate_intent") or {}).items():
            intent_by_job_id[job_id].extend(pjs or [])

    dedup_intent: Dict[str, List] = {}
    for job_id, pjs in intent_by_job_id.items():
        uniq: Dict[str, Any] = {}
        for pj in pjs:
            pj_id = pj.get("job_id")
            if pj_id and pj_id not in uniq:
                uniq[pj_id] = pj
        dedup_intent[job_id] = list(uniq.values())

    for job in all_jobs_to_terminate:
        nodelist = job.get('nodelist', ','.join(job.get('nodes', [])))
        scope = format_job_scope(
            account=job.get("account"), user=job.get("user"),
            partition=job.get("partition"), qos=job.get("qos"),
        )
        scope_kv = f" scope={scope}" if scope else ""
        # Gap 4.1 — include which pending jobs this kill serves
        for_pending = dedup_intent.get(job["job_id"], [])
        pending_ids = ",".join(pj.get("job_id", "?") for pj in for_pending[:5])
        if len(for_pending) > 5:
            pending_ids += f",...(+{len(for_pending) - 5})"
        for_pending_kv = f" for_pending={pending_ids}" if pending_ids else ""
        logger.info(
            f"job_to_kill{scope_kv} job_id={job['job_id']} priority={job['priority']} "
            f"cpus={job.get('cpus', 0)} mem={job.get('mem', 'N/A')} gpus={job.get('gpus', 0)} "
            f"node_count={len(job['nodes'])} nodelist={nodelist}{for_pending_kv} dry_run={dry_run}"
        )

    if dry_run:
        logger.info(f"termination_result dry_run=true would_cancel={len(all_jobs_to_terminate)}")
        return

    success_count = 0
    fail_count = 0

    for job in all_jobs_to_terminate:
        nodelist = job.get('nodelist', ','.join(job.get('nodes', [])))
        intended_pending = dedup_intent.get(job.get("job_id"), [])
        intended_count = len(intended_pending)
        intended_ids = [pj.get("job_id", "unknown") for pj in intended_pending]
        intended_sample = ",".join(intended_ids[:5])
        if intended_count > 5:
            intended_sample = f"{intended_sample},...(+{intended_count - 5})"

        scope = format_job_scope(
            account=job.get("account"), user=job.get("user"),
            partition=job.get("partition"), qos=job.get("qos"),
        )
        scope_kv = f" scope={scope}" if scope else ""

        if kill_job(job["job_id"]):
            logger.info(
                f"job_canceled{scope_kv} job_id={job['job_id']} nodelist={nodelist} "
                f"intended_pending_jobs={intended_count} intended_pending_job_ids={intended_sample}"
            )
            success_count += 1

            if is_verbose() and intended_pending:
                for pj in intended_pending[:5]:
                    pj_scope = format_job_scope(
                        account=pj.get('account'), user=pj.get('user'),
                        partition=pj.get('partition'), qos=pj.get('qos'),
                    )
                    pj_scope_kv = f" scope={pj_scope}" if pj_scope else ""
                    logger.debug(
                        f"job_canceled_intent{pj_scope_kv} canceled_job_id={job['job_id']} "
                        f"canceled_priority={job.get('priority', '?')} "
                        f"canceled_cpus={job.get('cpus', '0')} canceled_mem={job.get('mem', 'N/A')} "
                        f"canceled_gpus={job.get('gpus', '0')} "
                        f"pending_job_id={pj.get('job_id','unknown')} "
                        f"pending_reason={pj.get('reason','unknown')} "
                        f"pending_cpus={pj.get('cpus','0')} pending_mem={pj.get('mem','0GB')} "
                        f"pending_gpus={pj.get('gpus','0')} pending_exclusive={pj.get('exclusive', False)}"
                    )
        else:
            logger.error(
                f"job_cancel_failed{scope_kv} job_id={job['job_id']} nodelist={nodelist} "
                f"intended_pending_jobs={intended_count} intended_pending_job_ids={intended_sample}"
            )
            fail_count += 1

    logger.info(f"termination_result dry_run=false success={success_count} failed={fail_count} total={success_count + fail_count}")


def process_exclusive_pending_jobs(
    exclusive_jobs_by_account: Dict[str, List[Dict[str, Any]]],
    node_mem_info: Dict[str, Dict[str, float]],
) -> tuple:
    """Find nodes with only preemptable jobs and select them for exclusive job clearance.

    Returns (jobs_by_account, intent_by_job_id) so the execution path can log
    which exclusive pending job caused each preemptable kill.
    """
    if not exclusive_jobs_by_account:
        return {}, {}

    jobs_to_terminate_by_account: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    # Gap 2.1 (structural fix) — track intent for exclusive kills
    intent_by_job_id: Dict[str, List] = defaultdict(list)
    nodes_being_cleared: Set[str] = set()
    partition_nodes_cache: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}

    for account, pending_jobs in exclusive_jobs_by_account.items():
        verbose_log(f"Processing {len(pending_jobs)} exclusive pending job(s) for account {account}")

        for pending_job in pending_jobs:
            partition = pending_job.get("partition")
            if not partition:
                continue

            if partition not in partition_nodes_cache:
                partition_nodes_cache[partition] = get_nodes_with_only_preemptable_jobs(partition)
            nodes_only_preemptable = partition_nodes_cache[partition]

            if not nodes_only_preemptable:
                verbose_log(f"No nodes with only preemptable jobs found on partition {partition} for exclusive job {pending_job['job_id']}")
                continue

            selected_node = None
            selected_jobs = None
            best_job_count = float("inf")
            best_total_priority = float("inf")

            for node, preemptable_jobs in nodes_only_preemptable.items():
                if node in nodes_being_cleared:
                    continue

                job_count = len(preemptable_jobs)
                total_priority = sum(
                    int(job.get("priority", 0))
                    for job in preemptable_jobs
                    if str(job.get("priority", 0)).isdigit()
                )

                if (job_count < best_job_count) or (job_count == best_job_count and total_priority < best_total_priority):
                    selected_node = node
                    selected_jobs = preemptable_jobs
                    best_job_count = job_count
                    best_total_priority = total_priority

            # Gap 2.2 — node selection reasoning
            debug_log(
                f"  exclusive_node_selection pending_job_id={pending_job['job_id']} "
                f"partition={partition} candidates={len(nodes_only_preemptable)} "
                f"already_clearing={len(nodes_being_cleared)} "
                f"selected={selected_node or 'none'} "
                f"jobs_on_node={best_job_count if selected_node else 0} "
                f"total_priority={best_total_priority if selected_node else 0}"
            )

            if selected_node and selected_jobs:
                verbose_log(
                    f"exclusive_node_selected pending_job_id={pending_job['job_id']} "
                    f"node={selected_node} partition={partition} "
                    f"to_kill={len(selected_jobs)} total_priority={best_total_priority}"
                )
                nodes_being_cleared.add(selected_node)

                existing_job_ids = {j["job_id"] for j in jobs_to_terminate_by_account[account]}
                for job in selected_jobs:
                    if job["job_id"] not in existing_job_ids:
                        jobs_to_terminate_by_account[account].append(job)
                        existing_job_ids.add(job["job_id"])
                        # Gap 2.1 — record causal intent for each kill
                        intent_by_job_id[job["job_id"]].append(pending_job)
                        logger.info(
                            f"exclusive_kill_decision "
                            f"preemptable_job_id={job['job_id']} "
                            f"pending_job_id={pending_job['job_id']} "
                            f"node={selected_node} partition={partition} "
                            f"preemptable_priority={job.get('priority', '?')}"
                        )
            elif nodes_only_preemptable and not selected_node:
                # Gap 2.3 — all candidate nodes already being cleared
                verbose_log(
                    f"exclusive_cannot_serve pending_job_id={pending_job['job_id']} "
                    f"partition={partition} reason=all_candidate_nodes_already_clearing "
                    f"candidates={len(nodes_only_preemptable)} clearing={len(nodes_being_cleared)}"
                )

    total_jobs = sum(len(jobs) for jobs in jobs_to_terminate_by_account.values())
    if total_jobs > 0:
        logger.info(f"exclusive_job_processing nodes_to_clear={len(nodes_being_cleared)} preemptable_jobs_to_terminate={total_jobs}")

    return dict(jobs_to_terminate_by_account), dict(intent_by_job_id)


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def run_once(
    dry_run: bool,
    verbose: int,
    disable_exclusive_processing: bool,
    disable_grpnodelimit_processing: bool,
    max_jobs_to_terminate: int,
):
    """Run one iteration of the preemptable job management process."""
    start_time = time.time()
    logger.info("slurm_whacker_start dry_run={} verbosity={} exclusive={} grpnodelimit={} max_terminate={}".format(
        dry_run, verbose, not disable_exclusive_processing, not disable_grpnodelimit_processing, max_jobs_to_terminate,
    ))
    try:
        _run_once_inner(dry_run, verbose, disable_exclusive_processing, disable_grpnodelimit_processing, max_jobs_to_terminate, start_time)
    except SlurmCommandError as e:
        logger.error(f"slurm_command_failed error={e} action=skipping_iteration")


def _run_once_inner(
    dry_run: bool,
    verbose: int,
    disable_exclusive_processing: bool,
    disable_grpnodelimit_processing: bool,
    max_jobs_to_terminate: int,
    start_time: float,
):
    clear_scontrol_cache()
    clear_sacctmgr_cache()

    from slurm.nodes import HAS_HOSTLIST
    if not HAS_HOSTLIST:
        verbose_log("Using scontrol for nodelist expansion (consider installing 'python-hostlist' for better performance)")

    pending_jobs_by_account = get_pending_jobs_with_assocgrpnodelimit(
        process_grpnodelimit=not disable_grpnodelimit_processing
    )
    if not pending_jobs_by_account:
        elapsed = time.time() - start_time
        logger.info(f"slurm_whacker_complete status=no_pending_jobs elapsed={elapsed:.2f}s")
        return

    # Batch fetch running-job usage for all pending accounts in one squeue call.
    # Must happen BEFORE filter_pending_jobs_by_account_capacity so check_account_capacity
    # can use the pre-fetched values without issuing per-account squeue calls.
    usage_batch = get_account_usage_batch(set(pending_jobs_by_account.keys()))

    pending_jobs_by_account, capacity_cache = filter_pending_jobs_by_account_capacity(
        pending_jobs_by_account, usage_batch=usage_batch
    )
    if not pending_jobs_by_account:
        elapsed = time.time() - start_time
        logger.info(f"slurm_whacker_complete status=no_actionable_jobs elapsed={elapsed:.2f}s")
        return

    exclusive_jobs_by_account: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    non_exclusive_jobs_by_account: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for account, jobs in pending_jobs_by_account.items():
        for job in jobs:
            if job.get("exclusive", False):
                exclusive_jobs_by_account[account].append(job)
            else:
                non_exclusive_jobs_by_account[account].append(job)

    exclusive_count = sum(len(jobs) for jobs in exclusive_jobs_by_account.values())
    non_exclusive_count = sum(len(jobs) for jobs in non_exclusive_jobs_by_account.values())
    logger.info(f"pending_job_classification exclusive={exclusive_count} non_exclusive={non_exclusive_count}")

    all_pending_jobs = [job for jobs in pending_jobs_by_account.values() for job in jobs]
    display_pending_jobs_summary(all_pending_jobs)

    exclusive_jobs_to_terminate: Dict[str, List[Dict[str, Any]]] = {}
    exclusive_intent: Dict[str, List] = {}
    if exclusive_jobs_by_account and not disable_exclusive_processing:
        exclusive_jobs_to_terminate, exclusive_intent = process_exclusive_pending_jobs(
            dict(exclusive_jobs_by_account), {},
        )

    account_results = []
    preemptable_jobs: List[Dict[str, Any]] = []
    node_mem_info: Dict[str, Dict[str, float]] = {}

    if non_exclusive_jobs_by_account:
        account_nodes = get_nodes_for_pending_jobs(dict(non_exclusive_jobs_by_account))

        if account_nodes:
            preemptable_jobs = get_and_filter_preemptable_jobs(account_nodes, dict(non_exclusive_jobs_by_account)) or []

            if preemptable_jobs:
                all_nodes: Set[str] = set()
                for nodes in account_nodes.values():
                    all_nodes.update(nodes)
                node_mem_info = get_node_memory_info(all_nodes)

                account_results = process_accounts(dict(non_exclusive_jobs_by_account), preemptable_jobs, node_mem_info,
                                                   capacity_cache=capacity_cache)

    for account, jobs_to_terminate in exclusive_jobs_to_terminate.items():
        existing_result = next((r for r in account_results if r["account"] == account), None)

        if existing_result:
            existing_job_ids = {j["job_id"] for j in existing_result["jobs_to_terminate"]}
            for job in jobs_to_terminate:
                if job["job_id"] not in existing_job_ids:
                    existing_result["jobs_to_terminate"].append(job)
            # Gap 2.1 — merge exclusive intent into existing result's intent map
            existing_intent = existing_result.setdefault("jobs_to_terminate_intent", {})
            for job_id, pjs in exclusive_intent.items():
                if job_id not in existing_intent:
                    existing_intent[job_id] = pjs
                else:
                    existing_intent[job_id].extend(pjs)
        else:
            account_results.append({
                "account": account,
                "pending_count": len(exclusive_jobs_by_account.get(account, [])),
                "preemptable_count": len(jobs_to_terminate),
                "jobs_to_terminate": jobs_to_terminate,
                "jobs_to_terminate_intent": exclusive_intent,
                "analysis": None, "limits": None, "usage": None,
                "at_limit": False, "limit_type": None,
            })

    total_jobs_to_terminate = sum(len(r.get("jobs_to_terminate", [])) for r in account_results)
    if not account_results or total_jobs_to_terminate == 0:
        elapsed = time.time() - start_time
        logger.info(f"slurm_whacker_complete status=no_jobs_to_terminate elapsed={elapsed:.2f}s")
        return

    if preemptable_jobs:
        process_facility_consolidation(account_results, preemptable_jobs)

    display_summary(account_results)
    display_consolidated_preemptable_jobs(account_results)
    execute_account_terminations(account_results, dry_run, max_jobs_to_terminate)

    elapsed = time.time() - start_time
    logger.info(f"slurm_whacker_complete status=finished elapsed={elapsed:.2f}s")


@click.command()
@click.option("--dry-run", is_flag=True, help="Show what would be done without actually killing jobs")
@click.option("--verbose", "-v", count=True, help="Increase verbosity: -v for tables, -vv for debug logs")
@click.option("--disable-exclusive-processing", is_flag=True, default=False, help="Disable processing of pending exclusive jobs (enabled by default)")
@click.option("--disable-grpnodelimit-processing", is_flag=True, default=False, help="Disable processing of pending GrpNodeLimit jobs (enabled by default)")
@click.option("--max-jobs-to-terminate", type=int, default=10, help="Maximum number of jobs to terminate per run (default: 10)")
@click.option("--daemonize", "-d", type=int, is_flag=False, flag_value=60, default=None, help="Run continuously, processing jobs at regular intervals (default: 60 seconds)")
def main(
    dry_run: bool,
    verbose: int,
    disable_exclusive_processing: bool,
    disable_grpnodelimit_processing: bool,
    max_jobs_to_terminate: int,
    daemonize: Optional[int],
):
    """Manage preemptable Slurm jobs blocking AssocGrpNodeLimit or Priority pending jobs."""
    setup_logger(verbose)

    if daemonize is not None:
        interval = daemonize
        logger.info(f"slurm_whacker_daemon_start interval={interval}s dry_run={dry_run}")
        iteration = 0
        while True:
            iteration += 1
            logger.info(f"slurm_whacker_daemon_iteration iteration={iteration}")
            try:
                run_once(dry_run, verbose, disable_exclusive_processing, disable_grpnodelimit_processing, max_jobs_to_terminate)
            except Exception as e:
                logger.error(f"slurm_whacker_daemon_error iteration={iteration} error={e}")
            logger.info(f"slurm_whacker_daemon_sleeping interval_sec={interval}")
            time.sleep(interval)
    else:
        run_once(dry_run, verbose, disable_exclusive_processing, disable_grpnodelimit_processing, max_jobs_to_terminate)


if __name__ == "__main__":
    main()
