"""Slurm job queries: pending jobs, preemptable jobs, TRES lookups, node lists."""
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set

from loguru import logger

from helpers import (
    parse_memory_to_gb, parse_gpu_count_from_tres, parse_account,
    account_matches_filter,
)
from logging_utils import trace_log
from slurm.commands import run_command
from slurm.nodes import expand_nodelist

# ---------------------------------------------------------------------------
# Cycle-scoped scontrol job cache (#006)
# ---------------------------------------------------------------------------
# `scontrol show job -o` dumps every job on the cluster and is expensive
# (2-10s on a loaded cluster). Multiple callers within one _run_once_inner
# need different fields from the same output. This cache ensures the
# subprocess fires exactly once per cycle.
#
# Keys are job_id strings; values are dicts mapping each bare field name
# (left of first `=`) to its raw string value (right of first `=`).
# e.g. {"12345": {"JobId": "12345", "AllocTRES": "cpu=48,mem=30G", ...}}
#
# An empty result ({}) is NOT treated as a cache hit so that a temporarily
# empty cluster does not permanently suppress the fetch within a cycle.
_scontrol_jobs_cache: Dict[str, Dict[str, str]] = {}


def clear_scontrol_cache() -> None:
    """Clear the cycle-scoped scontrol job cache.

    Must be called at the top of _run_once_inner() and by the test fixture.
    """
    global _scontrol_jobs_cache
    _scontrol_jobs_cache = {}


def _get_scontrol_jobs() -> Dict[str, Dict[str, str]]:
    """Return scontrol show job -o output as a dict keyed by job_id.

    Populates _scontrol_jobs_cache on first call within a cycle; subsequent
    calls return the cached result without a subprocess invocation.

    An empty cluster response ({}) is not cached as a hit — each call
    re-fetches until a non-empty result is stored.

    Returns:
        Dict[job_id, Dict[field_name, raw_value]] — all fields from every
        job's output line. TRES strings (containing `=`) are stored whole,
        e.g. {"AllocTRES": "cpu=48,mem=30G,gres/gpu=2"}.
        Returns {} if scontrol produces no output.
    """
    global _scontrol_jobs_cache
    if _scontrol_jobs_cache:
        return _scontrol_jobs_cache

    output = run_command(["scontrol", "show", "job", "-o"])
    if not output:
        return {}

    result: Dict[str, Dict[str, str]] = {}
    for line in output.split("\n"):
        if not line.strip():
            continue
        fields: Dict[str, str] = {}
        job_id: Optional[str] = None
        for token in line.split():
            if "=" in token:
                key, _, val = token.partition("=")
                fields[key] = val
                if key == "JobId":
                    job_id = val
        if job_id:
            result[job_id] = fields

    _scontrol_jobs_cache = result
    return result


def get_jobs_reqtres(job_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """Get ReqTRES (requested resources + exclusivity) for a list of job IDs."""
    jobs_tres: Dict[str, Dict[str, Any]] = {}
    if not job_ids:
        return jobs_tres

    requested_job_ids = set(job_ids)
    all_jobs = _get_scontrol_jobs()

    for job_id in requested_job_ids:
        fields = all_jobs.get(job_id)
        if not fields:
            continue
        mem_gb = 0.0
        gpus = 0
        exclusive = fields.get("OverSubscribe", "") in ("USER", "NO")
        tres_str = fields.get("ReqTRES", "")
        if tres_str:
            gpus = parse_gpu_count_from_tres(tres_str)
            for item in tres_str.split(","):
                if item.startswith("mem="):
                    gb = parse_memory_to_gb(item.split("=")[1])
                    if gb > 0:
                        mem_gb = gb
        jobs_tres[job_id] = {"gpus": gpus, "mem_gb": mem_gb, "exclusive": exclusive}

    for job_id in job_ids:
        if job_id not in jobs_tres:
            jobs_tres[job_id] = {"gpus": 0, "mem_gb": 0.0, "exclusive": False}

    return jobs_tres


def get_alloc_tres_batch(job_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """Get AllocTRES (allocated resources) for a list of job IDs."""
    jobs_alloc: Dict[str, Dict[str, Any]] = {}
    if not job_ids:
        return jobs_alloc

    requested_job_ids = set(job_ids)
    all_jobs = _get_scontrol_jobs()

    for job_id in requested_job_ids:
        fields = all_jobs.get(job_id)
        if not fields:
            continue
        result: Dict[str, Any] = {"gpus": 0, "mem_gb": 0.0}
        tres_str = fields.get("AllocTRES", "")
        if tres_str:
            result["gpus"] = parse_gpu_count_from_tres(tres_str)
            for item in tres_str.split(","):
                if item.startswith("mem="):
                    gb = parse_memory_to_gb(item.split("=")[1])
                    if gb > 0:
                        result["mem_gb"] = gb
        jobs_alloc[job_id] = result

    for job_id in job_ids:
        if job_id not in jobs_alloc:
            jobs_alloc[job_id] = {"gpus": 0, "mem_gb": 0.0}

    return jobs_alloc


def get_alloc_tres_from_scontrol(job_id: str) -> Dict[str, Any]:
    """DEPRECATED: use get_alloc_tres_batch() for multiple jobs."""
    result = get_alloc_tres_batch([job_id])
    return result.get(job_id, {"gpus": 0, "mem_gb": 0.0})


def get_pending_jobs_with_assocgrpnodelimit(
    process_grpnodelimit: bool = True,
) -> Dict[str, List[Dict[str, str]]]:
    """Get all pending jobs blocked by AssocGrpNodeLimit or (exclusive) Priority, by account."""
    from display.formatting import convert_memory_to_gb

    if process_grpnodelimit:
        trace_log("Querying for pending jobs with AssocGrpNodeLimit or Priority...")
    else:
        trace_log("Querying for pending jobs with Priority only (GrpNodeLimit processing disabled)...")

    cmd = [
        "squeue",
        "--states=PENDING",
        "--format=%i|%u|%a|%t|%r|%q|%P|%C|%m|%b",
        "--noheader",
    ]

    output = run_command(cmd)
    if not output:
        return {}

    pending_jobs_by_account: Dict[str, List[Dict[str, str]]] = defaultdict(list)
    candidate_jobs = []

    for line in output.split("\n"):
        if not line.strip():
            continue

        parts = line.strip().split("|")
        if len(parts) < 10:
            continue

        (job_id, user, account, state, reason, qos, partition, cpus, mem, tres_per_node) = parts

        matches_criteria = False
        priority_candidate = False

        if process_grpnodelimit and "AssocGrpNodeLimit" in reason:
            matches_criteria = True

        if reason == "Priority":
            priority_candidate = True

        if (matches_criteria or priority_candidate) and "preemptable" not in qos.lower():
            gpu_count = parse_gpu_count_from_tres(tres_per_node)
            candidate_jobs.append({
                "job_id": job_id, "user": user, "account": account,
                "state": state, "reason": reason, "qos": qos,
                "partition": partition, "cpus": cpus, "mem": mem,
                "tres_per_node": tres_per_node, "gpu_count": gpu_count,
            })

    if candidate_jobs:
        job_ids = [job["job_id"] for job in candidate_jobs]
        jobs_tres = get_jobs_reqtres(job_ids)
    else:
        jobs_tres = {}

    for job_info in candidate_jobs:
        job_id = job_info["job_id"]
        gpu_count = job_info["gpu_count"]

        req_tres = jobs_tres.get(job_id, {"gpus": 0, "mem_gb": 0.0, "exclusive": False})

        if job_info.get("reason") == "Priority" and not req_tres.get("exclusive", False):
            continue

        if req_tres["mem_gb"] > 0:
            mem_gb = f"{req_tres['mem_gb']:.1f}GB"
        else:
            num_cores = int(job_info["cpus"]) if job_info["cpus"].isdigit() else 1
            mem_gb = convert_memory_to_gb(job_info["mem"], num_cores)

        if req_tres["gpus"] > 0:
            gpu_count = req_tres["gpus"]

        account = job_info["account"]
        pending_jobs_by_account[account].append({
            "job_id": job_id,
            "user": job_info["user"],
            "account": account,
            "state": job_info["state"],
            "reason": job_info["reason"],
            "qos": job_info["qos"],
            "partition": job_info["partition"],
            "cpus": job_info["cpus"],
            "mem": mem_gb,
            "gpus": str(gpu_count),
            "exclusive": req_tres["exclusive"],
        })

    return dict(pending_jobs_by_account)


def get_nodes_by_account(
    accounts: Set[str],
    pending_partitions_by_facility: Optional[Dict[str, Set[str]]] = None,
) -> Dict[str, Set[str]]:
    """Get all nodes used by accounts matching the same facilities."""
    if not accounts:
        return {}

    from slurm.accounts import get_facility_from_account
    facilities = {get_facility_from_account(acc) for acc in accounts}
    trace_log(f"Querying nodes used by facilities: {', '.join(sorted(facilities))}")

    cmd = ["squeue", "--states=RUNNING", "--format=%i|%a|%N|%P", "--noheader"]
    output = run_command(cmd)
    if not output:
        return {}

    matching_jobs = []

    for line in output.split("\n"):
        if not line.strip():
            continue

        parts = line.strip().split("|")
        if len(parts) < 4:
            continue

        job_id, account, nodelist, partition = parts

        if account_matches_filter(account, accounts):
            if pending_partitions_by_facility:
                facility = get_facility_from_account(account)
                allowed_partitions = pending_partitions_by_facility.get(facility, set())
                if partition not in allowed_partitions:
                    continue
            matching_jobs.append((job_id, account, nodelist))

    account_nodes: Dict[str, Set[str]] = defaultdict(set)
    for job_id, account, nodelist in matching_jobs:
        account_nodes[account].update(expand_nodelist(nodelist))

    return dict(account_nodes)


def get_preemptable_jobs_on_nodes(nodes: Set[str]) -> List[Dict[str, str]]:
    """Get all running preemptable jobs on specified nodes."""
    from display.formatting import convert_memory_to_gb

    if not nodes:
        return []

    nodelist = ",".join(sorted(nodes))
    cmd = [
        "squeue", "--states=RUNNING",
        "--nodelist=" + nodelist,
        "--format=%i|%u|%a|%q|%N|%Q|%t|%C|%m|%b|%P",
        "--noheader",
    ]

    output = run_command(cmd)
    if not output:
        return []

    preemptable_jobs_data = []
    jobs_needing_scontrol = []

    for line in output.split("\n"):
        if not line.strip():
            continue
        parts = line.strip().split("|")
        if len(parts) < 11:
            continue

        (job_id, user, account, qos, job_nodelist, priority,
         state, cpus, mem, tres_per_node, partition) = parts

        if "preempt" not in qos.lower():
            continue

        job_nodes = expand_nodelist(job_nodelist)
        gpu_count = parse_gpu_count_from_tres(tres_per_node)

        job_data = {
            "job_id": job_id, "user": user, "account": account, "qos": qos,
            "job_nodelist": job_nodelist, "priority": priority, "state": state,
            "job_nodes": job_nodes, "cpus": cpus, "mem": mem,
            "gpu_count": gpu_count, "partition": partition,
        }
        preemptable_jobs_data.append(job_data)

        if gpu_count == 0:
            jobs_needing_scontrol.append(job_id)

    alloc_tres_batch = get_alloc_tres_batch(jobs_needing_scontrol) if jobs_needing_scontrol else {}

    preemptable_jobs = []
    for job_data in preemptable_jobs_data:
        job_id = job_data["job_id"]
        gpu_count = job_data["gpu_count"]

        alloc_tres = alloc_tres_batch.get(job_id)
        if alloc_tres:
            if alloc_tres["gpus"] > 0:
                gpu_count = alloc_tres["gpus"]
            if alloc_tres["mem_gb"] > 0:
                mem_gb = f"{alloc_tres['mem_gb']:.1f}GB"
            else:
                num_cores = int(job_data["cpus"]) if job_data["cpus"].isdigit() else 1
                mem_gb = convert_memory_to_gb(job_data["mem"], num_cores)
        else:
            num_cores = int(job_data["cpus"]) if job_data["cpus"].isdigit() else 1
            mem_gb = convert_memory_to_gb(job_data["mem"], num_cores)

        preemptable_jobs.append({
            "job_id": job_id,
            "user": job_data["user"],
            "account": job_data["account"],
            "qos": job_data["qos"],
            "nodelist": job_data["job_nodelist"],
            "priority": job_data["priority"],
            "state": job_data["state"],
            "nodes": job_data["job_nodes"],
            "cpus": job_data["cpus"],
            "mem": mem_gb,
            "gpus": str(gpu_count),
            "partition": job_data["partition"],
        })

    return preemptable_jobs


def get_nodes_with_only_preemptable_jobs(partition: str) -> Dict[str, List[Dict[str, Any]]]:
    """Find nodes that have ONLY preemptable jobs running (no regular jobs)."""
    from display.formatting import convert_memory_to_gb

    trace_log(f"Finding nodes with only preemptable jobs on partition {partition}...")

    cmd = [
        "squeue", "--states=RUNNING",
        "--partition=" + partition,
        "--format=%i|%u|%a|%q|%N|%Q|%t|%C|%m|%b|%P",
        "--noheader",
    ]

    output = run_command(cmd)
    if not output:
        return {}

    node_jobs: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    nodes_with_non_preemptable: Set[str] = set()

    for line in output.split("\n"):
        if not line.strip():
            continue
        parts = line.strip().split("|")
        if len(parts) < 11:
            continue

        (job_id, user, account, qos, job_nodelist, priority,
         state, cpus, mem, tres_per_node, job_partition) = parts

        job_nodes = expand_nodelist(job_nodelist)
        is_preemptable = "preempt" in qos.lower()

        for node in job_nodes:
            if is_preemptable:
                gpu_count = parse_gpu_count_from_tres(tres_per_node)
                num_cores = int(cpus) if cpus.isdigit() else 1
                mem_gb = convert_memory_to_gb(mem, num_cores)

                node_jobs[node].append({
                    "job_id": job_id, "user": user, "account": account,
                    "qos": qos, "nodelist": job_nodelist, "priority": priority,
                    "state": state, "nodes": job_nodes, "cpus": cpus,
                    "mem": mem_gb, "gpus": str(gpu_count), "partition": job_partition,
                })
            else:
                nodes_with_non_preemptable.add(node)

    nodes_only_preemptable = {
        node: jobs
        for node, jobs in node_jobs.items()
        if node not in nodes_with_non_preemptable and jobs
    }

    trace_log(f"Found {len(nodes_only_preemptable)} node(s) with only preemptable jobs on partition {partition}")
    return nodes_only_preemptable


def get_partition_counts(nodes: Set[str]) -> Dict[str, int]:
    """Get partition → node count mapping for a set of nodes."""
    if not nodes:
        return {}

    nodelist = ",".join(sorted(nodes))
    cmd = ["sinfo", "-N", "-h", "-n", nodelist, "-o", "%N|%R"]
    output = run_command(cmd)

    partition_counts: Dict[str, int] = {}
    if output:
        for line in output.split("\n"):
            if not line.strip():
                continue
            parts = line.strip().split("|")
            if len(parts) >= 2:
                _, partition = parts
                partition_counts[partition] = partition_counts.get(partition, 0) + 1

    return partition_counts
