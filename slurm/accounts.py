"""Slurm account queries: limits, usage, capacity checks, facility pause detection."""
from typing import Any, Dict, Optional

from loguru import logger

from helpers import parse_memory_to_gb, parse_gpu_count_from_tres, parse_account
from logging_utils import trace_log, verbose_log
from slurm.commands import run_command
from slurm.nodes import expand_nodelist
from slurm.jobs import get_alloc_tres_batch


def get_account_limits(account: str) -> Optional[Dict[str, Any]]:
    """Get Slurm account limits from sacctmgr. Returns None if not found."""
    cmd = [
        "sacctmgr",
        "show",
        "assoc",
        f"account={account}",
        "format=Account,Cluster,GrpTRES,GrpNodes,GrpCPUs,GrpMem,MaxTRES,MaxNodes,MaxCPUs",
        "--parsable2",
    ]

    output = run_command(cmd)
    if not output:
        logger.warning(f"No output from sacctmgr for account: {account}")
        return None

    lines = output.strip().split("\n")
    if len(lines) < 2:
        logger.warning(f"No association found for account: {account}")
        return None

    data_line = None
    for line in lines[1:]:
        fields = line.split("|")
        if len(fields) >= 3 and any(fields[i] for i in range(2, len(fields))):
            data_line = line
            break

    if not data_line:
        logger.debug(f"No resource limits found for account: {account}")
        return None

    fields = data_line.split("|")

    # grp_nodes uses None to distinguish "not configured" from "explicitly set to 0".
    # "not configured" (empty field) → None → not paused.
    # "0" (explicit zero) → 0 → facility paused.
    # is_facility_paused() checks grp_nodes == 0, so None correctly means "not paused".
    def _int_or_none(fields, idx):
        return int(fields[idx]) if len(fields) > idx and fields[idx] else None

    def _int_or_zero(fields, idx):
        return int(fields[idx]) if len(fields) > idx and fields[idx] else 0

    result = {
        "account": fields[0] if len(fields) > 0 else "",
        "cluster": fields[1] if len(fields) > 1 else "",
        "grp_tres": fields[2] if len(fields) > 2 else "",
        "grp_nodes": _int_or_none(fields, 3),
        "grp_cpus": _int_or_zero(fields, 4),
        "grp_mem_mb": _int_or_zero(fields, 5),
        "max_tres": fields[6] if len(fields) > 6 else "",
        "max_nodes": _int_or_zero(fields, 7),
        "max_cpus": _int_or_zero(fields, 8),
    }

    parsed_limits = {
        "nodes": result["grp_nodes"] or 0,  # None (not configured) treated as 0 for capacity math
        "cpus": result["grp_cpus"],
        "mem_gb": result["grp_mem_mb"] / 1024.0 if result["grp_mem_mb"] > 0 else 0.0,
        "gpus": 0,
    }

    if result["grp_tres"]:
        for item in result["grp_tres"].split(","):
            if "=" in item:
                key, value = item.split("=", 1)
                key = key.strip()
                value = value.strip()

                if key == "node":
                    try:
                        parsed_limits["nodes"] = int(value)
                    except ValueError:
                        pass
                elif key == "cpu":
                    try:
                        parsed_limits["cpus"] = int(value)
                    except ValueError:
                        pass
                elif key == "mem":
                    gb = parse_memory_to_gb(value)
                    if gb > 0:
                        parsed_limits["mem_gb"] = gb
                elif key == "gres/gpu":
                    try:
                        parsed_limits["gpus"] = int(value)
                    except ValueError:
                        pass

    result["parsed_limits"] = parsed_limits
    result["grp_mem_gb"] = parsed_limits["mem_gb"]
    result["grp_gpus"] = parsed_limits["gpus"]

    return result


def get_account_usage(account: str) -> Optional[Dict[str, Any]]:
    """Get CPU/memory/GPU usage for all running jobs in a Slurm account. Returns None if no jobs."""
    cmd = [
        "squeue",
        "--states=RUNNING",
        f"--account={account}",
        "--format=%i|%u|%a|%q|%N|%Q|%t|%C|%m|%b|%P",
        "--noheader",
    ]

    output = run_command(cmd)
    if not output:
        trace_log(f"No running jobs found for account: {account}")
        return None

    jobs_data = []
    jobs_needing_scontrol = []
    all_nodes = set()

    for line in output.split("\n"):
        if not line.strip():
            continue

        parts = line.strip().split("|")
        if len(parts) < 11:
            logger.warning(f"Skipping malformed line: {line}")
            continue

        (job_id, user, job_account, qos, job_nodelist, priority,
         state, cpus, mem, tres_per_node, partition) = parts

        try:
            cpu_count = int(cpus)
        except ValueError:
            logger.warning(f"Invalid CPU count for job {job_id}: {cpus}")
            cpu_count = 0

        gpu_count = parse_gpu_count_from_tres(tres_per_node)
        job_nodes = expand_nodelist(job_nodelist)
        all_nodes.update(job_nodes)

        job_data = {
            "job_id": job_id, "user": user, "job_account": job_account,
            "qos": qos, "job_nodelist": job_nodelist, "job_nodes": job_nodes,
            "priority": priority, "state": state, "partition": partition,
            "cpu_count": cpu_count, "mem": mem, "gpu_count": gpu_count,
        }
        jobs_data.append(job_data)

        if gpu_count == 0 or mem == "N/A":
            jobs_needing_scontrol.append(job_id)

    alloc_tres_batch = get_alloc_tres_batch(jobs_needing_scontrol) if jobs_needing_scontrol else {}

    jobs = []
    total_cpus = 0
    total_mem_gb = 0.0
    total_gpus = 0

    for job_data in jobs_data:
        job_id = job_data["job_id"]
        gpu_count = job_data["gpu_count"]
        mem = job_data["mem"]
        mem_gb = 0.0

        alloc_tres = alloc_tres_batch.get(job_id)
        if alloc_tres:
            if gpu_count == 0 and alloc_tres["gpus"] > 0:
                gpu_count = alloc_tres["gpus"]
            if alloc_tres["mem_gb"] > 0:
                mem_gb = alloc_tres["mem_gb"]

        if mem_gb == 0.0 and mem and mem != "N/A":
            mem_gb = parse_memory_to_gb(mem, num_cores=job_data["cpu_count"])

        total_cpus += job_data["cpu_count"]
        total_mem_gb += mem_gb
        total_gpus += gpu_count

        jobs.append({
            "job_id": job_id,
            "user": job_data["user"],
            "account": job_data["job_account"],
            "qos": job_data["qos"],
            "nodelist": job_data["job_nodelist"],
            "nodes": list(job_data["job_nodes"]),
            "node_count": len(job_data["job_nodes"]),
            "priority": job_data["priority"],
            "state": job_data["state"],
            "partition": job_data["partition"],
            "cpus": job_data["cpu_count"],
            "mem_gb": mem_gb,
            "gpus": gpu_count,
        })

    result = {
        "account": account,
        "total_jobs": len(jobs),
        "total_cpus": total_cpus,
        "total_mem_gb": total_mem_gb,
        "total_gpus": total_gpus,
        "total_nodes": len(all_nodes),
        "nodes": sorted(all_nodes),
        "jobs": jobs,
    }

    parsed = parse_account(account)
    verbose_log(
        f"account_usage account={parsed.get('facility','?')}:{parsed.get('repo','?')} "
        f"jobs={len(jobs)} cpus={total_cpus} mem_gb={total_mem_gb:.1f} "
        f"gpus={total_gpus} nodes={len(all_nodes)}"
    )

    return result


def get_facility_from_account(account: str) -> str:
    """Extract facility name from account string."""
    parsed = parse_account(account)
    facility = parsed["facility"]
    return facility if facility else account


def is_facility_paused(account: str) -> tuple:
    """Check if a facility is paused (GrpNodes=0 on parent account)."""
    parsed = parse_account(account)
    facility = parsed["facility"]
    cluster = parsed["cluster"]

    parent_account = f"{facility}:_regular_@{cluster}" if cluster else f"{facility}:_regular_"
    parent_limits = get_account_limits(parent_account)

    if parent_limits is None:
        trace_log(f"No parent account found for {account} (tried {parent_account})")
        return (False, None)

    grp_nodes = parent_limits.get("grp_nodes")

    # grp_nodes=None means the field was not configured (empty sacctmgr output) — not paused.
    # grp_nodes=0 means explicitly set to zero — facility is paused.
    if grp_nodes == 0:
        reason = f"Facility '{facility}' is paused (parent account '{parent_account}' has GrpNodes=0)"
        return (True, reason)

    return (False, None)


def check_account_capacity(account: str, pending_job: Dict[str, Any]) -> Dict[str, Any]:
    """Check if an account has capacity to run a pending job. Returns capacity dict."""
    limits = get_account_limits(account)
    if limits is None:
        logger.warning(f"Could not retrieve limits for account {account} - assuming no capacity constraints")
        return {
            "has_capacity": True,
            "limits": None, "usage": None,
            "available": {}, "required": {},
            "blocking_resources": [],
            "reason": "No account limits found - assuming capacity available",
        }

    usage = get_account_usage(account)

    limit_nodes = limits["parsed_limits"]["nodes"]
    limit_cpus = limits["parsed_limits"]["cpus"]
    limit_mem_gb = limits["parsed_limits"]["mem_gb"]
    limit_gpus = limits["parsed_limits"]["gpus"]

    current_nodes = usage["total_nodes"] if usage else 0
    current_cpus = usage["total_cpus"] if usage else 0
    current_mem_gb = usage["total_mem_gb"] if usage else 0.0
    current_gpus = usage["total_gpus"] if usage else 0

    available_nodes = max(0, limit_nodes - current_nodes) if limit_nodes > 0 else float('inf')
    available_cpus = max(0, limit_cpus - current_cpus) if limit_cpus > 0 else float('inf')
    available_mem_gb = max(0.0, limit_mem_gb - current_mem_gb) if limit_mem_gb > 0 else float('inf')
    available_gpus = max(0, limit_gpus - current_gpus) if limit_gpus > 0 else float('inf')

    required_cpus = pending_job.get("cpus", 0)
    if isinstance(required_cpus, str):
        try:
            required_cpus = int(required_cpus)
        except ValueError:
            required_cpus = 0

    required_mem_gb = parse_memory_to_gb(pending_job.get("mem", "0"))

    required_gpus = pending_job.get("gpus", 0)
    if isinstance(required_gpus, str):
        try:
            required_gpus = int(required_gpus)
        except ValueError:
            required_gpus = 0

    required_nodes = 1

    blocking_resources = []
    if limit_cpus > 0 and available_cpus < required_cpus:
        blocking_resources.append("cpus")
    if limit_mem_gb > 0 and available_mem_gb < required_mem_gb:
        blocking_resources.append("memory")
    if limit_gpus > 0 and available_gpus < required_gpus:
        blocking_resources.append("gpus")

    has_capacity = len(blocking_resources) == 0

    return {
        "has_capacity": has_capacity,
        "limits": limits,
        "usage": usage,
        "available": {
            "nodes": available_nodes if available_nodes != float('inf') else "unlimited",
            "cpus": available_cpus if available_cpus != float('inf') else "unlimited",
            "mem_gb": available_mem_gb if available_mem_gb != float('inf') else "unlimited",
            "gpus": available_gpus if available_gpus != float('inf') else "unlimited",
        },
        "required": {
            "nodes": required_nodes,
            "cpus": required_cpus,
            "mem_gb": required_mem_gb,
            "gpus": required_gpus,
        },
        "blocking_resources": blocking_resources,
        "reason": "Account has sufficient capacity for this job" if has_capacity
                  else f"Account at limit for: {', '.join(blocking_resources)}",
    }
