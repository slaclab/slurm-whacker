"""Slurm node queries: expand_nodelist, get_node_memory_info, get_node_job_statistics."""
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set

from loguru import logger

from helpers import parse_memory_to_gb, parse_gpu_count_from_tres
from logging_utils import trace_log, verbose_log
from slurm.commands import run_command

try:
    import hostlist
    HAS_HOSTLIST = True
except ImportError:
    HAS_HOSTLIST = False

# Cache for nodelist expansions to avoid repeated subprocess calls
_nodelist_cache: Dict[str, List[str]] = {}


def expand_nodelist(nodelist: str) -> List[str]:
    """Expand a Slurm nodelist into individual node names (cached)."""
    if not nodelist or nodelist == "(null)":
        return []

    if nodelist in _nodelist_cache:
        return _nodelist_cache[nodelist]

    if HAS_HOSTLIST:
        try:
            expanded = list(hostlist.expand_hostlist(nodelist))
            _nodelist_cache[nodelist] = expanded
            return expanded
        except Exception as e:
            logger.warning(f"Failed to expand nodelist {nodelist} using hostlist library: {e}, falling back to scontrol")

    cmd = ["scontrol", "show", "hostname", nodelist]
    output = run_command(cmd)

    if not output:
        _nodelist_cache[nodelist] = []
        return []

    expanded = [node.strip() for node in output.split("\n") if node.strip()]
    _nodelist_cache[nodelist] = expanded
    return expanded


def get_node_memory_info(nodes: Set[str]) -> Dict[str, Dict[str, float]]:
    """Get memory information for specified nodes.

    Returns dict mapping node name to
    {'total_mem_gb', 'free_mem_gb', 'allocated_mem_gb', 'partition'}.
    """
    if not nodes:
        return {}

    nodelist = ",".join(sorted(nodes))

    cmd = ["sinfo", "-N", "-h", "-n", nodelist, "-o", "%N|%P"]
    output = run_command(cmd)
    if not output:
        logger.warning("Could not retrieve node partition information")
        return {}

    node_partitions = {}
    for line in output.split("\n"):
        if not line.strip():
            continue
        parts = line.strip().split("|")
        if len(parts) >= 2:
            node_partitions[parts[0]] = parts[1].rstrip("*")

    node_mem_info = {}
    requested_nodes = set(nodes)

    cmd = ["scontrol", "show", "node", "-o"]
    output = run_command(cmd)

    if not output:
        logger.warning("Could not retrieve node memory information")
        return {}

    for line in output.split("\n"):
        if not line.strip():
            continue

        node_name = None
        for field in line.split():
            if field.startswith("NodeName="):
                node_name = field.split("=", 1)[1]
                break

        if not node_name or node_name not in requested_nodes:
            continue

        real_memory = None
        alloc_mem = None

        for field in line.split():
            if field.startswith("RealMemory="):
                try:
                    real_memory = int(field.split("=")[1])
                except (ValueError, IndexError):
                    pass
            elif field.startswith("AllocMem="):
                try:
                    alloc_mem = int(field.split("=")[1])
                except (ValueError, IndexError):
                    pass

        if real_memory is not None and alloc_mem is not None:
            total_mem_gb = float(real_memory) / 1024.0
            allocated_mem_gb = float(alloc_mem) / 1024.0
            node_mem_info[node_name] = {
                "total_mem_gb": total_mem_gb,
                "free_mem_gb": total_mem_gb - allocated_mem_gb,
                "allocated_mem_gb": allocated_mem_gb,
                "partition": node_partitions.get(node_name, "unknown"),
            }
        else:
            logger.warning(f"Could not parse memory info for node {node_name}")

    return node_mem_info


def get_node_job_statistics(nodes: Set[str]) -> Dict[str, Dict]:
    """Get per-node statistics of preemptable vs non-preemptable jobs and resources."""
    from display.formatting import convert_memory_to_gb

    if not nodes:
        return {}

    nodelist = ",".join(sorted(nodes))

    # Query node totals via sinfo
    cmd = [
        "sinfo", "-N", "-h", "-n", nodelist,
        "-o", "%N|%P|%C|%m|%e|%G|%w",
    ]
    output = run_command(cmd)

    node_total_resources: Dict[str, Dict] = {}

    if output:
        for line in output.split("\n"):
            if not line.strip():
                continue
            parts = line.strip().split("|")
            if len(parts) < 7:
                continue

            node_name, partition, cpu_info, total_mem_mb, free_mem_mb, gres, gres_used = parts

            try:
                cpu_parts = cpu_info.split("/")
                total_cpus = int(cpu_parts[3]) if len(cpu_parts) >= 4 else 0
                idle_cpus = int(cpu_parts[1]) if len(cpu_parts) >= 2 else 0
            except (ValueError, IndexError):
                total_cpus = 0
                idle_cpus = 0

            try:
                total_mem_gb = float(total_mem_mb) / 1024.0
                free_mem_gb = float(free_mem_mb) / 1024.0
            except (ValueError, ZeroDivisionError):
                total_mem_gb = 0.0
                free_mem_gb = 0.0

            total_gpus = parse_gpu_count_from_tres(gres if gres != "(null)" else "")
            alloc_gpus = parse_gpu_count_from_tres(gres_used if gres_used != "(null)" else "")
            free_gpus = max(0, total_gpus - alloc_gpus)

            node_total_resources[node_name] = {
                "total_cpus": total_cpus,
                "idle_cpus": idle_cpus,
                "total_mem_gb": total_mem_gb,
                "free_mem_gb": free_mem_gb,
                "total_gpus": total_gpus,
                "alloc_gpus": alloc_gpus,
                "free_gpus": free_gpus,
                "partition": partition,
            }

    cmd = [
        "squeue",
        "--states=RUNNING",
        "--nodelist=" + nodelist,
        "--format=%i|%u|%a|%q|%N|%Q|%t|%C|%m|%b|%P",
        "--noheader",
    ]
    output = run_command(cmd)

    node_stats = {}
    for node in nodes:
        node_info = node_total_resources.get(node, {})
        node_stats[node] = {
            "preemptable_jobs": 0,
            "non_preemptable_jobs": 0,
            "preemptable_resources": {"cpus": 0, "mem_gb": 0.0, "gpus": 0},
            "non_preemptable_resources": {"cpus": 0, "mem_gb": 0.0, "gpus": 0},
            "total_resources": {
                "cpus": node_info.get("total_cpus", 0),
                "mem_gb": node_info.get("total_mem_gb", 0.0),
                "gpus": node_info.get("total_gpus", 0),
            },
            "free_resources": {
                "cpus": node_info.get("idle_cpus", 0),
                "mem_gb": node_info.get("free_mem_gb", 0.0),
                "gpus": node_info.get("free_gpus", 0),
            },
            "partition": node_info.get("partition", ""),
        }

    if not output:
        return node_stats

    jobs_needing_lookup = []
    job_info_map = {}

    for line in output.split("\n"):
        if not line.strip():
            continue
        parts = line.strip().split("|")
        if len(parts) < 11:
            continue

        (job_id, user, account, qos, job_nodelist, priority,
         state, cpus, mem, tres_per_node, partition) = parts

        job_nodes = expand_nodelist(job_nodelist)
        gpu_count = parse_gpu_count_from_tres(tres_per_node)

        try:
            cpus_int = int(cpus)
        except ValueError:
            cpus_int = 1
        mem_gb = parse_memory_to_gb(mem, num_cores=cpus_int)

        is_preemptable = "preempt" in qos.lower()

        job_info_map[job_id] = {
            "nodes": job_nodes,
            "cpus": cpus_int,
            "mem_gb": mem_gb,
            "gpus": gpu_count,
            "is_preemptable": is_preemptable,
            "partition": partition,
        }

        if gpu_count == 0:
            jobs_needing_lookup.append(job_id)

    if jobs_needing_lookup:
        from slurm.jobs import get_alloc_tres_batch
        cmd2 = ["scontrol", "show", "job", "-o"]
        scontrol_out = run_command(cmd2)

        if scontrol_out:
            lookup_set = set(jobs_needing_lookup)
            for line in scontrol_out.split("\n"):
                if not line.strip():
                    continue
                job_id = None
                job_state = None
                for field in line.split():
                    if field.startswith("JobId="):
                        job_id = field.split("=", 1)[1]
                    elif field.startswith("JobState="):
                        job_state = field.split("=", 1)[1]
                    if job_id and job_state:
                        break

                if not job_id or job_id not in lookup_set or job_state != "RUNNING":
                    continue
                if job_id not in job_info_map:
                    continue

                for field in line.split():
                    if field.startswith("AllocTRES="):
                        tres_str = field.split("=", 1)[1]
                        gpus = parse_gpu_count_from_tres(tres_str)
                        if gpus > 0:
                            job_info_map[job_id]["gpus"] = gpus
                        for item in tres_str.split(","):
                            if item.startswith("mem="):
                                gb = parse_memory_to_gb(item.split("=")[1])
                                if gb > 0:
                                    job_info_map[job_id]["mem_gb"] = gb
                        break

    for job_id, job_info in job_info_map.items():
        job_nodes = job_info["nodes"]
        cpus = job_info["cpus"]
        mem_gb = job_info["mem_gb"]
        gpus = job_info["gpus"]
        is_preemptable = job_info["is_preemptable"]
        partition = job_info["partition"]

        num_nodes = len(job_nodes)
        if num_nodes > 0:
            cpus_per_node = cpus / num_nodes
            mem_per_node = mem_gb / num_nodes
            gpus_per_node = gpus / num_nodes

            for node in job_nodes:
                if node in node_stats:
                    if not node_stats[node]["partition"]:
                        node_stats[node]["partition"] = partition

                    if is_preemptable:
                        node_stats[node]["preemptable_jobs"] += 1
                        node_stats[node]["preemptable_resources"]["cpus"] += cpus_per_node
                        node_stats[node]["preemptable_resources"]["mem_gb"] += mem_per_node
                        node_stats[node]["preemptable_resources"]["gpus"] += gpus_per_node
                    else:
                        node_stats[node]["non_preemptable_jobs"] += 1
                        node_stats[node]["non_preemptable_resources"]["cpus"] += cpus_per_node
                        node_stats[node]["non_preemptable_resources"]["mem_gb"] += mem_per_node
                        node_stats[node]["non_preemptable_resources"]["gpus"] += gpus_per_node

    return node_stats
