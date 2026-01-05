#!/usr/bin/env python3
"""
Slurm Preemptable Job Manager

This script identifies pending jobs blocked by AssocGrpNodeLimit and finds
preemptable jobs that can be killed to free up resources.

Usage:
    python3 kill_preemptable_jobs.py [--dry-run] [--verbose]
"""

import subprocess
import sys
from collections import defaultdict
from typing import Dict, List, Optional, Set

import click
from loguru import logger

# Try to import hostlist library for faster nodelist expansion
try:
    import hostlist

    HAS_HOSTLIST = True
except ImportError:
    HAS_HOSTLIST = False


def setup_logger(verbose: bool = False):
    """Configure loguru logger."""
    logger.remove()  # Remove default handler

    log_level = "DEBUG" if verbose else "INFO"

    # Add handler with custom format
    logger.add(
        sys.stderr,
        format="<cyan>{time:YYYY-MM-DDTHH:mm:ss}</cyan> | <level>{level: <8}</level> | <level>{message}</level>",
        level=log_level,
        colorize=True,
    )


def run_command(cmd: List[str]) -> str:
    """Execute a shell command and return its output."""
    try:
        logger.debug(f"Running command: {' '.join(cmd)}")
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            check=True,
        )
        return result.stdout.strip()
    except subprocess.CalledProcessError as e:
        logger.error(f"Error running command {' '.join(cmd)}: {e}")
        logger.error(f"stderr: {e.stderr}")
        return ""
    except FileNotFoundError:
        logger.critical(f"Command not found: {cmd[0]}")
        logger.critical("Make sure Slurm is installed and in your PATH.")
        sys.exit(1)


def convert_memory_to_gb(mem_str: str) -> str:
    """
    Convert memory string to GB format.

    Args:
        mem_str: Memory string from Slurm (e.g., "30G", "9000M", "16000", "N/A")

    Returns:
        Memory in GB format (e.g., "30.0GB", "9.0GB", "N/A")
    """
    if not mem_str or mem_str == "N/A":
        return "N/A"

    mem_str = mem_str.strip().upper()

    try:
        # Already in GB
        if mem_str.endswith("G"):
            value = float(mem_str[:-1])
            return f"{value:.1f}GB"

        # In MB
        elif mem_str.endswith("M"):
            value = float(mem_str[:-1])
            return f"{value / 1024:.1f}GB"

        # In KB or just number (assume MB)
        elif mem_str.endswith("K"):
            value = float(mem_str[:-1])
            return f"{value / 1024 / 1024:.1f}GB"

        # Plain number (assume MB as Slurm default)
        else:
            value = float(mem_str)
            return f"{value / 1024:.1f}GB"

    except (ValueError, IndexError):
        return mem_str


def parse_account(account: str) -> Dict[str, Optional[str]]:
    """
    Parse Slurm account in format <facility>:<repo> or <facility>:<repo>@<cluster>.

    Args:
        account: Account string to parse

    Returns:
        Dictionary with 'facility', 'repo', and 'cluster' keys
    """
    # Handle format like "fpd:g4sim@milano"
    if "@" in account:
        account_part, cluster = account.split("@", 1)
    else:
        account_part = account
        cluster = None

    # Handle format like "fpd:g4sim"
    if ":" in account_part:
        facility, repo = account_part.split(":", 1)
    else:
        facility = account_part
        repo = None

    return {"facility": facility, "repo": repo, "cluster": cluster, "full": account}


def get_facility_from_account(account: str) -> str:
    """Extract facility name from account string."""
    parsed = parse_account(account)
    return parsed["facility"]


def account_matches_filter(account: str, filter_accounts: Set[str]) -> bool:
    """
    Check if account matches the filter criteria by facility.

    Args:
        account: Account string to check
        filter_accounts: Set of account strings to match against

    Returns:
        True if account's facility matches any filter account's facility
    """
    # Extract facility from the account being checked
    account_facility = get_facility_from_account(account)

    # Check if this facility matches any of the filter account facilities
    for filter_account in filter_accounts:
        filter_facility = get_facility_from_account(filter_account)
        if account_facility == filter_facility:
            logger.debug(
                f"Account '{account}' matches facility filter '{filter_facility}'"
            )
            return True
    return False


def get_jobs_reqtres(job_ids: List[str]) -> Dict[str, Dict[str, any]]:
    """
    Get ReqTRES for specific job IDs.

    Args:
        job_ids: List of job IDs to fetch

    Returns:
        Dictionary mapping job_id to {'gpus': int, 'mem_gb': float}
    """
    jobs_tres = {}

    if not job_ids:
        return jobs_tres

    # Fetch jobs individually (scontrol doesn't support comma-separated job IDs)
    # But we batch the parsing to minimize overhead
    for job_id in job_ids:
        cmd = ["scontrol", "show", "job", job_id, "-o"]
        output = run_command(cmd)

        if not output:
            jobs_tres[job_id] = {"gpus": 0, "mem_gb": 0.0}
            continue

        mem_gb = 0.0
        gpus = 0

        # Parse the one-line format: JobId=123 ... ReqTRES=cpu=4,mem=128G,...
        for field in output.split():
            if field.startswith("ReqTRES="):
                tres_str = field.split("=", 1)[1]
                # Parse TRES string like "cpu=240,mem=937.50G,billing=240"
                for item in tres_str.split(","):
                    if item.startswith("gres/gpu=") and ":" not in item:
                        try:
                            gpus = int(item.split("=")[1])
                        except (ValueError, IndexError):
                            pass
                    elif item.startswith("mem="):
                        try:
                            mem_str = item.split("=")[1]
                            if mem_str.endswith("G"):
                                mem_gb = float(mem_str[:-1])
                            elif mem_str.endswith("M"):
                                mem_gb = float(mem_str[:-1]) / 1024.0
                            elif mem_str.endswith("K"):
                                mem_gb = float(mem_str[:-1]) / 1024.0 / 1024.0
                            else:
                                mem_gb = float(mem_str) / 1024.0
                        except (ValueError, IndexError):
                            pass
                break

        jobs_tres[job_id] = {"gpus": gpus, "mem_gb": mem_gb}

    return jobs_tres


def get_pending_jobs_with_assocgrpnodelimit() -> List[Dict[str, str]]:
    """Get all pending jobs with AssocGrpNodeLimit reason."""
    logger.info("Querying pending jobs with AssocGrpNodeLimit...")

    cmd = [
        "squeue",
        "--states=PENDING",
        "--format=%i|%u|%a|%t|%r|%q|%P|%C|%m|%b",
        "--noheader",
    ]

    output = run_command(cmd)
    if not output:
        return []

    # Collect job IDs that match our criteria first
    candidate_jobs = []
    pending_jobs = []

    for line in output.split("\n"):
        if not line.strip():
            continue

        parts = line.strip().split("|")
        if len(parts) < 10:
            continue

        (
            job_id,
            user,
            account,
            state,
            reason,
            qos,
            partition,
            cpus,
            mem,
            tres_per_node,
        ) = parts

        if "AssocGrpNodeLimit" in reason and "preemptable" not in qos.lower():
            # Parse GPU count from tres_per_node (format: "gpu:type:count" or "N/A")
            gpu_count = 0
            if (
                tres_per_node
                and tres_per_node != "N/A"
                and "gpu:" in tres_per_node.lower()
            ):
                # Extract GPU count from TRES string like "gpu:a100:2" or multiple TRES
                for tres_item in tres_per_node.split(","):
                    if "gpu:" in tres_item.lower():
                        parts_gpu = tres_item.split(":")
                        if len(parts_gpu) >= 3:
                            try:
                                gpu_count = int(parts_gpu[2])
                            except ValueError:
                                gpu_count = 0
                        break

            # Store candidate job info for later ReqTRES lookup
            candidate_jobs.append(
                {
                    "job_id": job_id,
                    "user": user,
                    "account": account,
                    "state": state,
                    "reason": reason,
                    "qos": qos,
                    "partition": partition,
                    "cpus": cpus,
                    "mem": mem,
                    "tres_per_node": tres_per_node,
                    "gpu_count": gpu_count,
                }
            )

    # Now fetch ReqTRES only for the jobs we need
    if candidate_jobs:
        job_ids = [job["job_id"] for job in candidate_jobs]
        logger.debug(f"Fetching ReqTRES data for {len(job_ids)} pending jobs...")
        jobs_tres = get_jobs_reqtres(job_ids)
        logger.debug(f"Retrieved ReqTRES data for {len(jobs_tres)} jobs")
    else:
        jobs_tres = {}

    # Process candidate jobs with ReqTRES data
    for job_info in candidate_jobs:
        job_id = job_info["job_id"]
        gpu_count = job_info["gpu_count"]

        # Look up ReqTRES
        req_tres = jobs_tres.get(job_id, {"gpus": 0, "mem_gb": 0.0})

        # Use ReqTRES memory if available, otherwise fall back to squeue memory
        if req_tres["mem_gb"] > 0:
            mem_gb = f"{req_tres['mem_gb']:.1f}GB"
        else:
            mem_gb = convert_memory_to_gb(job_info["mem"])

        # Use ReqTRES GPU count if available, otherwise use tres_per_node parsing
        if req_tres["gpus"] > 0:
            gpu_count = req_tres["gpus"]

        pending_jobs.append(
            {
                "job_id": job_id,
                "user": job_info["user"],
                "account": job_info["account"],
                "state": job_info["state"],
                "reason": job_info["reason"],
                "qos": job_info["qos"],
                "partition": job_info["partition"],
                "cpus": job_info["cpus"],
                "mem": mem_gb,
                "gpus": str(gpu_count),
            }
        )
        logger.debug(
            f"Found pending job: {job_id} (user={job_info['user']}, account={job_info['account']}, cpus={job_info['cpus']}, mem={mem_gb}, gpus={gpu_count})"
        )

    return pending_jobs


def get_nodes_by_account(accounts: Set[str]) -> Set[str]:
    """
    Get all nodes currently used by accounts matching the same facility.

    Args:
        accounts: Set of account names to match by facility

    Returns:
        Set of node names
    """
    if not accounts:
        return set()

    facilities = {get_facility_from_account(acc) for acc in accounts}
    logger.info(
        f"Querying nodes used by facilities: {', '.join(sorted(facilities))}..."
    )

    cmd = ["squeue", "--states=RUNNING", "--format=%i|%a|%N", "--noheader"]

    output = run_command(cmd)
    if not output:
        return set()

    # First pass: collect unique nodelists to minimize subprocess calls
    unique_nodelists = set()
    matching_jobs = []

    for line in output.split("\n"):
        if not line.strip():
            continue

        parts = line.strip().split("|")
        if len(parts) < 3:
            continue

        job_id, account, nodelist = parts

        if account_matches_filter(account, accounts):
            matching_jobs.append((job_id, account, nodelist))
            unique_nodelists.add(nodelist)

    logger.debug(
        f"Found {len(matching_jobs)} matching jobs with {len(unique_nodelists)} unique nodelists"
    )

    # Second pass: expand unique nodelists (will use cache for duplicates)
    nodes = set()
    for job_id, account, nodelist in matching_jobs:
        expanded_nodes = expand_nodelist(nodelist)
        nodes.update(expanded_nodes)
        facility = get_facility_from_account(account)
        logger.debug(
            f"Job {job_id} (account={account}, facility={facility}) uses nodes: {nodelist}"
        )

    return nodes


# Cache for nodelist expansions to avoid repeated subprocess calls
_nodelist_cache: Dict[str, List[str]] = {}


def expand_nodelist(nodelist: str) -> List[str]:
    """Expand a Slurm nodelist into individual node names.

    Results are cached to avoid repeated subprocess calls for the same nodelist.
    Uses the hostlist library if available for faster pure-Python parsing.
    """
    if not nodelist or nodelist == "(null)":
        return []

    # Check cache first
    if nodelist in _nodelist_cache:
        logger.debug(f"Using cached expansion for nodelist: {nodelist}")
        return _nodelist_cache[nodelist]

    # Use hostlist library if available (much faster - no subprocess)
    if HAS_HOSTLIST:
        try:
            expanded = list(hostlist.expand_hostlist(nodelist))
            _nodelist_cache[nodelist] = expanded
            logger.debug(
                f"Cached expansion (hostlist) for nodelist {nodelist}: {len(expanded)} nodes"
            )
            return expanded
        except Exception as e:
            logger.warning(
                f"Failed to expand nodelist {nodelist} using hostlist library: {e}, falling back to scontrol"
            )

    # Fall back to scontrol subprocess call
    cmd = ["scontrol", "show", "hostname", nodelist]
    output = run_command(cmd)

    if not output:
        _nodelist_cache[nodelist] = []
        return []

    expanded = [node.strip() for node in output.split("\n") if node.strip()]
    _nodelist_cache[nodelist] = expanded
    logger.debug(
        f"Cached expansion (scontrol) for nodelist {nodelist}: {len(expanded)} nodes"
    )

    return expanded


def get_node_memory_info(nodes: Set[str]) -> Dict[str, Dict[str, float]]:
    """
    Get memory information for specified nodes.

    Returns dict mapping node name to {'total_mem_gb': float, 'free_mem_gb': float, 'allocated_mem_gb': float, 'partition': str}
    """
    if not nodes:
        return {}

    logger.info(f"Querying memory availability on {len(nodes)} nodes...")

    # Convert node set to comma-separated list
    nodelist = ",".join(sorted(nodes))

    # Query node memory info: node name, total memory (MB), free memory (MB), partition
    cmd = ["sinfo", "-N", "-h", "-n", nodelist, "-o", "%N|%m|%e|%P"]

    logger.debug(
        f"Running sinfo for nodes: {nodelist[:100]}{'...' if len(nodelist) > 100 else ''}"
    )

    output = run_command(cmd)
    if not output:
        logger.warning("Could not retrieve node memory information")
        return {}

    node_mem_info = {}
    for line in output.split("\n"):
        if not line.strip():
            continue

        parts = line.strip().split("|")
        if len(parts) < 4:
            continue

        node_name, total_mem_mb, free_mem_mb, partition = parts
        # Remove trailing * from partition if present (indicates default partition)
        partition = partition.rstrip("*")

        try:
            total_mem_gb = float(total_mem_mb) / 1024.0
            free_mem_gb = float(free_mem_mb) / 1024.0
            allocated_mem_gb = total_mem_gb - free_mem_gb

            node_mem_info[node_name] = {
                "total_mem_gb": total_mem_gb,
                "free_mem_gb": free_mem_gb,
                "allocated_mem_gb": allocated_mem_gb,
                "partition": partition,
            }
            logger.debug(
                f"Node {node_name}: {total_mem_gb:.1f}GB total, {free_mem_gb:.1f}GB free, {allocated_mem_gb:.1f}GB allocated, partition={partition}"
            )
        except (ValueError, ZeroDivisionError):
            logger.warning(f"Could not parse memory info for node {node_name}")
            continue

    return node_mem_info


def get_alloc_tres_from_scontrol(job_id: str) -> Dict[str, any]:
    """
    Get allocated resources from scontrol show job output by parsing AllocTRES.

    Args:
        job_id: Job ID to query

    Returns:
        Dictionary with 'gpus' (int) and 'mem_gb' (float) from AllocTRES
    """
    cmd = ["scontrol", "show", "job", job_id]
    output = run_command(cmd)

    result = {"gpus": 0, "mem_gb": 0.0}

    if not output:
        return result

    # Look for AllocTRES line
    for line in output.split("\n"):
        line = line.strip()
        if line.startswith("AllocTRES="):
            tres_str = line.split("=", 1)[1]
            # Parse TRES string like "cpu=2,mem=16G,node=1,billing=2,gres/gpu=1,gres/gpu:a100=1"
            for item in tres_str.split(","):
                if item.startswith("gres/gpu=") and ":" not in item:
                    # This is the total GPU count (e.g., "gres/gpu=1")
                    try:
                        result["gpus"] = int(item.split("=")[1])
                    except (ValueError, IndexError):
                        pass
                elif item.startswith("mem="):
                    # Parse memory (e.g., "mem=16G" or "mem=16000M")
                    try:
                        mem_str = item.split("=")[1]
                        # Convert to GB
                        if mem_str.endswith("G"):
                            result["mem_gb"] = float(mem_str[:-1])
                        elif mem_str.endswith("M"):
                            result["mem_gb"] = float(mem_str[:-1]) / 1024.0
                        elif mem_str.endswith("K"):
                            result["mem_gb"] = float(mem_str[:-1]) / 1024.0 / 1024.0
                        else:
                            # Assume MB if no unit
                            result["mem_gb"] = float(mem_str) / 1024.0
                    except (ValueError, IndexError):
                        pass
            break

    return result


def get_preemptable_jobs_on_nodes(nodes: Set[str]) -> List[Dict[str, str]]:
    """Get all running preemptable jobs on specified nodes."""
    if not nodes:
        return []

    # Convert node set to comma-separated list for squeue
    # Note: Tested with 500+ nodes without issues. Linux ARG_MAX is ~128KB,
    # and typical node names are ~15 chars, so we can handle 1000+ nodes easily.
    # Future optimization: Could use scontrol to compress to range notation if needed.
    nodelist = ",".join(sorted(nodes))

    # Use --nodelist filter for server-side filtering (much faster)
    # This makes Slurm do the filtering instead of retrieving all jobs
    # Performance improvement: 10-65x faster depending on cluster size
    cmd = [
        "squeue",
        "--states=RUNNING",
        "--nodelist=" + nodelist,
        "--format=%i|%u|%a|%q|%N|%Q|%t|%C|%m|%b|%P",
        "--noheader",
    ]

    logger.debug(
        f"Running squeue with nodelist filter: {nodelist[:100]}{'...' if len(nodelist) > 100 else ''}"
    )

    output = run_command(cmd)
    if not output:
        return []

    preemptable_jobs = []
    for line in output.split("\n"):
        if not line.strip():
            continue

        parts = line.strip().split("|")
        if len(parts) < 11:
            continue

        (
            job_id,
            user,
            account,
            qos,
            job_nodelist,
            priority,
            state,
            cpus,
            mem,
            tres_per_node,
            partition,
        ) = parts

        # Check if QoS is preemptable (case-insensitive)
        if "preempt" not in qos.lower():
            continue

        # Since we filtered by nodelist in squeue, we know these jobs are on our target nodes
        # Still need to expand nodelist for the job record
        job_nodes = expand_nodelist(job_nodelist)

        # Parse GPU count from tres_per_node (format: "gpu:type:count" or "N/A")
        gpu_count = 0
        if tres_per_node and tres_per_node != "N/A" and "gpu:" in tres_per_node.lower():
            # Extract GPU count from TRES string like "gpu:a100:2" or multiple TRES
            for tres_item in tres_per_node.split(","):
                if "gpu:" in tres_item.lower():
                    parts_gpu = tres_item.split(":")
                    if len(parts_gpu) >= 3:
                        try:
                            gpu_count = int(parts_gpu[2])
                        except ValueError:
                            gpu_count = 0
                    break

        # If tres_per_node didn't have GPU info, query scontrol for accurate count and memory
        alloc_tres = None
        if gpu_count == 0:
            alloc_tres = get_alloc_tres_from_scontrol(job_id)
            gpu_count = alloc_tres["gpus"]

        # Use AllocTRES memory if we queried it, otherwise use the squeue memory
        if alloc_tres and alloc_tres["mem_gb"] > 0:
            mem_gb = f"{alloc_tres['mem_gb']:.1f}GB"
        else:
            mem_gb = convert_memory_to_gb(mem)

        preemptable_jobs.append(
            {
                "job_id": job_id,
                "user": user,
                "account": account,
                "qos": qos,
                "nodelist": job_nodelist,
                "priority": priority,
                "state": state,
                "nodes": job_nodes,
                "cpus": cpus,
                "mem": mem_gb,
                "gpus": str(gpu_count),
                "partition": partition,
            }
        )
        logger.debug(
            f"Found preemptable job: {job_id} (priority={priority}, qos={qos}, partition={partition}, cpus={cpus}, mem={mem_gb}, gpus={gpu_count})"
        )

    return preemptable_jobs


def parse_tres_value(tres_str: str, is_memory: bool = False) -> float:
    """
    Parse TRES value to numeric format.

    Args:
        tres_str: TRES value (e.g., "32", "30.0GB", "150.0GB")
        is_memory: If True, parse as GB, otherwise parse as count

    Returns:
        Numeric value as float
    """
    if not tres_str or tres_str == "N/A":
        return 0.0

    try:
        if is_memory:
            # Memory is already in GB format like "30.0GB"
            if tres_str.endswith("GB"):
                return float(tres_str[:-2])
            return float(tres_str)
        else:
            # CPU or GPU count
            return float(tres_str)
    except (ValueError, AttributeError):
        return 0.0


def calculate_minimum_jobs_needed(
    pending_jobs: List[Dict[str, str]],
    terminatable_jobs: List[Dict[str, str]],
    node_mem_info: Dict[str, Dict[str, float]],
) -> Dict:
    """
    Calculate minimum number of terminatable jobs needed to satisfy pending jobs' resource requirements.
    Since pending jobs run independently, we analyze per-node capacity to determine how many
    pending jobs can start after killing preemptable jobs.

    Args:
        pending_jobs: List of pending jobs with TRES requirements
        terminatable_jobs: Sorted list of terminatable jobs with TRES allocations (each has 'nodes' list)
        node_mem_info: Dictionary mapping node names to memory info (free_mem_gb, etc.)

    Returns:
        Dictionary with analysis results
    """
    # Find the largest pending job requirements (these jobs run independently, not together)
    max_cpus_needed = 0.0
    max_mem_needed = 0.0
    max_gpus_needed = 0

    # Also calculate total to give context
    total_cpus_needed = 0.0
    total_mem_needed = 0.0
    total_gpus_needed = 0

    for job in pending_jobs:
        cpus = parse_tres_value(job.get("cpus", "0"))
        mem = parse_tres_value(job.get("mem", "0"), is_memory=True)
        gpus = int(parse_tres_value(job.get("gpus", "0")))

        max_cpus_needed = max(max_cpus_needed, cpus)
        max_mem_needed = max(max_mem_needed, mem)
        max_gpus_needed = max(max_gpus_needed, gpus)

        total_cpus_needed += cpus
        total_mem_needed += mem
        total_gpus_needed += gpus

    logger.info(f"Pending jobs analysis ({len(pending_jobs)} jobs total):")
    logger.info(
        f"  Largest single job needs: {max_cpus_needed:.0f} CPUs, {max_mem_needed:.1f}GB memory, {max_gpus_needed} GPUs"
    )
    logger.info(
        f"  Total if all ran: {total_cpus_needed:.0f} CPUs, {total_mem_needed:.1f}GB memory, {total_gpus_needed} GPUs"
    )
    logger.info(f"  (Note: Jobs run independently, not all on one node)")

    # For memory analysis, group jobs by node
    jobs_by_node = defaultdict(list)
    for job in terminatable_jobs:
        # Each job has a 'nodes' list with node names it's running on
        job_nodes = job.get("nodes", [])
        for node in job_nodes:
            jobs_by_node[node].append(job)

    # Find best node for memory: considering free memory + memory that could be freed
    best_node_for_mem = None
    best_node_mem_freed = 0.0
    best_node_jobs_needed = []
    max_free_mem = (
        max(node_mem_info[n]["free_mem_gb"] for n in node_mem_info)
        if node_mem_info
        else 0.0
    )
    mem_needed_from_jobs = max_mem_needed - max_free_mem
    memory_already_satisfied = (
        (max_free_mem >= max_mem_needed) if max_mem_needed > 0 else True
    )

    if mem_needed_from_jobs > 0 and node_mem_info:
        logger.info("")
        logger.info(
            "Analyzing per-node memory availability (memory cannot be shared across nodes):"
        )

        for node_name in sorted(jobs_by_node.keys()):
            if node_name not in node_mem_info:
                continue

            free_mem = node_mem_info[node_name]["free_mem_gb"]
            node_jobs = jobs_by_node[node_name]

            # Sort node's jobs by priority (same as global sort)
            node_jobs_sorted = sorted(
                node_jobs,
                key=lambda j: (
                    float(j.get("priority", "0")),
                    0
                    if parse_account(j.get("account", "")).get("repo") == "default"
                    else 1,
                ),
            )

            # Calculate cumulative memory if we kill jobs on this node
            cumulative_mem = 0.0
            jobs_needed_on_node = 0
            for job in node_jobs_sorted:
                cumulative_mem += parse_tres_value(job.get("mem", "0"), is_memory=True)
                jobs_needed_on_node += 1
                if free_mem + cumulative_mem >= max_mem_needed:
                    break

            total_available = free_mem + cumulative_mem

            logger.debug(
                f"  {node_name}: {free_mem:.1f}GB free, {cumulative_mem:.1f}GB from {jobs_needed_on_node} job(s) = {total_available:.1f}GB total"
            )

            if total_available >= max_mem_needed and (
                best_node_for_mem is None
                or jobs_needed_on_node < len(best_node_jobs_needed)
            ):
                best_node_for_mem = node_name
                best_node_mem_freed = cumulative_mem
                best_node_jobs_needed = node_jobs_sorted[:jobs_needed_on_node]

        if best_node_for_mem:
            logger.info(f"  Best node for memory: {best_node_for_mem}")
            logger.info(
                f"    Free: {node_mem_info[best_node_for_mem]['free_mem_gb']:.1f}GB"
            )
            logger.info(
                f"    Need to kill {len(best_node_jobs_needed)} job(s) to free {best_node_mem_freed:.1f}GB"
            )
    elif memory_already_satisfied and node_mem_info:
        # Find which node has the most free memory - this is the best node to use
        best_node_for_mem = max(
            node_mem_info.keys(), key=lambda n: node_mem_info[n]["free_mem_gb"]
        )
        logger.success(
            f"  ✓ Sufficient free memory available on a single node ({max_free_mem:.1f}GB on {best_node_for_mem})! No jobs need to be killed for memory."
        )

    logger.info("")

    # Calculate cumulative CPUs and GPUs (these CAN be aggregated across nodes)
    cumulative_cpus = 0.0
    cumulative_gpus = 0

    min_jobs_needed = 0
    jobs_for_cpu = 0 if max_cpus_needed > 0 else -1  # -1 means "already satisfied"
    # Memory is satisfied if: no memory needed, enough free memory, or we found jobs to kill
    # Use -1 for already satisfied, 0 for not yet met, or count of jobs needed
    if best_node_jobs_needed:
        jobs_for_mem = len(best_node_jobs_needed)
    elif memory_already_satisfied:
        jobs_for_mem = -1  # Already satisfied, no jobs needed
    else:
        jobs_for_mem = 0  # Not yet satisfied
    jobs_for_gpu = 0 if max_gpus_needed > 0 else -1

    # Create set of job IDs that need to be killed for memory
    mem_job_ids = (
        {job["job_id"] for job in best_node_jobs_needed}
        if best_node_jobs_needed
        else set()
    )

    for idx, job in enumerate(terminatable_jobs, 1):
        cumulative_cpus += parse_tres_value(job.get("cpus", "0"))
        cumulative_gpus += int(parse_tres_value(job.get("gpus", "0")))

        # Check if we've met CPU requirement (for largest job)
        if jobs_for_cpu == 0 and cumulative_cpus >= max_cpus_needed:
            jobs_for_cpu = idx

        # Check if we've met GPU requirement (for largest job)
        if jobs_for_gpu == 0 and cumulative_gpus >= max_gpus_needed:
            jobs_for_gpu = idx

        # If all requirements are met, we have our minimum
        # -1 means already satisfied, positive means we found enough jobs, 0 means not yet met
        cpu_met = jobs_for_cpu != 0
        mem_met = jobs_for_mem != 0  # -1 (satisfied) or positive count both work
        gpu_met = jobs_for_gpu != 0

        if cpu_met and mem_met and gpu_met:
            # Memory jobs must be killed together on same node
            # Additional jobs may be needed for CPU/GPU if memory jobs don't provide enough
            # Count resources provided by memory-specific jobs
            mem_jobs_cpus = (
                sum(parse_tres_value(j.get("cpus", "0")) for j in best_node_jobs_needed)
                if best_node_jobs_needed
                else 0.0
            )
            mem_jobs_gpus = (
                sum(
                    int(parse_tres_value(j.get("gpus", "0")))
                    for j in best_node_jobs_needed
                )
                if best_node_jobs_needed
                else 0
            )

            # Do memory jobs alone satisfy all requirements?
            if (
                jobs_for_mem > 0
                and mem_jobs_cpus >= max_cpus_needed
                and mem_jobs_gpus >= max_gpus_needed
            ):
                # Memory jobs provide everything we need
                min_jobs_needed = jobs_for_mem
            else:
                # Need additional jobs beyond memory jobs for CPU/GPU
                min_jobs_needed = max(
                    jobs_for_cpu if jobs_for_cpu > 0 else 0,
                    jobs_for_mem if jobs_for_mem > 0 else 0,
                    jobs_for_gpu if jobs_for_gpu > 0 else 0,
                )
            break

    # If we didn't meet all requirements, we need all jobs (and may still be insufficient)
    if min_jobs_needed == 0:
        min_jobs_needed = len(terminatable_jobs)
        if jobs_for_cpu == 0:
            jobs_for_cpu = len(terminatable_jobs)
        if jobs_for_mem == 0:
            jobs_for_mem = len(terminatable_jobs)
        if jobs_for_gpu == 0:
            jobs_for_gpu = len(terminatable_jobs)

    # Convert -1 back to display value (0 means resource was already satisfied)
    display_jobs_for_cpu = jobs_for_cpu if jobs_for_cpu >= 0 else 0
    display_jobs_for_mem = jobs_for_mem if jobs_for_mem >= 0 else 0
    display_jobs_for_gpu = jobs_for_gpu if jobs_for_gpu >= 0 else 0

    # Check if we have insufficient resources
    max_free_mem = (
        max(node_mem_info[n]["free_mem_gb"] for n in node_mem_info)
        if node_mem_info
        else 0.0
    )
    insufficient_cpus = cumulative_cpus < max_cpus_needed
    insufficient_mem = (
        (best_node_mem_freed + max_free_mem < max_mem_needed)
        if max_mem_needed > 0
        else False
    )
    insufficient_gpus = cumulative_gpus < max_gpus_needed

    return {
        "min_jobs_needed": min_jobs_needed,
        "jobs_for_cpu": display_jobs_for_cpu,
        "jobs_for_mem": display_jobs_for_mem,
        "jobs_for_gpu": display_jobs_for_gpu,
        "total_cpus_needed": max_cpus_needed,
        "total_mem_needed": max_mem_needed,
        "total_gpus_needed": max_gpus_needed,
        "cumulative_cpus_at_min": cumulative_cpus,
        "cumulative_mem_at_min": best_node_mem_freed,
        "cumulative_gpus_at_min": cumulative_gpus,
        "insufficient_cpus": insufficient_cpus,
        "insufficient_mem": insufficient_mem,
        "insufficient_gpus": insufficient_gpus,
        "free_mem_available": max_free_mem,
        "mem_needed_from_jobs": max(0, max_mem_needed - max_free_mem),
        "mem_job_ids": mem_job_ids,  # IDs of jobs that must be killed for memory
        "best_node_for_mem": best_node_for_mem,
    }


def sort_jobs_by_priority(jobs: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """
    Sort jobs by priority (ascending - lower priority first),
    then prefer 'default' repo jobs.
    """

    def get_sort_key(job):
        # Primary: priority (lower first)
        try:
            priority = int(job["priority"])
        except (ValueError, KeyError):
            priority = float("inf")

        # Secondary: prefer 'default' repo (0 = default, 1 = other)
        account = job.get("account", "")
        parsed = parse_account(account)
        repo = parsed.get("repo", "")
        is_default = 0 if repo == "default" else 1

        return (priority, is_default)

    return sorted(jobs, key=get_sort_key)


def kill_job(job_id: str) -> bool:
    """Kill a Slurm job."""
    cmd = ["scancel", job_id]
    try:
        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        return True
    except subprocess.CalledProcessError as e:
        stderr_msg = e.stderr.decode() if e.stderr else "Unknown error"
        logger.error(f"Failed to cancel job {job_id}: {stderr_msg}")
        return False


def get_partition_counts(nodes: Set[str]) -> Dict[str, int]:
    """
    Get partition counts for specified nodes.

    Args:
        nodes: Set of node names

    Returns:
        Dictionary mapping partition name to count of nodes
    """
    if not nodes:
        return {}

    nodelist = ",".join(sorted(nodes))
    cmd = ["sinfo", "-N", "-h", "-n", nodelist, "-o", "%N|%R"]
    output = run_command(cmd)

    partition_counts = {}
    if output:
        for line in output.split("\n"):
            if not line.strip():
                continue
            parts = line.strip().split("|")
            if len(parts) >= 2:
                _, partition = parts
                partition_counts[partition] = partition_counts.get(partition, 0) + 1

    return partition_counts


def display_pending_jobs_table(pending_jobs: List[Dict]) -> None:
    """Display pending jobs in a formatted table."""
    logger.info(f"Found {len(pending_jobs)} pending job(s) with AssocGrpNodeLimit:")

    header = f"{'#':<4} {'Job ID':<14} {'User':<10} {'Account':<30} {'Facility':<10} {'Repo':<12} {'CPUs':<5} {'Mem':<8} {'GPUs':<5} {'Partition':<12} {'QoS'}"
    logger.info(header)
    logger.info("-" * 140)

    for idx, job in enumerate(pending_jobs, 1):
        parsed = parse_account(job["account"])
        facility = parsed["facility"]
        repo = parsed["repo"] or "N/A"

        # Truncate account if too long
        account = job["account"]
        if len(account) > 30:
            account = account[:27] + "..."

        # Truncate partition and qos if too long
        partition = job["partition"]
        if len(partition) > 12:
            partition = partition[:9] + "..."

        qos = job["qos"]
        if len(qos) > 15:
            qos = qos[:12] + "..."

        # Get TRES info
        cpus = job.get("cpus", "N/A")
        mem = job.get("mem", "N/A")
        gpus = job.get("gpus", "0")

        line = f"{idx:<4} {job['job_id']:<14} {job['user']:<10} {account:<30} {facility:<10} {repo:<12} {cpus:<5} {mem:<8} {gpus:<5} {partition:<12} {qos}"
        logger.info(line)

    logger.info("")


def display_node_memory_info(
    node_mem_info: Dict, pending_partitions: Set[str]
) -> float:
    """
    Display node memory availability information.

    Returns:
        max_free_mem_per_node: Maximum free memory available on a single node
    """
    # Filter node_mem_info to only include nodes on the same partition(s) as pending jobs
    if node_mem_info:
        node_mem_info = {
            node: info
            for node, info in node_mem_info.items()
            if info["partition"] in pending_partitions
        }

        if not node_mem_info:
            logger.warning(
                "No nodes found on the same partition(s) as pending jobs after memory query filtering"
            )
            return 0.0

    if node_mem_info:
        # Memory is per-node and can't be shared across nodes
        # Find the node with the most free memory (best case for single job)
        max_free_mem_per_node = max(
            info["free_mem_gb"] for info in node_mem_info.values()
        )

        # Also calculate totals for informational purposes
        total_free_mem = sum(info["free_mem_gb"] for info in node_mem_info.values())
        total_allocated_mem = sum(
            info["allocated_mem_gb"] for info in node_mem_info.values()
        )
        total_node_mem = sum(info["total_mem_gb"] for info in node_mem_info.values())

        logger.info("")
        logger.info("=" * 70)
        logger.info("NODE MEMORY AVAILABILITY")
        logger.info("=" * 70)
        logger.info(
            f"Total memory across {len(node_mem_info)} nodes: {total_node_mem:.1f}GB"
        )
        logger.info(
            f"  Allocated to jobs: {total_allocated_mem:.1f}GB ({total_allocated_mem / total_node_mem * 100:.1f}%)"
        )
        logger.info(
            f"  Free (available):  {total_free_mem:.1f}GB ({total_free_mem / total_node_mem * 100:.1f}%)"
        )
        logger.info(
            f"  Max free on single node: {max_free_mem_per_node:.1f}GB (memory cannot be shared across nodes)"
        )
        return max_free_mem_per_node
    else:
        logger.warning(
            "Could not determine node memory availability - proceeding with caution"
        )
        return 0.0


def display_candidate_jobs_table(sorted_jobs: List[Dict]) -> None:
    """Display jobs being considered for termination in a formatted table."""
    logger.info("")
    logger.info("=" * 70)
    logger.info("JOBS BEING CONSIDERED FOR TERMINATION")
    logger.info("=" * 70)
    logger.info(
        f"After all filtering, {len(sorted_jobs)} job(s) are candidates for termination:"
    )
    logger.info("")

    # Display condensed list
    header = f"{'#':<4} {'Job ID':<14} {'User':<10} {'Account':<30} {'Facility':<10} {'Repo':<12} {'Priority':<8} {'CPUs':<5} {'Mem':<8} {'GPUs':<5} {'Partition':<10} {'QoS':<15}"
    logger.info(header)
    logger.info("-" * 150)

    for idx, job in enumerate(sorted_jobs, 1):
        parsed = parse_account(job["account"])
        facility = parsed["facility"]
        repo = parsed["repo"] or "N/A"

        # Truncate fields if too long
        account = job["account"]
        if len(account) > 30:
            account = account[:27] + "..."

        partition_name = job.get("partition", "N/A")
        if len(partition_name) > 10:
            partition_name = partition_name[:7] + "..."

        qos_name = job.get("qos", "N/A")
        if len(qos_name) > 15:
            qos_name = qos_name[:12] + "..."

        cpus = job.get("cpus", "N/A")
        mem = job.get("mem", "N/A")
        gpus = job.get("gpus", "0")

        line = f"{idx:<4} {job['job_id']:<14} {job['user']:<10} {account:<30} {facility:<10} {repo:<12} {job['priority']:<8} {cpus:<5} {mem:<8} {gpus:<5} {partition_name:<10} {qos_name:<15}"
        logger.info(line)

    logger.info("")


def display_resource_analysis(analysis: Dict) -> None:
    """Display resource requirements analysis results."""
    logger.info("=" * 70)
    logger.info("RESOURCE REQUIREMENTS ANALYSIS")
    logger.info("=" * 70)

    logger.info(
        f"Minimum jobs to terminate: {analysis['min_jobs_needed']} of total candidates"
    )
    logger.info(f"  To satisfy CPU requirement:    {analysis['jobs_for_cpu']} jobs")
    logger.info(f"  To satisfy Memory requirement: {analysis['jobs_for_mem']} jobs")
    logger.info(f"  To satisfy GPU requirement:    {analysis['jobs_for_gpu']} jobs")
    logger.info("")
    logger.info(f"Resources freed by terminating {analysis['min_jobs_needed']} jobs:")

    # Check and display each resource with warning if insufficient
    if analysis["insufficient_cpus"]:
        logger.warning(
            f"  CPUs:   {analysis['cumulative_cpus_at_min']:.0f} (need {analysis['total_cpus_needed']:.0f}) ⚠️  INSUFFICIENT"
        )
    else:
        logger.info(
            f"  CPUs:   {analysis['cumulative_cpus_at_min']:.0f} (need {analysis['total_cpus_needed']:.0f})"
        )

    # Display memory accounting (per-node basis)
    total_mem_freed = analysis["cumulative_mem_at_min"] + analysis["free_mem_available"]

    if analysis["best_node_for_mem"]:
        logger.info(
            f"  Memory:   {total_mem_freed:.1f}GB / {analysis['total_mem_needed']:.1f}GB needed (on node {analysis['best_node_for_mem']})"
        )
    elif analysis["insufficient_mem"]:
        logger.warning(
            f"  Memory: {analysis['cumulative_mem_at_min']:.1f}GB from jobs + {analysis['free_mem_available']:.1f}GB free = {total_mem_freed:.1f}GB (need {analysis['total_mem_needed']:.1f}GB) ⚠️  INSUFFICIENT"
        )
    else:
        if analysis["free_mem_available"] > 0:
            logger.info(
                f"  Memory: {analysis['cumulative_mem_at_min']:.1f}GB from jobs + {analysis['free_mem_available']:.1f}GB free = {total_mem_freed:.1f}GB (need {analysis['total_mem_needed']:.1f}GB)"
            )
        else:
            logger.info(
                f"  Memory: {analysis['cumulative_mem_at_min']:.1f}GB (need {analysis['total_mem_needed']:.1f}GB)"
            )

    if analysis["insufficient_gpus"]:
        logger.warning(
            f"  GPUs:   {analysis['cumulative_gpus_at_min']} (need {analysis['total_gpus_needed']}) ⚠️  INSUFFICIENT"
        )
    else:
        logger.info(
            f"  GPUs:   {analysis['cumulative_gpus_at_min']} (need {analysis['total_gpus_needed']})"
        )

    logger.info("")

    # Display overall warning if any resource is insufficient
    if (
        analysis["insufficient_cpus"]
        or analysis["insufficient_mem"]
        or analysis["insufficient_gpus"]
    ):
        # Build a condensed warning message
        issues = []
        if analysis["insufficient_mem"]:
            total_mem_available = (
                analysis["cumulative_mem_at_min"] + analysis["free_mem_available"]
            )
            issues.append(
                f"Memory: need {analysis['total_mem_needed']:.1f}GB, can only free {total_mem_available:.1f}GB"
            )
        if analysis["insufficient_cpus"]:
            issues.append(
                f"CPUs: need {analysis['total_cpus_needed']:.0f}, can only free {analysis['cumulative_cpus_at_min']:.0f}"
            )
        if analysis["insufficient_gpus"]:
            issues.append(
                f"GPUs: need {analysis['total_gpus_needed']}, can only free {analysis['cumulative_gpus_at_min']}"
            )

        logger.warning(
            f"⚠️  WARNING: Insufficient resources even after killing all preemptable jobs! {' | '.join(issues)}"
        )
        logger.info("")


def select_jobs_to_terminate(sorted_jobs: List[Dict], analysis: Dict) -> List[Dict]:
    """
    Select which jobs to terminate based on resource requirements.

    Returns:
        List of jobs to terminate
    """
    jobs_to_terminate = []
    mem_job_ids = analysis.get("mem_job_ids", set())

    # First, add all jobs needed for memory (these MUST be killed together on same node)
    mem_jobs = []
    for job in sorted_jobs:
        if job["job_id"] in mem_job_ids:
            mem_jobs.append(job)
            jobs_to_terminate.append(job)

    # Check if memory jobs alone satisfy all requirements
    if mem_jobs:
        mem_jobs_cpus = sum(parse_tres_value(j.get("cpus", "0")) for j in mem_jobs)
        mem_jobs_gpus = sum(int(parse_tres_value(j.get("gpus", "0"))) for j in mem_jobs)

        if (
            mem_jobs_cpus >= analysis["total_cpus_needed"]
            and mem_jobs_gpus >= analysis["total_gpus_needed"]
        ):
            # Memory jobs provide everything - don't add more
            logger.debug(
                f"Memory jobs on {analysis['best_node_for_mem']} provide sufficient CPU/GPU resources"
            )
        else:
            # Need additional jobs for CPU/GPU (prefer same node if possible)
            best_node = analysis.get("best_node_for_mem")

            # First try to add more jobs from the same node
            for job in sorted_jobs:
                if (
                    job["job_id"] not in mem_job_ids
                    and len(jobs_to_terminate) < analysis["min_jobs_needed"]
                    and best_node
                    and best_node in job.get("nodes", [])
                ):
                    jobs_to_terminate.append(job)

            # If still need more, add from any node
            for job in sorted_jobs:
                if (
                    job["job_id"] not in mem_job_ids
                    and len(jobs_to_terminate) < analysis["min_jobs_needed"]
                ):
                    jobs_to_terminate.append(job)
    else:
        # No memory jobs needed (memory already satisfied or not required)
        cpus_needed = analysis["total_cpus_needed"]
        gpus_needed = analysis["total_gpus_needed"]

        # Group jobs by node to find if any single node can satisfy all requirements
        jobs_by_node = defaultdict(list)
        for job in sorted_jobs:
            for node in job.get("nodes", []):
                jobs_by_node[node].append(job)

        # Try to find a single node that can satisfy all requirements
        best_single_node = None
        best_single_node_jobs = []
        min_jobs_on_single_node = float("inf")

        for node, node_jobs in jobs_by_node.items():
            # Remove duplicates while preserving order
            seen = set()
            unique_node_jobs = []
            for job in node_jobs:
                if job["job_id"] not in seen:
                    seen.add(job["job_id"])
                    unique_node_jobs.append(job)

            # Sort jobs on this node by priority (lowest first)
            node_jobs_sorted = sorted(
                unique_node_jobs,
                key=lambda j: (
                    float(j.get("priority", "0")),
                    0
                    if parse_account(j.get("account", "")).get("repo") == "default"
                    else 1,
                ),
            )

            # Calculate cumulative resources from jobs on this node
            cumulative_cpus = 0.0
            cumulative_gpus = 0
            jobs_needed = []

            for job in node_jobs_sorted:
                cumulative_cpus += parse_tres_value(job.get("cpus", "0"))
                cumulative_gpus += int(parse_tres_value(job.get("gpus", "0")))
                jobs_needed.append(job)

                # Check if this node alone can satisfy all requirements
                if cumulative_cpus >= cpus_needed and cumulative_gpus >= gpus_needed:
                    if len(jobs_needed) < min_jobs_on_single_node:
                        best_single_node = node
                        best_single_node_jobs = jobs_needed.copy()
                        min_jobs_on_single_node = len(jobs_needed)
                    break

        # If we found a single node that can satisfy all requirements, use only those jobs
        if best_single_node:
            jobs_to_terminate.extend(best_single_node_jobs)
            logger.info(
                f"Optimized: All requirements satisfied by killing {len(best_single_node_jobs)} job(s) on single node {best_single_node} (avoiding waste)"
            )
        else:
            # No single node can satisfy requirements, fall back to multi-node approach
            best_node = analysis.get("best_node_for_mem")

            if best_node:
                logger.debug(
                    f"No single node with preemptable jobs can satisfy requirements, using multi-node approach starting with {best_node}"
                )
                # First, add jobs from the node with most free memory
                for job in sorted_jobs:
                    if len(jobs_to_terminate) < analysis[
                        "min_jobs_needed"
                    ] and best_node in job.get("nodes", []):
                        jobs_to_terminate.append(job)

            # Add more jobs from any node until we reach min_jobs_needed
            for job in sorted_jobs:
                if (
                    job not in jobs_to_terminate
                    and len(jobs_to_terminate) < analysis["min_jobs_needed"]
                ):
                    jobs_to_terminate.append(job)

    return jobs_to_terminate


def display_termination_summary(jobs_to_terminate: List[Dict], analysis: Dict) -> None:
    """Display summary of jobs to be terminated."""
    from collections import Counter

    user_counts = Counter(job["user"] for job in jobs_to_terminate)
    facility_counts = Counter(
        get_facility_from_account(job["account"]) for job in jobs_to_terminate
    )
    account_counts = Counter(job["account"] for job in jobs_to_terminate)
    mem_job_ids = analysis.get("mem_job_ids", set())

    logger.info("=" * 70)
    logger.info("TERMINATABLE JOBS SUMMARY (Minimum Set)")
    logger.info("=" * 70)
    logger.info(f"Jobs to be killed: {len(jobs_to_terminate)} total preemptable jobs")
    if mem_job_ids:
        logger.info(
            f"  → {len(mem_job_ids)} job(s) on node {analysis['best_node_for_mem']} (needed for memory)"
        )
        logger.info(
            f"  → {len(jobs_to_terminate) - len(mem_job_ids)} additional job(s) (for CPU/GPU requirements)"
        )
    logger.info("")

    logger.info("Breakdown by Facility:")
    for facility, count in sorted(facility_counts.items(), key=lambda x: (-x[1], x[0])):
        logger.info(f"  {facility:<20} {count:>3} job(s)")
    logger.info("")

    logger.info("Breakdown by User:")
    for user, count in sorted(user_counts.items(), key=lambda x: (-x[1], x[0])):
        logger.info(f"  {user:<20} {count:>3} job(s)")
    logger.info("")

    logger.info("Breakdown by Account:")
    for account, count in sorted(account_counts.items(), key=lambda x: (-x[1], x[0])):
        facility = get_facility_from_account(account)
        logger.info(f"  {account:<35} {count:>3} job(s) (facility: {facility})")
    logger.info("")


def display_all_jobs_with_status(
    sorted_jobs: List[Dict], jobs_to_terminate: List[Dict]
) -> None:
    """Display all jobs with their termination status."""
    logger.info("=" * 70)
    logger.info("ALL TERMINATABLE JOBS (Sorted by Priority)")
    logger.info("=" * 70)
    logger.info(f"Total preemptable jobs: {len(sorted_jobs)}")
    logger.info(f"  → WILL BE KILLED: {len(jobs_to_terminate)} jobs (marked with ★)")
    logger.info(
        f"  → PRESERVED:      {len(sorted_jobs) - len(jobs_to_terminate)} jobs (marked with ○)"
    )
    logger.info("")

    # Print header
    header = f"{'Status':<7} {'#':<4} {'Job ID':<14} {'User':<10} {'Account':<30} {'Facility':<10} {'Repo':<12} {'Priority':<8} {'CPUs':<5} {'Mem':<8} {'GPUs':<5} {'Partition':<10} {'Nodes':<5} {'Nodelist'}"
    logger.info(header)
    logger.info("-" * 170)

    # Create a set of job IDs that will be killed for fast lookup
    jobs_to_kill_ids = {job["job_id"] for job in jobs_to_terminate}

    for idx, job in enumerate(sorted_jobs, 1):
        parsed = parse_account(job["account"])
        facility = parsed["facility"]
        repo = parsed["repo"] or "N/A"
        node_count = len(job["nodes"])

        # Truncate account and nodelist if too long
        account = job["account"]
        if len(account) > 30:
            account = account[:27] + "..."

        nodelist = job["nodelist"]
        if len(nodelist) > 20:
            nodelist = nodelist[:17] + "..."

        # Get TRES info
        cpus = job.get("cpus", "N/A")
        mem = job.get("mem", "N/A")
        gpus = job.get("gpus", "0")

        # Determine status marker
        if job["job_id"] in jobs_to_kill_ids:
            status = "★ KILL"
        else:
            status = "○ KEEP"

        # Get partition info
        partition_name = job.get("partition", "N/A")
        if len(partition_name) > 10:
            partition_name = partition_name[:7] + "..."

        line = f"{status:<7} {idx:<4} {job['job_id']:<14} {job['user']:<10} {account:<30} {facility:<10} {repo:<12} {job['priority']:<8} {cpus:<5} {mem:<8} {gpus:<5} {partition_name:<10} {node_count:<5} {nodelist}"

        # Use different log level for visual distinction
        if job["job_id"] in jobs_to_kill_ids:
            logger.warning(line)
        else:
            logger.info(line)

    logger.info("")


def display_preserved_jobs_summary(sorted_jobs: List[Dict], analysis: Dict) -> None:
    """Display summary of preserved jobs."""
    from collections import Counter

    remaining_jobs = sorted_jobs[analysis["min_jobs_needed"] :]
    if remaining_jobs:
        preserved_user_counts = Counter(job["user"] for job in remaining_jobs)
        preserved_facility_counts = Counter(
            get_facility_from_account(job["account"]) for job in remaining_jobs
        )

        logger.info("=" * 70)
        logger.info("PRESERVED JOBS SUMMARY")
        logger.info("=" * 70)
        logger.info(
            f"{len(remaining_jobs)} jobs will be preserved (have sufficient resources after minimum terminations)"
        )
        logger.info("")

        logger.info("Preserved by Facility:")
        for facility, count in sorted(
            preserved_facility_counts.items(), key=lambda x: (-x[1], x[0])
        ):
            logger.info(f"  {facility:<20} {count:>3} job(s)")
        logger.info("")

        logger.info("Preserved by User:")
        for user, count in sorted(
            preserved_user_counts.items(), key=lambda x: (-x[1], x[0])
        ):
            logger.info(f"  {user:<20} {count:>3} job(s)")
        logger.info("")


def execute_job_termination(
    jobs_to_terminate: List[Dict],
    sorted_jobs: List[Dict],
    analysis: Dict,
    dry_run: bool,
) -> None:
    """Execute or simulate job termination."""
    remaining_jobs = sorted_jobs[analysis["min_jobs_needed"] :]

    if dry_run:
        logger.warning("=" * 70)
        logger.warning("DRY-RUN MODE: Would cancel the minimum set of jobs:")
        logger.warning("=" * 70)
        for idx, job in enumerate(jobs_to_terminate, 1):
            facility = get_facility_from_account(job["account"])
            logger.warning(
                f"  [{idx}] Job {job['job_id']}: user={job['user']}, facility={facility}, account={job['account']}, priority={job['priority']}"
            )
        logger.warning(
            f"This will kill {len(jobs_to_terminate)} of {len(sorted_jobs)} preemptable jobs (minimum needed). Run without --dry-run to actually cancel these jobs."
        )
    else:
        logger.info("=" * 70)
        logger.info("Proceeding to cancel preemptable jobs...")
        logger.info("=" * 70)

        success_count = 0
        fail_count = 0

        for idx, job in enumerate(jobs_to_terminate, 1):
            facility = get_facility_from_account(job["account"])

            if kill_job(job["job_id"]):
                logger.success(
                    f"[{idx}/{len(jobs_to_terminate)}] ✓ Canceled job {job['job_id']}: user={job['user']}, account={job['account']} (facility={facility}), priority={job['priority']}, nodes={len(job['nodes'])}"
                )
                success_count += 1
            else:
                logger.error(
                    f"[{idx}/{len(jobs_to_terminate)}] ✗ Failed to cancel job {job['job_id']}: user={job['user']}, account={job['account']} (facility={facility}), priority={job['priority']}, nodes={len(job['nodes'])}"
                )
                fail_count += 1

        logger.info("=" * 70)
        logger.success(
            f"FINAL SUMMARY: {success_count} job(s) canceled successfully, {fail_count} failed"
        )
        logger.info(
            f"Preserved: {len(remaining_jobs)} preemptable jobs were not killed"
        )
        logger.info("=" * 70)


@click.command()
@click.option(
    "--dry-run",
    is_flag=True,
    help="Show what would be done without actually killing jobs",
)
@click.option("--verbose", "-v", is_flag=True, help="Enable verbose debug logging")
def main(dry_run: bool, verbose: bool):
    """
    Manage preemptable Slurm jobs blocking AssocGrpNodeLimit pending jobs.

    This tool identifies pending jobs that are blocked due to AssocGrpNodeLimit
    and finds preemptable jobs that can be terminated to free up resources.

    Account Format: Accounts are expected in format <facility>:<repo> or <facility>:<repo>@<cluster>

    Jobs are matched by facility only, which allows managing resources across all repos
    within the same facility.
    """
    setup_logger(verbose)

    # Log nodelist expansion method
    if not HAS_HOSTLIST:
        logger.debug(
            "Using scontrol for nodelist expansion (consider installing 'python-hostlist' for better performance)"
        )

    # Step 1: Get pending jobs with AssocGrpNodeLimit
    pending_jobs = get_pending_jobs_with_assocgrpnodelimit()

    if not pending_jobs:
        logger.success("No pending non-preemptable jobs with AssocGrpNodeLimit found.")
        return

    # Step 2: Display pending jobs
    display_pending_jobs_table(pending_jobs)

    # Step 3: Get accounts/facilities and nodes
    accounts = {job["account"] for job in pending_jobs}
    facilities = {get_facility_from_account(acc) for acc in accounts}

    nodes = get_nodes_by_account(accounts)

    if not nodes:
        logger.warning(
            "No nodes currently in use facilities/accounts for pending jobs."
        )
        return

    # Display node information
    partition_info = ", ".join(
        [
            f"{part}: {count}"
            for part, count in sorted(get_partition_counts(nodes).items())
        ]
    )
    logger.info(
        f"Found {len(nodes)} node(s) in use by accounts that have pending jobs. ({partition_info})"
    )

    # Step 4: Get and filter preemptable jobs
    preemptable_jobs = get_preemptable_jobs_on_nodes(nodes)

    if not preemptable_jobs:
        logger.warning("No preemptable jobs found on these nodes.")
        return

    logger.info(
        f"Found {len(preemptable_jobs)} preemptable job(s) running on nodes that could be running pending jobs."
    )

    # Filter by partition
    pending_partitions = {job["partition"] for job in pending_jobs}
    preemptable_jobs_before_filter = len(preemptable_jobs)
    preemptable_jobs = [
        job for job in preemptable_jobs if job["partition"] in pending_partitions
    ]

    if len(preemptable_jobs) < preemptable_jobs_before_filter:
        filtered_out = preemptable_jobs_before_filter - len(preemptable_jobs)
        logger.info(
            f"Filtered out {filtered_out} job(s) on different partitions (not relevant to pending jobs)"
        )

    if not preemptable_jobs:
        logger.warning(
            "No preemptable jobs found on nodes of the same account(s) as pending jobs."
        )
        return

    logger.info(
        f"{len(preemptable_jobs)} preemptable job(s) remaining after partition filtering."
    )

    # Step 5: Check node memory availability
    node_mem_info = get_node_memory_info(nodes)
    max_free_mem_per_node = display_node_memory_info(node_mem_info, pending_partitions)

    # Step 6: Sort and display candidate jobs
    sorted_jobs = sort_jobs_by_priority(preemptable_jobs)
    display_candidate_jobs_table(sorted_jobs)

    # Step 7: Analyze resource requirements
    analysis = calculate_minimum_jobs_needed(
        pending_jobs, sorted_jobs, node_mem_info if node_mem_info else {}
    )
    display_resource_analysis(analysis)

    # Step 8: Select jobs to terminate
    jobs_to_terminate = select_jobs_to_terminate(sorted_jobs, analysis)

    # Step 9: Display summaries
    display_termination_summary(jobs_to_terminate, analysis)
    display_all_jobs_with_status(sorted_jobs, jobs_to_terminate)
    display_preserved_jobs_summary(sorted_jobs, analysis)

    # Step 10: Execute termination (or dry-run)
    execute_job_termination(jobs_to_terminate, sorted_jobs, analysis, dry_run)


if __name__ == "__main__":
    main()
