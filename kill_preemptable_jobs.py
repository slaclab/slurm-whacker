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

import subprocess
import sys
import time
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set

import click
from loguru import logger

# Try to import hostlist library for faster nodelist expansion
try:
    import hostlist

    HAS_HOSTLIST = True
except ImportError:
    HAS_HOSTLIST = False

# Global verbosity level
VERBOSITY = 0


class SlurmCommandError(Exception):
    """Raised when a Slurm CLI command fails or times out."""


def verbose_log(message: str) -> None:
    """
    Log a message at DEBUG level for high-level verbose output (-v).

    This is used for tables, summaries, and aggregate information.
    Visible at verbosity >= 1.
    """
    if VERBOSITY >= 1:
        logger.debug(message)


def format_job_scope(*, account: Optional[str], user: Optional[str], partition: Optional[str], qos: Optional[str]) -> Optional[str]:
    """
    Format a condensed job scope token for logs:

        <facility>:<repo>/<user>@<partition>^<qos>

    Returns None if the scope can't be formed (missing required parts).

    Notes:
    - facility/repo are parsed from the Slurm account (<facility>:<repo>@<partition>)
    - partition is taken from the job field (not from account cluster), because they're not always identical
    """
    if not account or not user or not partition or not qos:
        return None

    parsed = parse_account(account)
    facility = parsed.get("facility")
    repo = parsed.get("repo")

    if not facility or not repo:
        return None

    return f"{facility}:{repo}/{user}@{partition}^{qos}"


def format_account_user(*, account: Optional[str], user: Optional[str]) -> Optional[str]:
    """
    Format account/user shorthand for logs:

        <facility>:<repo>/<user>

    Returns None if the token can't be formed (missing required parts).
    """
    if not account or not user:
        return None

    parsed = parse_account(account)
    facility = parsed.get("facility")
    repo = parsed.get("repo")

    if not facility or not repo:
        return None

    return f"{facility}:{repo}/{user}"


def format_partition_qos(*, partition: Optional[str], qos: Optional[str]) -> Optional[str]:
    """
    Format partition/qos shorthand for logs:

        <partition>^<qos>

    Returns None if the token can't be formed (missing required parts).
    """
    if not partition or not qos:
        return None

    return f"{partition}^{qos}"


def debug_log(message: str) -> None:
    """
    Log a message for detailed analysis output (-vv).

    This is used for job analysis details, resource calculations,
    and decision-making logic. Visible at verbosity >= 2.
    """
    if VERBOSITY >= 2:
        logger.debug(message)


def trace_log(message: str) -> None:
    """
    Log a message for trace-level output (-vvv).

    This is used for command execution, low-level details,
    and very verbose debugging. Visible at verbosity >= 3.
    """
    if VERBOSITY >= 3:
        logger.trace(message)


def setup_logger(verbosity: int = 0):
    """
    Configure loguru logger based on verbosity level.

    Args:
        verbosity: 0 = minimal single-line output (daemon mode, INFO level only)
                   1 = verbose output with tables and summaries (DEBUG level)
                   2 = detailed job analysis and decision logic (DEBUG level)
                   3 = trace level with command execution details (TRACE level)

    Colors are automatically enabled when running in an interactive terminal,
    regardless of verbosity level. When output is piped or redirected, colors
    are disabled for clean log parsing.
    """
    global VERBOSITY
    VERBOSITY = verbosity

    logger.remove()  # Remove default handler

    # Set log level based on verbosity
    # 0: INFO level, minimal output for daemon/production parsing
    # 1-2: DEBUG level, enables verbose tables and detailed output
    # 3+: TRACE level, enables command execution and low-level details
    if verbosity >= 3:
        log_level = "TRACE"
    elif verbosity >= 1:
        log_level = "DEBUG"
    else:
        log_level = "INFO"

    # Auto-detect if we're running in an interactive terminal
    # Colors are enabled if stderr is a TTY (interactive terminal)
    # This allows colorized output when running manually, but clean
    # output when running as a daemon or piping to files/other commands
    is_interactive = sys.stderr.isatty()

    if is_interactive:
        # Customize log level colors for better visual distinction
        # DEBUG: dim/grey so verbose output is clearly secondary
        # INFO: green for primary operational logs
        # WARNING: yellow for attention-needed items
        # ERROR: red for errors
        logger.level("TRACE", color="<dim><white>")
        logger.level("DEBUG", color="<dim><cyan>")
        logger.level("INFO", color="<white>")
        logger.level("WARNING", color="<yellow>")
        logger.level("ERROR", color="<red>")
        logger.level("CRITICAL", color="<bold><red>")

        # Colorized format with level-specific colors
        # The <level> tag applies the level's color to enclosed text
        log_format = (
            "<cyan>{time:YYYY-MM-DDTHH:mm:ssZ}</cyan> | "
            "<level>{level: <8}</level> | "
            "<level>{message}</level>"
        )
    else:
        # Plain format for daemon/log parsing (no color tags)
        log_format = "{time:YYYY-MM-DDTHH:mm:ssZ} | {level: <8} | {message}"

    logger.add(
        sys.stderr,
        format=log_format,
        level=log_level,
        colorize=is_interactive,
    )


def run_command(cmd: List[str], timeout: int = 30) -> str:
    """Execute a shell command and return its output."""
    try:
        trace_log(f"Running command: {' '.join(cmd)}")
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            check=True,
            timeout=timeout,
        )
        return result.stdout.strip()
    except subprocess.TimeoutExpired:
        raise SlurmCommandError(f"{cmd[0]} timed out after {timeout}s")
    except subprocess.CalledProcessError as e:
        raise SlurmCommandError(e.stderr.strip() if e.stderr else str(e))
    except FileNotFoundError:
        raise SlurmCommandError(f"{cmd[0]} not found — is Slurm installed and in PATH?")


def convert_memory_to_gb(mem_str: str, num_cores: int = 1) -> str:
    """
    Convert memory string to GB format.

    Args:
        mem_str: Memory string from Slurm (e.g., "30G", "9000M", "16000", "N/A")
        num_cores: Number of cores (for squeue %m format which returns memory per core)

    Returns:
        Memory in GB format (e.g., "30.0GB", "9.0GB", "N/A")

    Note:
        When using squeue --format=%m, the memory returned is PER CORE, not total.
        Pass num_cores to get the total job memory.
    """
    if not mem_str or mem_str == "N/A":
        return "N/A"

    mem_str = mem_str.strip().upper()

    try:
        # Already in GB
        if mem_str.endswith("G"):
            value = float(mem_str[:-1]) * num_cores
            return f"{value:.1f}GB"

        # In MB
        elif mem_str.endswith("M"):
            value = float(mem_str[:-1]) * num_cores
            return f"{value / 1024:.1f}GB"

        # In KB or just number (assume MB)
        elif mem_str.endswith("K"):
            value = float(mem_str[:-1]) * num_cores
            return f"{value / 1024 / 1024:.1f}GB"

        # Plain number (assume MB as Slurm default)
        else:
            value = float(mem_str) * num_cores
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


def parse_job_array_count(job_id: str) -> int:
    """
    Parse a job ID and return the number of jobs it represents.

    Job arrays appear as job_id_[array_spec] where array_spec can be:
    - A range: [1-10] means 10 jobs
    - A list: [1,3,5] means 3 jobs
    - A combination: [1-5,10,15-20] means 5+1+6=12 jobs
    - With step: [1-10:2] means jobs 1,3,5,7,9 = 5 jobs

    Args:
        job_id: Job ID string, possibly with array notation

    Returns:
        Number of jobs represented by this job ID (1 for regular jobs)
    """
    import re

    # Check for array notation: job_id_[array_spec]
    # The format is: base_job_id_[spec] where spec describes pending array tasks
    match = re.search(r'_\[([^\]]+)\]$', job_id)
    if not match:
        # Regular job or already-expanded array task (like 12345_1)
        return 1

    array_spec = match.group(1)
    total_jobs = 0

    # Split by comma for multiple ranges/values
    for part in array_spec.split(','):
        part = part.strip()
        if not part:
            continue

        # Check for range with optional step: start-end:step or start-end
        range_match = re.match(r'(\d+)-(\d+)(?::(\d+))?', part)
        if range_match:
            start = int(range_match.group(1))
            end = int(range_match.group(2))
            step = int(range_match.group(3)) if range_match.group(3) else 1
            # Count elements in range: (end - start) // step + 1
            if step > 0 and end >= start:
                total_jobs += (end - start) // step + 1
        elif part.isdigit():
            # Single number
            total_jobs += 1

    return max(total_jobs, 1)  # Return at least 1


class TableColumn:
    """Definition for a table column."""
    def __init__(self, header: str, width: int, align: str = "left"):
        """
        Args:
            header: Column header text
            width: Column width in characters
            align: Alignment - 'left', 'right', or 'center'
        """
        self.header = header
        self.width = width
        self.align = align

    def format_value(self, value: Any) -> str:
        """Format a value for this column."""
        # Convert value to string
        if value is None:
            str_value = ""
        elif isinstance(value, float):
            str_value = f"{value:.1f}"
        else:
            str_value = str(value)

        # Apply alignment
        if self.align == "right":
            return f"{str_value:>{self.width}}"
        elif self.align == "center":
            return f"{str_value:^{self.width}}"
        else:  # left
            return f"{str_value:<{self.width}}"

    def format_header(self) -> str:
        """Format the header for this column."""
        if self.align == "right":
            return f"{self.header:>{self.width}}"
        elif self.align == "center":
            return f"{self.header:^{self.width}}"
        else:  # left
            return f"{self.header:<{self.width}}"


def display_table(
    title: str,
    columns: List[TableColumn],
    rows: List[List[Any]],
    log_level: str = "debug",
    separator_width: Optional[int] = None,
    separator_char: str = "="
) -> None:
    """
    Display data in a formatted table.

    Args:
        title: Table title
        columns: List of TableColumn definitions
        rows: List of row data (each row is a list of values matching columns)
        log_level: Logging level - 'info', 'warning', 'error', 'debug' (default: debug)
        separator_width: Width of separator lines (calculated from columns if None)
        separator_char: Character to use for title separators ('=' for major steps, '-' for sub-steps)
    """
    # Tables are only shown when verbosity >= 1 (DEBUG level enabled)
    # At verbosity 0 (daemon mode), skip tables entirely
    if VERBOSITY < 1:
        return

    # All table output goes to DEBUG level
    log_func = logger.debug

    # Calculate separator width if not provided
    if separator_width is None:
        # Sum column widths + separators between columns
        separator_width = sum(col.width for col in columns) + (len(columns) - 1) * 2  # 2 chars for "  "

    # Display title with separators
    if title:
        log_func("")
        log_func(separator_char * separator_width)
        log_func(title)
        log_func(separator_char * separator_width)

    # Display header
    header_parts = [col.format_header() for col in columns]
    log_func("  ".join(header_parts))
    log_func("-" * separator_width)

    # Display rows
    for row in rows:
        if len(row) != len(columns):
            logger.warning(f"Row has {len(row)} values but table has {len(columns)} columns")
            continue

        row_parts = [col.format_value(val) for col, val in zip(columns, row)]
        log_func("  ".join(row_parts))

    # Display footer
    if title:
        log_func(separator_char * separator_width)
    log_func("")


def get_account_limits(account: str) -> Optional[Dict[str, Any]]:
    """
    Get Slurm account limits from sacctmgr.

    Args:
        account: Account string (e.g., "rubin:commissioning@milano" or "ad:default@ampere")

    Returns:
        Dictionary with account limits including:
        - account: Account name
        - cluster: Cluster name
        - grp_tres: Raw GrpTRES string
        - grp_nodes: Group node limit (int)
        - grp_cpus: Group CPU limit (int)
        - grp_mem_mb: Group memory limit in MB (int)
        - grp_gpus: Group GPU limit (int)
        - max_tres: Raw MaxTRES string
        - max_nodes: Max nodes per job (int)
        - max_cpus: Max CPUs per job (int)
        - parsed_limits: Dict with parsed TRES limits
        Returns None if account not found or command fails.
    """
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

    # Parse header
    header = lines[0].split("|")

    # Find the first non-empty data line (skip lines with all empty fields)
    data_line = None
    for line in lines[1:]:
        fields = line.split("|")
        # Check if this line has any non-empty fields beyond account and cluster
        if len(fields) >= 3 and any(fields[i] for i in range(2, len(fields))):
            data_line = line
            break

    if not data_line:
        logger.debug(f"No resource limits found for account: {account}")
        return None

    fields = data_line.split("|")

    # Build result dictionary
    result = {
        "account": fields[0] if len(fields) > 0 else "",
        "cluster": fields[1] if len(fields) > 1 else "",
        "grp_tres": fields[2] if len(fields) > 2 else "",
        "grp_nodes": int(fields[3]) if len(fields) > 3 and fields[3] else 0,
        "grp_cpus": int(fields[4]) if len(fields) > 4 and fields[4] else 0,
        "grp_mem_mb": int(fields[5]) if len(fields) > 5 and fields[5] else 0,
        "max_tres": fields[6] if len(fields) > 6 else "",
        "max_nodes": int(fields[7]) if len(fields) > 7 and fields[7] else 0,
        "max_cpus": int(fields[8]) if len(fields) > 8 and fields[8] else 0,
    }

    # Parse GrpTRES string for additional details
    parsed_limits = {
        "nodes": result["grp_nodes"],
        "cpus": result["grp_cpus"],
        "mem_gb": result["grp_mem_mb"] / 1024.0 if result["grp_mem_mb"] > 0 else 0.0,
        "gpus": 0,
    }

    if result["grp_tres"]:
        # Parse TRES string like "cpu=240,gres/gpu=8,mem=1920G,node=2"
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
                    try:
                        if value.endswith("G"):
                            parsed_limits["mem_gb"] = float(value[:-1])
                        elif value.endswith("M"):
                            parsed_limits["mem_gb"] = float(value[:-1]) / 1024.0
                        elif value.endswith("K"):
                            parsed_limits["mem_gb"] = float(value[:-1]) / 1024.0 / 1024.0
                        else:
                            parsed_limits["mem_gb"] = float(value) / 1024.0
                    except ValueError:
                        pass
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
    """
    Get CPU, memory, and GPU usage for all running jobs in a specific Slurm account.

    Args:
        account: Account string (e.g., "rubin:commissioning@milano" or "ad:default@ampere")

    Returns:
        Dictionary with:
        - account: Account name
        - total_jobs: Total number of running jobs
        - total_cpus: Total allocated CPUs across all jobs
        - total_mem_gb: Total allocated memory in GB across all jobs
        - total_gpus: Total allocated GPUs across all jobs
        - total_nodes: Total unique nodes used
        - jobs: List of job dictionaries with details for each job
        Returns None if no jobs found or command fails.
    """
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

    # First pass: collect job data and identify jobs needing scontrol lookup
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

        (
            job_id,
            user,
            job_account,
            qos,
            job_nodelist,
            priority,
            state,
            cpus,
            mem,
            tres_per_node,
            partition,
        ) = parts

        # Parse CPU count
        try:
            cpu_count = int(cpus)
        except ValueError:
            logger.warning(f"Invalid CPU count for job {job_id}: {cpus}")
            cpu_count = 0

        # Parse GPU count from tres_per_node (format: "gpu:type:count" or "gres/gpu:count" or "N/A")
        gpu_count = 0
        if tres_per_node and tres_per_node != "N/A":
            # Handle formats like "gres/gpu:1" or "gpu:a100:2"
            if "gpu" in tres_per_node.lower():
                for tres_item in tres_per_node.split(","):
                    if "gpu" in tres_item.lower():
                        # Try to extract the count from various formats
                        if "gres/gpu:" in tres_item:
                            # Format: gres/gpu:1
                            try:
                                gpu_count = int(tres_item.split(":")[-1])
                            except (ValueError, IndexError):
                                pass
                        elif ":" in tres_item:
                            # Format: gpu:type:count
                            parts_gpu = tres_item.split(":")
                            if len(parts_gpu) >= 3:
                                try:
                                    gpu_count = int(parts_gpu[2])
                                except ValueError:
                                    pass
                            elif len(parts_gpu) == 2:
                                try:
                                    gpu_count = int(parts_gpu[1])
                                except ValueError:
                                    pass
                        break

        # Expand nodelist to get unique nodes
        job_nodes = expand_nodelist(job_nodelist)
        all_nodes.update(job_nodes)

        # Store job data
        job_data = {
            "job_id": job_id,
            "user": user,
            "job_account": job_account,
            "qos": qos,
            "job_nodelist": job_nodelist,
            "job_nodes": job_nodes,
            "priority": priority,
            "state": state,
            "partition": partition,
            "cpu_count": cpu_count,
            "mem": mem,
            "gpu_count": gpu_count,
        }
        jobs_data.append(job_data)

        # Track if we need scontrol for this job
        if gpu_count == 0 or mem == "N/A":
            jobs_needing_scontrol.append(job_id)

    # Batch fetch AllocTRES for all jobs that need it
    if jobs_needing_scontrol:
        alloc_tres_batch = get_alloc_tres_batch(jobs_needing_scontrol)
    else:
        alloc_tres_batch = {}

    # Second pass: build final job list with scontrol data
    jobs = []
    total_cpus = 0
    total_mem_gb = 0.0
    total_gpus = 0

    for job_data in jobs_data:
        job_id = job_data["job_id"]
        gpu_count = job_data["gpu_count"]
        mem = job_data["mem"]
        mem_gb = 0.0

        # Look up AllocTRES if we fetched it
        alloc_tres = alloc_tres_batch.get(job_id)
        if alloc_tres:
            if gpu_count == 0 and alloc_tres["gpus"] > 0:
                gpu_count = alloc_tres["gpus"]
            if alloc_tres["mem_gb"] > 0:
                mem_gb = alloc_tres["mem_gb"]

        # Parse memory if we haven't gotten it from scontrol
        # Note: squeue %m returns memory PER CORE, so multiply by cpu_count
        if mem_gb == 0.0 and mem and mem != "N/A":
            mem_str = mem.upper()
            try:
                if mem_str.endswith("G"):
                    mem_gb = float(mem_str[:-1]) * job_data["cpu_count"]
                elif mem_str.endswith("M"):
                    mem_gb = float(mem_str[:-1]) * job_data["cpu_count"] / 1024.0
                elif mem_str.endswith("K"):
                    mem_gb = float(mem_str[:-1]) * job_data["cpu_count"] / 1024.0 / 1024.0
                else:
                    # Assume MB if no unit
                    mem_gb = float(mem_str) * job_data["cpu_count"] / 1024.0
            except (ValueError, IndexError):
                logger.warning(f"Invalid memory format for job {job_id}: {mem}")
                mem_gb = 0.0

        # Add to totals
        total_cpus += job_data["cpu_count"]
        total_mem_gb += mem_gb
        total_gpus += gpu_count

        # Store job details
        job_info = {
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
        }
        jobs.append(job_info)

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
    facility = parsed.get("facility", "unknown")
    repo = parsed.get("repo", "unknown")
    verbose_log(
        f"account_usage account={facility}:{repo} jobs={len(jobs)} cpus={total_cpus} "
        f"mem_gb={total_mem_gb:.1f} gpus={total_gpus} nodes={len(all_nodes)}"
    )

    return result


def check_account_capacity(
    account: str, pending_job: Dict[str, Any]
) -> Dict[str, Any]:
    """
    Check if an account has capacity to run a pending job based on account limits.

    Args:
        account: Account string (e.g., "rubin:commissioning@milano")
        pending_job: Pending job dictionary with resource requirements

    Returns:
        Dictionary with:
        - has_capacity: Boolean indicating if account has capacity
        - limits: Account limits dictionary (or None if not found)
        - usage: Current account usage dictionary (or None if no running jobs)
        - available: Dictionary with available resources (nodes, cpus, mem_gb, gpus)
        - required: Dictionary with required resources from pending_job
        - blocking_resources: List of resource types blocking the job
        - reason: String explanation
    """
    # Get account limits
    limits = get_account_limits(account)
    if limits is None:
        logger.warning(
            f"Could not retrieve limits for account {account} - assuming no capacity constraints"
        )
        return {
            "has_capacity": True,
            "limits": None,
            "usage": None,
            "available": {},
            "required": {},
            "blocking_resources": [],
            "reason": "No account limits found - assuming capacity available",
        }

    # Get current usage
    usage = get_account_usage(account)

    # Extract limits
    limit_nodes = limits["parsed_limits"]["nodes"]
    limit_cpus = limits["parsed_limits"]["cpus"]
    limit_mem_gb = limits["parsed_limits"]["mem_gb"]
    limit_gpus = limits["parsed_limits"]["gpus"]

    # Extract current usage (0 if no running jobs)
    current_nodes = usage["total_nodes"] if usage else 0
    current_cpus = usage["total_cpus"] if usage else 0
    current_mem_gb = usage["total_mem_gb"] if usage else 0.0
    current_gpus = usage["total_gpus"] if usage else 0

    # Calculate available resources
    # Clamp to 0 if usage exceeds limit (negative availability doesn't make sense)
    available_nodes = max(0, limit_nodes - current_nodes) if limit_nodes > 0 else float('inf')
    available_cpus = max(0, limit_cpus - current_cpus) if limit_cpus > 0 else float('inf')
    available_mem_gb = max(0.0, limit_mem_gb - current_mem_gb) if limit_mem_gb > 0 else float('inf')
    available_gpus = max(0, limit_gpus - current_gpus) if limit_gpus > 0 else float('inf')

    # Extract required resources from pending job
    # Note: We need to estimate nodes required - if not specified, estimate from CPUs
    required_cpus = pending_job.get("cpus", 0)
    if isinstance(required_cpus, str):
        try:
            required_cpus = int(required_cpus)
        except ValueError:
            required_cpus = 0

    required_mem_gb = 0.0
    mem_str = pending_job.get("mem", "0")
    if isinstance(mem_str, str) and mem_str != "N/A":
        mem_str = mem_str.upper()
        try:
            if mem_str.endswith("GB"):
                required_mem_gb = float(mem_str[:-2])
            elif mem_str.endswith("G"):
                required_mem_gb = float(mem_str[:-1])
            elif mem_str.endswith("M"):
                required_mem_gb = float(mem_str[:-1]) / 1024.0
            elif mem_str.endswith("K"):
                required_mem_gb = float(mem_str[:-1]) / 1024.0 / 1024.0
            else:
                required_mem_gb = float(mem_str) / 1024.0
        except (ValueError, IndexError):
            required_mem_gb = 0.0

    required_gpus = pending_job.get("gpus", 0)
    if isinstance(required_gpus, str):
        try:
            required_gpus = int(required_gpus)
        except ValueError:
            required_gpus = 0

    # Estimate required nodes (simplified - assumes 1 node for now)
    # In reality, this depends on job requirements and node configuration
    required_nodes = 1

    # Check each resource type
    # NOTE: We ignore node limits - this script exists to identify jobs blocked by TRES limits
    blocking_resources = []

    # Nodes are NOT checked - we only care about CPU, memory, and GPU limits
    # if limit_nodes > 0 and available_nodes < required_nodes:
    #     blocking_resources.append("nodes")

    if limit_cpus > 0 and available_cpus < required_cpus:
        blocking_resources.append("cpus")

    if limit_mem_gb > 0 and available_mem_gb < required_mem_gb:
        blocking_resources.append("memory")

    if limit_gpus > 0 and available_gpus < required_gpus:
        blocking_resources.append("gpus")

    has_capacity = len(blocking_resources) == 0

    if has_capacity:
        reason = "Account has sufficient capacity for this job"
    else:
        reason = f"Account at limit for: {', '.join(blocking_resources)}"

    result = {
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
        "reason": reason,
    }

    return result


def get_facility_from_account(account: str) -> str:
    """Extract facility name from account string."""
    parsed = parse_account(account)
    facility = parsed["facility"]
    # Facility should never be None in practice, but handle for type safety
    return facility if facility else account


def is_facility_paused(account: str) -> tuple[bool, Optional[str]]:
    """
    Check if a facility is paused by examining the parent account's GrpNodes.

    When a facility overruns external limits, we pause the queue by setting
    GrpNodes=0 on the parent account <facility>:_regular_@<partition>.

    Args:
        account: Account string (e.g., "fpd:g4sim@milano")

    Returns:
        Tuple of (is_paused: bool, reason: Optional[str])
        - is_paused: True if the facility is paused (GrpNodes=0 on parent account)
        - reason: Explanation string if paused, None otherwise
    """
    parsed = parse_account(account)
    facility = parsed["facility"]
    cluster = parsed["cluster"]

    # Construct parent account name: <facility>:_regular_@<partition>
    if cluster:
        parent_account = f"{facility}:_regular_@{cluster}"
    else:
        parent_account = f"{facility}:_regular_"

    # Get parent account limits
    parent_limits = get_account_limits(parent_account)

    if parent_limits is None:
        # Parent account doesn't exist or no limits found - not paused
        trace_log(f"No parent account found for {account} (tried {parent_account})")
        return (False, None)

    # Check if GrpNodes is set to 0 (facility paused)
    grp_nodes = parent_limits.get("grp_nodes", 0)

    if grp_nodes == 0:
        reason = f"Facility '{facility}' is paused (parent account '{parent_account}' has GrpNodes=0)"
        return (True, reason)

    return (False, None)


def account_matches_filter(account: str, filter_accounts: Set[str]) -> bool:
    """
    Check if account matches the filter criteria by facility.

    Args:
        account: Account string to check
        filter_accounts: Set of account strings to match against

    Returns:
        True if account's facility matches any filter account's facility

    Note:
        Excludes accounts in format <facility>:default@<partition> because
        such jobs are never counted against the facility's AssocGrpNodeLimit.
    """
    # Parse the account to check its structure
    parsed_account = parse_account(account)

    # Exclude jobs with <facility>:default@<partition> accounts
    # These jobs don't count against AssocGrpNodeLimit
    if parsed_account["repo"] and parsed_account["repo"].lower() == "default":
        return False

    # Extract facility from the account being checked
    account_facility = parsed_account["facility"]

    # Check if this facility matches any of the filter account facilities
    for filter_account in filter_accounts:
        filter_facility = get_facility_from_account(filter_account)
        if account_facility == filter_facility:
            return True
    return False


def get_jobs_reqtres(job_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """
    Get ReqTRES for specific job IDs using batch collection.

    Args:
        job_ids: List of job IDs to fetch

    Returns:
        Dictionary mapping job_id to {'gpus': int, 'mem_gb': float, 'exclusive': bool}
    """
    jobs_tres = {}

    if not job_ids:
        return jobs_tres

    # Create a set for O(1) lookup of requested job IDs
    requested_job_ids = set(job_ids)

    # Fetch ALL jobs at once using single scontrol call
    cmd = ["scontrol", "show", "job", "-o"]
    output = run_command(cmd)

    if not output:
        # Return empty results for all requested jobs
        return {job_id: {"gpus": 0, "mem_gb": 0.0, "exclusive": False} for job_id in job_ids}

    # Parse the output and filter for requested job IDs
    for line in output.split("\n"):
        if not line.strip():
            continue

        # Extract JobId from the line
        job_id = None
        for field in line.split():
            if field.startswith("JobId="):
                job_id = field.split("=", 1)[1]
                break

        # Skip if this job is not in our requested list
        if not job_id or job_id not in requested_job_ids:
            continue

        mem_gb = 0.0
        gpus = 0
        exclusive = False

        # Parse the one-line format: JobId=123 ... ReqTRES=cpu=4,mem=128G,... OverSubscribe=...
        for field in line.split():
            if field.startswith("OverSubscribe="):
                oversubscribe_value = field.split("=", 1)[1]
                # OverSubscribe=USER or OverSubscribe=NO means exclusive, OverSubscribe=OK means shared
                exclusive = oversubscribe_value in ("USER", "NO")
            elif field.startswith("ReqTRES="):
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

        jobs_tres[job_id] = {"gpus": gpus, "mem_gb": mem_gb, "exclusive": exclusive}

    # Fill in any missing jobs with default values
    for job_id in job_ids:
        if job_id not in jobs_tres:
            jobs_tres[job_id] = {"gpus": 0, "mem_gb": 0.0, "exclusive": False}

    return jobs_tres


def get_pending_jobs_with_assocgrpnodelimit(process_grpnodelimit: bool = True) -> Dict[str, List[Dict[str, str]]]:
    """
    Get all pending jobs with AssocGrpNodeLimit or Priority reason, organized by account.

    Args:
        process_grpnodelimit: If True, include AssocGrpNodeLimit jobs. If False, only Priority jobs.

    Returns:
        Dictionary mapping account names to lists of pending job dictionaries
    """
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

    # Collect job IDs that match our criteria first
    candidate_jobs = []
    pending_jobs_by_account = defaultdict(list)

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

        # Check if job matches our criteria based on processing flags.
        #
        # Policy:
        #   1) Always consider pending jobs blocked by AssocGrpNodeLimit (when enabled)
        #   2) Consider pending jobs blocked by Priority ONLY if the job is exclusive
        matches_criteria = False
        priority_candidate = False

        if process_grpnodelimit and "AssocGrpNodeLimit" in reason:
            matches_criteria = True

        if reason == "Priority":
            # We can't determine exclusivity from squeue output alone; mark as a candidate
            # and filter after ReqTRES lookup.
            priority_candidate = True

        if (matches_criteria or priority_candidate) and "preemptable" not in qos.lower():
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
        jobs_tres = get_jobs_reqtres(job_ids)
    else:
        jobs_tres = {}

    # Process candidate jobs with ReqTRES data
    for job_info in candidate_jobs:
        job_id = job_info["job_id"]
        gpu_count = job_info["gpu_count"]

        # Look up ReqTRES
        req_tres = jobs_tres.get(job_id, {"gpus": 0, "mem_gb": 0.0, "exclusive": False})

        # Enforce policy: Priority pending jobs are only included if they are exclusive.
        if job_info.get("reason") == "Priority" and not req_tres.get("exclusive", False):
            continue

        # Use ReqTRES memory if available, otherwise fall back to squeue memory
        # Note: squeue %m returns memory per core, so multiply by number of cores
        if req_tres["mem_gb"] > 0:
            mem_gb = f"{req_tres['mem_gb']:.1f}GB"
        else:
            num_cores = int(job_info["cpus"]) if job_info["cpus"].isdigit() else 1
            mem_gb = convert_memory_to_gb(job_info["mem"], num_cores)

        # Use ReqTRES GPU count if available, otherwise use tres_per_node parsing
        if req_tres["gpus"] > 0:
            gpu_count = req_tres["gpus"]

        account = job_info["account"]
        job_dict = {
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
        }
        pending_jobs_by_account[account].append(job_dict)

    return dict(pending_jobs_by_account)


def get_nodes_by_account(accounts: Set[str], pending_partitions_by_facility: Optional[Dict[str, Set[str]]] = None) -> Dict[str, Set[str]]:
    """
    Get all nodes currently used by each account matching the same facility.

    Args:
        accounts: Set of account names to match by facility
        pending_partitions_by_facility: Optional dict mapping facility names to sets of partitions
                                        where that facility has pending jobs. If provided,
                                        only nodes on matching partitions are included.

    Returns:
        Dictionary mapping account names to sets of node names
    """
    if not accounts:
        return {}

    facilities = {get_facility_from_account(acc) for acc in accounts}
    trace_log(f"Querying nodes used by facilities: {', '.join(sorted(facilities))}")

    # Include partition in query so we can filter by it
    cmd = ["squeue", "--states=RUNNING", "--format=%i|%a|%N|%P", "--noheader"]

    output = run_command(cmd)
    if not output:
        return {}

    # First pass: collect unique nodelists to minimize subprocess calls
    unique_nodelists = set()
    matching_jobs = []

    for line in output.split("\n"):
        if not line.strip():
            continue

        parts = line.strip().split("|")
        if len(parts) < 4:
            continue

        job_id, account, nodelist, partition = parts

        if account_matches_filter(account, accounts):
            # If we have partition restrictions, only include nodes on partitions
            # where this facility has pending jobs
            if pending_partitions_by_facility:
                facility = get_facility_from_account(account)
                allowed_partitions = pending_partitions_by_facility.get(facility, set())
                if partition not in allowed_partitions:
                    continue

            matching_jobs.append((job_id, account, nodelist))
            unique_nodelists.add(nodelist)

    trace_log(f"Found {len(matching_jobs)} matching jobs with {len(unique_nodelists)} unique nodelists")

    # Second pass: expand unique nodelists and organize by account
    account_nodes = defaultdict(set)
    for job_id, account, nodelist in matching_jobs:
        expanded_nodes = expand_nodelist(nodelist)
        account_nodes[account].update(expanded_nodes)

    return dict(account_nodes)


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
        return _nodelist_cache[nodelist]

    # Use hostlist library if available (much faster - no subprocess)
    if HAS_HOSTLIST:
        try:
            expanded = list(hostlist.expand_hostlist(nodelist))
            _nodelist_cache[nodelist] = expanded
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
    return expanded


def get_node_memory_info(nodes: Set[str]) -> Dict[str, Dict[str, float]]:
    """
    Get memory information for specified nodes.

    Returns dict mapping node name to {'total_mem_gb': float, 'free_mem_gb': float, 'allocated_mem_gb': float, 'partition': str}
    """
    if not nodes:
        return {}

    # Convert node set to comma-separated list
    nodelist = ",".join(sorted(nodes))

    # First get partition info from sinfo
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
            node_name = parts[0]
            partition = parts[1].rstrip("*")
            node_partitions[node_name] = partition

    # Get memory info from scontrol using batch query with -o (oneliner) format
    # This queries all nodes at once instead of sequential queries
    node_mem_info = {}

    # Create a set for O(1) lookup of requested node names
    requested_nodes = set(nodes)

    # Fetch ALL nodes at once using single scontrol call with oneliner format
    cmd = ["scontrol", "show", "node", "-o"]
    output = run_command(cmd)

    if not output:
        logger.warning("Could not retrieve node memory information")
        return {}

    # Parse the output and filter for requested nodes
    for line in output.split("\n"):
        if not line.strip():
            continue

        # Extract NodeName from the line
        node_name = None
        for field in line.split():
            if field.startswith("NodeName="):
                node_name = field.split("=", 1)[1]
                break

        # Skip if this node is not in our requested list
        if not node_name or node_name not in requested_nodes:
            continue

        # Parse scontrol oneliner output for RealMemory and AllocMem
        real_memory = None
        alloc_mem = None

        # Parse the one-line format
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
            free_mem_gb = total_mem_gb - allocated_mem_gb

            node_mem_info[node_name] = {
                "total_mem_gb": total_mem_gb,
                "free_mem_gb": free_mem_gb,
                "allocated_mem_gb": allocated_mem_gb,
                "partition": node_partitions.get(node_name, "unknown"),
            }
        else:
            logger.warning(f"Could not parse memory info for node {node_name}")

    return node_mem_info


def get_alloc_tres_from_scontrol(job_id: str) -> Dict[str, any]:
    """
    Get allocated resources from scontrol show job output by parsing AllocTRES.

    DEPRECATED: This function makes individual scontrol calls and is slow.
    Use get_alloc_tres_batch() for multiple jobs instead.

    Args:
        job_id: Job ID to query

    Returns:
        Dictionary with 'gpus' (int) and 'mem_gb' (float) from AllocTRES
    """
    # Use batch function for single job
    result = get_alloc_tres_batch([job_id])
    return result.get(job_id, {"gpus": 0, "mem_gb": 0.0})


def get_alloc_tres_batch(job_ids: List[str]) -> Dict[str, Dict[str, any]]:
    """
    Get allocated resources for multiple jobs using batch collection.

    Args:
        job_ids: List of job IDs to query

    Returns:
        Dictionary mapping job_id to {'gpus': int, 'mem_gb': float} from AllocTRES
    """
    jobs_alloc = {}

    if not job_ids:
        return jobs_alloc

    # Create a set for O(1) lookup of requested job IDs
    requested_job_ids = set(job_ids)

    # Fetch ALL jobs at once using single scontrol call
    cmd = ["scontrol", "show", "job", "-o"]
    output = run_command(cmd)

    if not output:
        # Return empty results for all requested jobs
        return {job_id: {"gpus": 0, "mem_gb": 0.0} for job_id in job_ids}

    # Parse the output and filter for requested job IDs
    for line in output.split("\n"):
        if not line.strip():
            continue

        # Extract JobId from the line
        job_id = None
        for field in line.split():
            if field.startswith("JobId="):
                job_id = field.split("=", 1)[1]
                break

        # Skip if this job is not in our requested list
        if not job_id or job_id not in requested_job_ids:
            continue

        result = {"gpus": 0, "mem_gb": 0.0}

        # Parse the one-line format for AllocTRES
        for field in line.split():
            if field.startswith("AllocTRES="):
                tres_str = field.split("=", 1)[1]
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

        jobs_alloc[job_id] = result

    # Fill in any missing jobs with default values
    for job_id in job_ids:
        if job_id not in jobs_alloc:
            jobs_alloc[job_id] = {"gpus": 0, "mem_gb": 0.0}

    return jobs_alloc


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

    output = run_command(cmd)
    if not output:
        return []

    # First pass: collect all jobs that need scontrol lookup
    preemptable_jobs_data = []
    jobs_needing_scontrol = []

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

        # Store job data and track if we need scontrol lookup
        job_data = {
            "job_id": job_id,
            "user": user,
            "account": account,
            "qos": qos,
            "job_nodelist": job_nodelist,
            "priority": priority,
            "state": state,
            "job_nodes": job_nodes,
            "cpus": cpus,
            "mem": mem,
            "gpu_count": gpu_count,
            "partition": partition,
        }
        preemptable_jobs_data.append(job_data)

        # If tres_per_node didn't have GPU info, we'll need scontrol for accurate count and memory
        if gpu_count == 0:
            jobs_needing_scontrol.append(job_id)

    # Batch fetch AllocTRES for all jobs that need it
    # Batch lookup for AllocTRES
    if jobs_needing_scontrol:
        alloc_tres_batch = get_alloc_tres_batch(jobs_needing_scontrol)
    else:
        alloc_tres_batch = {}

    # Second pass: build final job list with scontrol data
    preemptable_jobs = []
    for job_data in preemptable_jobs_data:
        job_id = job_data["job_id"]
        gpu_count = job_data["gpu_count"]

        # Look up AllocTRES if we fetched it
        alloc_tres = alloc_tres_batch.get(job_id)

        if alloc_tres:
            # Use AllocTRES GPU count if available
            if alloc_tres["gpus"] > 0:
                gpu_count = alloc_tres["gpus"]
            # Use AllocTRES memory if available
            if alloc_tres["mem_gb"] > 0:
                mem_gb = f"{alloc_tres['mem_gb']:.1f}GB"
            else:
                # squeue %m returns memory per core, so multiply by number of cores
                num_cores = int(job_data["cpus"]) if job_data["cpus"].isdigit() else 1
                mem_gb = convert_memory_to_gb(job_data["mem"], num_cores)
        else:
            # squeue %m returns memory per core, so multiply by number of cores
            num_cores = int(job_data["cpus"]) if job_data["cpus"].isdigit() else 1
            mem_gb = convert_memory_to_gb(job_data["mem"], num_cores)

        preemptable_jobs.append(
            {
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
            }
        )

    return preemptable_jobs


def get_nodes_with_only_preemptable_jobs(partition: str) -> Dict[str, List[Dict[str, Any]]]:
    """
    Find nodes that have ONLY preemptable jobs running on them (no regular jobs).

    This is used for exclusive pending jobs that need an entire node.

    Args:
        partition: The partition to filter nodes by

    Returns:
        Dictionary mapping node names to lists of preemptable jobs running on them.
        Only includes nodes where ALL running jobs are preemptable.
    """
    trace_log(f"Finding nodes with only preemptable jobs on partition {partition}...")

    # Query all running jobs on the specified partition
    cmd = [
        "squeue",
        "--states=RUNNING",
        "--partition=" + partition,
        "--format=%i|%u|%a|%q|%N|%Q|%t|%C|%m|%b|%P",
        "--noheader",
    ]

    output = run_command(cmd)
    if not output:
        return {}

    # Track jobs per node and whether node has any non-preemptable jobs
    node_jobs: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    nodes_with_non_preemptable: Set[str] = set()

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
            job_partition,
        ) = parts

        # Expand nodelist to get all nodes this job is running on
        job_nodes = expand_nodelist(job_nodelist)

        is_preemptable = "preempt" in qos.lower()

        for node in job_nodes:
            if is_preemptable:
                # Parse GPU count from tres_per_node
                gpu_count = 0
                if tres_per_node and tres_per_node != "N/A" and "gpu:" in tres_per_node.lower():
                    for tres_item in tres_per_node.split(","):
                        if "gpu:" in tres_item.lower():
                            parts_gpu = tres_item.split(":")
                            if len(parts_gpu) >= 3:
                                try:
                                    gpu_count = int(parts_gpu[2])
                                except ValueError:
                                    gpu_count = 0
                            break

                # Calculate memory
                num_cores = int(cpus) if cpus.isdigit() else 1
                mem_gb = convert_memory_to_gb(mem, num_cores)

                job_info = {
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
                    "partition": job_partition,
                }
                node_jobs[node].append(job_info)
            else:
                # Mark this node as having non-preemptable jobs
                nodes_with_non_preemptable.add(node)

    # Filter to only include nodes that have NO non-preemptable jobs
    nodes_only_preemptable = {}
    for node, jobs in node_jobs.items():
        if node not in nodes_with_non_preemptable and jobs:
            nodes_only_preemptable[node] = jobs

    trace_log(f"Found {len(nodes_only_preemptable)} node(s) with only preemptable jobs on partition {partition}")

    return nodes_only_preemptable


def process_exclusive_pending_jobs(
    exclusive_jobs_by_account: Dict[str, List[Dict[str, Any]]],
    node_mem_info: Dict[str, Dict[str, float]],
) -> Dict[str, List[Dict[str, Any]]]:
    """
    Process exclusive pending jobs by finding nodes with only preemptable jobs.

    For exclusive jobs, we need to find nodes that have ONLY preemptable jobs
    running on them, then terminate all those jobs so the exclusive job can
    take over the entire node.

    Node selection prioritizes:
    1. Minimum number of jobs to terminate (least disruptive)
    2. Lowest total priority of jobs to terminate (prefer killing lower priority jobs)

    Args:
        exclusive_jobs_by_account: Dictionary mapping account names to lists of exclusive pending jobs
        node_mem_info: Node memory information dictionary

    Returns:
        Dictionary mapping account names to lists of preemptable jobs to terminate
    """
    if not exclusive_jobs_by_account:
        return {}

    jobs_to_terminate_by_account: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    # Track nodes we've already decided to clear (to avoid double-counting)
    nodes_being_cleared: Set[str] = set()

    # Cache partition query results to avoid repeated squeue calls
    partition_nodes_cache: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}

    for account, pending_jobs in exclusive_jobs_by_account.items():
        verbose_log(f"Processing {len(pending_jobs)} exclusive pending job(s) for account {account}")

        for pending_job in pending_jobs:
            partition = pending_job.get("partition")
            if not partition:
                continue

            # Find nodes with only preemptable jobs on this partition (use cache if available)
            if partition not in partition_nodes_cache:
                partition_nodes_cache[partition] = get_nodes_with_only_preemptable_jobs(partition)
            nodes_only_preemptable = partition_nodes_cache[partition]

            if not nodes_only_preemptable:
                verbose_log(f"No nodes with only preemptable jobs found on partition {partition} for exclusive job {pending_job['job_id']}")
                continue

            # Find the best node to clear based on:
            # 1. Minimum number of jobs (least disruptive)
            # 2. Lowest total priority (prefer killing lower priority jobs)
            selected_node = None
            selected_jobs = None
            best_job_count = float("inf")
            best_total_priority = float("inf")

            for node, preemptable_jobs in nodes_only_preemptable.items():
                if node in nodes_being_cleared:
                    continue

                job_count = len(preemptable_jobs)

                # Calculate total priority of all jobs on this node
                # Lower priority number means lower priority (should be killed first)
                total_priority = 0
                for job in preemptable_jobs:
                    try:
                        total_priority += int(job.get("priority", 0))
                    except (ValueError, TypeError):
                        total_priority += 0

                # Select this node if:
                # 1. It has fewer jobs than current best, OR
                # 2. Same number of jobs but lower total priority
                if (job_count < best_job_count) or (job_count == best_job_count and total_priority < best_total_priority):
                    selected_node = node
                    selected_jobs = preemptable_jobs
                    best_job_count = job_count
                    best_total_priority = total_priority

            if selected_node and selected_jobs:
                verbose_log(f"Selected node {selected_node} for exclusive job {pending_job['job_id']} - will terminate {len(selected_jobs)} preemptable job(s) (total_priority={best_total_priority})")
                nodes_being_cleared.add(selected_node)

                # Add all preemptable jobs on this node to termination list
                # Avoid duplicates (same job might span multiple nodes)
                existing_job_ids = {j["job_id"] for j in jobs_to_terminate_by_account[account]}
                for job in selected_jobs:
                    if job["job_id"] not in existing_job_ids:
                        jobs_to_terminate_by_account[account].append(job)
                        existing_job_ids.add(job["job_id"])

                # Continue to the next pending exclusive job
                # (each exclusive job only needs one node, which we've now selected)

    # Log summary
    total_jobs = sum(len(jobs) for jobs in jobs_to_terminate_by_account.values())
    if total_jobs > 0:
        logger.info(f"exclusive_job_processing nodes_to_clear={len(nodes_being_cleared)} preemptable_jobs_to_terminate={total_jobs}")

    return dict(jobs_to_terminate_by_account)


def get_node_job_statistics(nodes: Set[str]) -> Dict[str, Dict]:
    """
    Get statistics about jobs running on each node, separated by preemptable vs non-preemptable,
    and include total/free resources available on each node.

    Args:
        nodes: Set of node names to analyze

    Returns:
        Dictionary mapping node names to statistics dictionaries containing:
        - preemptable_jobs: count of preemptable jobs
        - non_preemptable_jobs: count of non-preemptable jobs
        - preemptable_resources: dict with cpus, mem_gb, gpus
        - non_preemptable_resources: dict with cpus, mem_gb, gpus
        - total_resources: dict with cpus, mem_gb, gpus (total capacity)
        - free_resources: dict with cpus, mem_gb, gpus (available)
        - partition: partition name
    """
    if not nodes:
        return {}

    nodelist = ",".join(sorted(nodes))

    # First, get total node resources using sinfo
    # Format: NodeList|CPUsState (alloc/idle/other/total)|Memory (MB)|FreeMem (MB)|Gres|GresUsed|Partition
    cmd = ["sinfo", "-N", "-h", "-n", nodelist, "-o", "%N|%C|%m|%e|%G|%G|%P"]

    output = run_command(cmd)
    if not output:
        logger.warning("Could not retrieve node resource information")
        return {}

    # Parse node total resources
    node_total_resources = {}
    for line in output.split("\n"):
        if not line.strip():
            continue

        parts = line.strip().split("|")
        if len(parts) < 7:
            continue

        node_name, cpu_state, total_mem_mb, free_mem_mb, gres, gres_used, partition = (
            parts
        )
        partition = partition.rstrip("*")

        # Parse CPU state: allocated/idle/other/total
        try:
            cpu_parts = cpu_state.split("/")
            if len(cpu_parts) == 4:
                alloc_cpus, idle_cpus, other_cpus, total_cpus = map(int, cpu_parts)
            else:
                total_cpus = 0
                idle_cpus = 0
        except (ValueError, IndexError):
            total_cpus = 0
            idle_cpus = 0

        # Parse memory
        try:
            total_mem_gb = float(total_mem_mb) / 1024.0
            free_mem_gb = float(free_mem_mb) / 1024.0
        except (ValueError, ZeroDivisionError):
            total_mem_gb = 0.0
            free_mem_gb = 0.0

        # Parse total GPUs from gres (e.g., "gpu:l40s:10")
        total_gpus = 0
        if gres and gres != "(null)" and "gpu:" in gres.lower():
            for gres_item in gres.split(","):
                if "gpu:" in gres_item.lower():
                    gres_parts = gres_item.split(":")
                    if len(gres_parts) >= 3:
                        try:
                            total_gpus = int(gres_parts[2])
                        except ValueError:
                            total_gpus = 0
                    break

        # Parse used/allocated GPUs from gres_used (e.g., "gpu:l40s:10(IDX:0-9)" or "gpu:l40s:0")
        alloc_gpus = 0
        if gres_used and gres_used != "(null)" and "gpu:" in gres_used.lower():
            for gres_item in gres_used.split(","):
                if "gpu:" in gres_item.lower():
                    # Extract the number before the parentheses or end of string
                    # Format: gpu:type:N or gpu:type:N(IDX:...)
                    gres_parts = gres_item.split(":")
                    if len(gres_parts) >= 3:
                        count_part = gres_parts[2].split("(")[
                            0
                        ]  # Remove (IDX:...) if present
                        try:
                            alloc_gpus = int(count_part)
                        except ValueError:
                            alloc_gpus = 0
                    break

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

    # Now query all running jobs on these nodes
    cmd = [
        "squeue",
        "--states=RUNNING",
        "--nodelist=" + nodelist,
        "--format=%i|%u|%a|%q|%N|%Q|%t|%C|%m|%b|%P",
        "--noheader",
    ]

    output = run_command(cmd)

    # Initialize statistics for each node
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

    # Collect jobs that need AllocTRES lookup
    jobs_needing_lookup = []
    job_info_map = {}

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

        # Expand nodelist to get all nodes this job is running on
        job_nodes = expand_nodelist(job_nodelist)

        # Parse GPU count from tres_per_node
        gpu_count = 0
        if tres_per_node and tres_per_node != "N/A" and "gpu:" in tres_per_node.lower():
            for tres_item in tres_per_node.split(","):
                if "gpu:" in tres_item.lower():
                    parts_gpu = tres_item.split(":")
                    if len(parts_gpu) >= 3:
                        try:
                            gpu_count = int(parts_gpu[2])
                        except ValueError:
                            gpu_count = 0
                    break

        # Convert memory to GB
        # Note: squeue %m returns memory per core, so multiply by number of cores
        mem_gb = 0.0
        try:
            cpus_int = int(cpus)
        except ValueError:
            cpus_int = 1
        mem_converted = convert_memory_to_gb(mem, cpus_int)
        if mem_converted and mem_converted != "N/A":
            try:
                mem_gb = float(mem_converted.replace("GB", ""))
            except (ValueError, AttributeError):
                mem_gb = 0.0



        is_preemptable = "preempt" in qos.lower()

        # Store job info for potential lookup
        job_info_map[job_id] = {
            "nodes": job_nodes,
            "cpus": cpus_int,
            "mem_gb": mem_gb,
            "gpus": gpu_count,
            "is_preemptable": is_preemptable,
            "partition": partition,
        }

        # Mark for lookup if no GPU info from tres_per_node
        if gpu_count == 0:
            jobs_needing_lookup.append(job_id)

    # Batch lookup for jobs needing AllocTRES
    if jobs_needing_lookup:
        cmd = ["scontrol", "show", "job", "-o"]
        output = run_command(cmd)

        if output:
            jobs_needing_lookup_set = set(jobs_needing_lookup)
            for line in output.split("\n"):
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

                if (
                    not job_id
                    or job_id not in jobs_needing_lookup_set
                    or job_state != "RUNNING"
                ):
                    continue

                if job_id not in job_info_map:
                    continue

                # Parse AllocTRES
                for field in line.split():
                    if field.startswith("AllocTRES="):
                        tres_str = field.split("=", 1)[1]
                        for item in tres_str.split(","):
                            if item.startswith("gres/gpu=") and ":" not in item:
                                try:
                                    job_info_map[job_id]["gpus"] = int(
                                        item.split("=")[1]
                                    )
                                except (ValueError, IndexError):
                                    pass
                            elif item.startswith("mem="):
                                try:
                                    mem_str = item.split("=")[1]
                                    if mem_str.endswith("G"):
                                        job_info_map[job_id]["mem_gb"] = float(
                                            mem_str[:-1]
                                        )
                                    elif mem_str.endswith("M"):
                                        job_info_map[job_id]["mem_gb"] = (
                                            float(mem_str[:-1]) / 1024.0
                                        )
                                    elif mem_str.endswith("K"):
                                        job_info_map[job_id]["mem_gb"] = (
                                            float(mem_str[:-1]) / 1024.0 / 1024.0
                                        )
                                    else:
                                        job_info_map[job_id]["mem_gb"] = (
                                            float(mem_str) / 1024.0
                                        )
                                except (ValueError, IndexError):
                                    pass
                        break

    # Now aggregate statistics per node
    for job_id, job_info in job_info_map.items():
        job_nodes = job_info["nodes"]
        cpus = job_info["cpus"]
        mem_gb = job_info["mem_gb"]
        gpus = job_info["gpus"]
        is_preemptable = job_info["is_preemptable"]
        partition = job_info["partition"]

        # Distribute resources across nodes (assume even distribution)
        num_nodes = len(job_nodes)
        if num_nodes > 0:
            cpus_per_node = cpus / num_nodes
            mem_per_node = mem_gb / num_nodes
            gpus_per_node = gpus / num_nodes

            for node in job_nodes:
                if node in node_stats:
                    # Set partition if not set
                    if not node_stats[node]["partition"]:
                        node_stats[node]["partition"] = partition

                    if is_preemptable:
                        node_stats[node]["preemptable_jobs"] += 1
                        node_stats[node]["preemptable_resources"]["cpus"] += (
                            cpus_per_node
                        )
                        node_stats[node]["preemptable_resources"]["mem_gb"] += (
                            mem_per_node
                        )
                        node_stats[node]["preemptable_resources"]["gpus"] += (
                            gpus_per_node
                        )
                    else:
                        node_stats[node]["non_preemptable_jobs"] += 1
                        node_stats[node]["non_preemptable_resources"]["cpus"] += (
                            cpus_per_node
                        )
                        node_stats[node]["non_preemptable_resources"]["mem_gb"] += (
                            mem_per_node
                        )
                        node_stats[node]["non_preemptable_resources"]["gpus"] += (
                            gpus_per_node
                        )

    return node_stats


def display_node_job_statistics(node_stats: Dict[str, Dict]) -> None:
    """
    Display per-node job statistics in a formatted table, including free/available resources.

    Args:
        node_stats: Dictionary from get_node_job_statistics
    """
    if not node_stats:
        trace_log("No node statistics to display")
        return

    # Calculate totals
    total_preempt_jobs = sum(stats["preemptable_jobs"] for stats in node_stats.values())
    total_non_preempt_jobs = sum(
        stats["non_preemptable_jobs"] for stats in node_stats.values()
    )
    total_preempt_cpus = sum(
        stats["preemptable_resources"]["cpus"] for stats in node_stats.values()
    )
    total_non_preempt_cpus = sum(
        stats["non_preemptable_resources"]["cpus"] for stats in node_stats.values()
    )
    total_preempt_mem = sum(
        stats["preemptable_resources"]["mem_gb"] for stats in node_stats.values()
    )
    total_non_preempt_mem = sum(
        stats["non_preemptable_resources"]["mem_gb"] for stats in node_stats.values()
    )
    total_preempt_gpus = sum(
        stats["preemptable_resources"]["gpus"] for stats in node_stats.values()
    )
    total_non_preempt_gpus = sum(
        stats["non_preemptable_resources"]["gpus"] for stats in node_stats.values()
    )
    total_free_cpus = sum(
        stats["free_resources"]["cpus"] for stats in node_stats.values()
    )
    total_free_mem = sum(
        stats["free_resources"]["mem_gb"] for stats in node_stats.values()
    )
    total_free_gpus = sum(
        stats["free_resources"]["gpus"] for stats in node_stats.values()
    )

    # Single-line summary for info level
    logger.info(f"node_stats nodes={len(node_stats)} free_cpus={total_free_cpus:.0f} free_mem_gb={total_free_mem:.1f} free_gpus={total_free_gpus:.0f} preempt_jobs={total_preempt_jobs} preempt_cpus={total_preempt_cpus:.0f} preempt_mem_gb={total_preempt_mem:.1f} preempt_gpus={total_preempt_gpus:.0f} non_preempt_jobs={total_non_preempt_jobs}")

    # Detailed table output only in verbose mode
    if VERBOSITY < 1:
        return

    verbose_log("")
    verbose_log("=" * 150)
    verbose_log("PER-NODE JOB STATISTICS")
    verbose_log("=" * 150)

    # Group nodes by partition
    nodes_by_partition = defaultdict(list)
    for node, stats in node_stats.items():
        partition = stats.get("partition", "unknown")
        nodes_by_partition[partition].append((node, stats))

    # Display per partition
    for partition in sorted(nodes_by_partition.keys()):
        nodes_list = nodes_by_partition[partition]
        verbose_log(f"Partition: {partition} ({len(nodes_list)} nodes)")

        # Prepare rows for table
        rows = []
        for node, stats in sorted(nodes_list):
            rows.append([
                node,
                int(stats["free_resources"]["cpus"]),
                int(stats["free_resources"]["mem_gb"]),
                int(stats["free_resources"]["gpus"]),
                stats["preemptable_jobs"],
                int(stats["preemptable_resources"]["cpus"]),
                int(stats["preemptable_resources"]["mem_gb"]),
                int(stats["preemptable_resources"]["gpus"]),
                stats["non_preemptable_jobs"],
                int(stats["non_preemptable_resources"]["cpus"]),
                int(stats["non_preemptable_resources"]["mem_gb"]),
                int(stats["non_preemptable_resources"]["gpus"]),
            ])

        # Define columns (condensed)
        columns = [
            TableColumn("Node", 16, "left"),
            TableColumn("Fr-CPU", 7, "right"),
            TableColumn("Fr-Mem", 7, "right"),
            TableColumn("Fr-GPU", 7, "right"),
            TableColumn("Premt", 6, "right"),
            TableColumn("P-CPU", 6, "right"),
            TableColumn("P-Mem", 6, "right"),
            TableColumn("P-GPU", 6, "right"),
            TableColumn("NonPr", 6, "right"),
            TableColumn("N-CPU", 6, "right"),
            TableColumn("N-Mem", 6, "right"),
            TableColumn("N-GPU", 6, "right"),
        ]

        display_table("", columns, rows, log_level="debug", separator_width=110)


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
    debug_log("STEP 1: ANALYZING RESOURCE REQUIREMENTS")
    # Sort pending jobs by resource requirements (largest first) to prioritize
    sorted_pending = sorted(
        pending_jobs,
        key=lambda j: (
            int(parse_tres_value(j.get("gpus", "0"))),
            parse_tres_value(j.get("mem", "0"), is_memory=True),
            parse_tres_value(j.get("cpus", "0")),
        ),
        reverse=True,
    )

    # Use all pending jobs
    target_jobs = sorted_pending

    # Calculate resources needed for all pending jobs
    max_cpus_needed = 0.0
    max_mem_needed = 0.0
    max_gpus_needed = 0
    target_cpus_needed = 0.0
    target_mem_needed = 0.0
    target_gpus_needed = 0

    # Also calculate total to give context
    total_cpus_needed = 0.0
    total_mem_needed = 0.0
    total_gpus_needed = 0

    total_pending_job_count = 0
    for job in pending_jobs:
        job_count = parse_job_array_count(job.get("job_id", ""))
        total_pending_job_count += job_count

        cpus = parse_tres_value(job.get("cpus", "0"))
        mem = parse_tres_value(job.get("mem", "0"), is_memory=True)
        gpus = int(parse_tres_value(job.get("gpus", "0")))

        max_cpus_needed = max(max_cpus_needed, cpus)
        max_mem_needed = max(max_mem_needed, mem)
        max_gpus_needed = max(max_gpus_needed, gpus)

        # Multiply by job_count for arrays (each array task needs these resources)
        total_cpus_needed += cpus * job_count
        total_mem_needed += mem * job_count
        total_gpus_needed += gpus * job_count

    for job in target_jobs:
        job_count = parse_job_array_count(job.get("job_id", ""))
        cpus = parse_tres_value(job.get("cpus", "0"))
        mem = parse_tres_value(job.get("mem", "0"), is_memory=True)
        gpus = int(parse_tres_value(job.get("gpus", "0")))

        # Multiply by job_count for arrays
        target_cpus_needed += cpus * job_count
        # For memory, we still use max (largest job) since jobs can run on different nodes
        # Only the largest job's memory needs to fit on a single node
        target_mem_needed = max(target_mem_needed, mem)
        target_gpus_needed += gpus * job_count

    debug_log(f"  Total pending jobs: {total_pending_job_count} | Largest: {max_cpus_needed:.0f} CPUs, {max_mem_needed:.1f}GB mem, {max_gpus_needed} GPUs | All jobs: {target_cpus_needed:.0f} CPUs, {target_mem_needed:.1f}GB mem, {target_gpus_needed} GPUs (CPUs/GPUs summed, Memory: largest must fit single node)")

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
    # Use target_mem_needed (which is max of batch jobs) for memory constraint
    mem_needed_from_jobs = target_mem_needed - max_free_mem
    memory_already_satisfied = (
        (max_free_mem >= target_mem_needed) if target_mem_needed > 0 else True
    )

    if mem_needed_from_jobs > 0 and node_mem_info:
        debug_log(f"STEP 2: MEMORY ANALYSIS (Per-Node) - Target: {target_mem_needed:.1f}GB | Free: {max_free_mem:.1f}GB (max) | Need to free: {mem_needed_from_jobs:.1f}GB")

        for node_name in sorted(jobs_by_node.keys()):
            if node_name not in node_mem_info:
                continue

            free_mem = node_mem_info[node_name]["free_mem_gb"]
            node_jobs = jobs_by_node[node_name]

            # Sort node's jobs by priority (same as global sort)
            node_jobs_sorted = sorted(
                node_jobs,
                key=lambda j: (
                    int(j.get("priority", 0)),
                    "default" not in parse_account(j.get("account", ""))["repo"].lower(),
                ),
            )

            # Calculate total memory of ALL preemptable jobs on this node
            total_preemptable_mem = sum(
                parse_tres_value(job.get("mem", "0"), is_memory=True)
                for job in node_jobs
            )

            # Calculate how many jobs we need to kill to get enough memory
            cumulative_mem = 0.0
            jobs_needed_on_node = 0

            for job in node_jobs_sorted:
                job_mem = parse_tres_value(job.get("mem", "0"), is_memory=True)
                cumulative_mem += job_mem
                jobs_needed_on_node += 1
                total_so_far = free_mem + cumulative_mem

                if free_mem + cumulative_mem >= target_mem_needed:
                    break

            # Check if this node can satisfy the memory requirement
            total_available = free_mem + cumulative_mem

            # Also verify the node has enough total capacity to fit the pending job
            # alongside non-terminatable jobs
            # Non-terminatable memory = total allocated - ALL preemptable jobs (not just ones we're killing)
            total_node_mem = node_mem_info[node_name]["total_mem_gb"]
            non_terminatable_mem = node_mem_info[node_name]["allocated_mem_gb"] - total_preemptable_mem

            # Node is only viable if: non-terminatable jobs + pending job <= total capacity
            fits_on_node = (non_terminatable_mem + target_mem_needed) <= total_node_mem

            if total_available >= target_mem_needed and fits_on_node:
                # This node is viable
                if best_node_for_mem is None or jobs_needed_on_node < len(
                    best_node_jobs_needed
                ):
                    best_node_for_mem = node_name
                    best_node_mem_freed = cumulative_mem
                    best_node_jobs_needed = node_jobs_sorted[:jobs_needed_on_node]
                    debug_log(f"  Node {node_name} accepted: can free {cumulative_mem:.1f}GB ({jobs_needed_on_node} preemptable jobs), non-terminatable={non_terminatable_mem:.1f}GB, pending needs {target_mem_needed:.1f}GB, total capacity={total_node_mem:.1f}GB, would use {non_terminatable_mem + target_mem_needed:.1f}GB")
            elif total_available >= target_mem_needed and not fits_on_node:
                # Log why this node was rejected despite having enough to free
                debug_log(f"  Node {node_name} rejected: killing {jobs_needed_on_node} preemptable job(s) would free {cumulative_mem:.1f}GB, but non-preemptable jobs use {non_terminatable_mem:.1f}GB + pending job needs {target_mem_needed:.1f}GB = {non_terminatable_mem + target_mem_needed:.1f}GB > node capacity {total_node_mem:.1f}GB (total {len(node_jobs)} preemptable jobs on node: {total_preemptable_mem:.1f}GB)")
            elif total_available < target_mem_needed:
                # Not enough memory even after killing all preemptable jobs
                debug_log(f"  Node {node_name} skipped: can only free {cumulative_mem:.1f}GB + {free_mem:.1f}GB free = {total_available:.1f}GB < {target_mem_needed:.1f}GB needed")

        if best_node_for_mem:
            debug_log(f"  Memory Decision: Node {best_node_for_mem} | Free: {node_mem_info[best_node_for_mem]['free_mem_gb']:.1f}GB + Will free: {best_node_mem_freed:.1f}GB ({len(best_node_jobs_needed)} jobs) = {node_mem_info[best_node_for_mem]['free_mem_gb'] + best_node_mem_freed:.1f}GB / {target_mem_needed:.1f}GB needed")
        else:
            debug_log(f"  Cannot satisfy {target_mem_needed:.1f}GB memory requirement on any single node")
    elif memory_already_satisfied and node_mem_info:
        # Find which node has the most free memory - this is the best node to use
        best_node_for_mem = max(
            node_mem_info.keys(), key=lambda n: node_mem_info[n]["free_mem_gb"]
        )
        debug_log(f"STEP 2: MEMORY ANALYSIS (Per-Node) - Target: {target_mem_needed:.1f}GB | Sufficient memory available: {max_free_mem:.1f}GB on {best_node_for_mem} (no jobs to kill)")

    debug_log(f"STEP 3: CPU & GPU ANALYSIS (aggregates across nodes) - Target: CPUs={target_cpus_needed:.0f}, GPUs={target_gpus_needed} | Evaluating preemptable jobs (by priority, lowest first)")

    # Calculate cumulative CPUs and GPUs (these CAN be aggregated across nodes)
    cumulative_cpus = 0.0
    cumulative_gpus = 0

    min_jobs_needed = 0
    jobs_for_cpu = 0 if target_cpus_needed > 0 else -1  # -1 means "already satisfied"
    # Memory is satisfied if: no memory needed, enough free memory, or we found jobs to kill
    # Use -1 for already satisfied, 0 for not yet met, or count of jobs needed
    if best_node_jobs_needed:
        jobs_for_mem = len(best_node_jobs_needed)
    elif memory_already_satisfied:
        jobs_for_mem = -1  # Already satisfied, no jobs needed
    else:
        jobs_for_mem = 0  # Not yet satisfied
    jobs_for_gpu = 0 if target_gpus_needed > 0 else -1

    # Create set of job IDs that need to be killed for memory
    mem_job_ids = (
        {job["job_id"] for job in best_node_jobs_needed}
        if best_node_jobs_needed
        else set()
    )

    # Track which jobs contribute to requirements
    cpu_satisfied_at = None
    gpu_satisfied_at = None

    for idx, job in enumerate(terminatable_jobs, 1):
        job_cpus = parse_tres_value(job.get("cpus", "0"))
        job_gpus = int(parse_tres_value(job.get("gpus", "0")))
        job_mem = parse_tres_value(job.get("mem", "0"), is_memory=True)

        cumulative_cpus += job_cpus
        cumulative_gpus += job_gpus

        # Mark if this is a memory-required job
        is_mem_job = job["job_id"] in mem_job_ids
        mem_marker = " [REQUIRED FOR MEMORY]" if is_mem_job else ""

        # Check if we've met CPU requirement (for target batch)
        if jobs_for_cpu == 0 and cumulative_cpus >= target_cpus_needed:
            jobs_for_cpu = idx
            cpu_satisfied_at = idx

        # Check if we've met GPU requirement (for target batch)
        if jobs_for_gpu == 0 and cumulative_gpus >= target_gpus_needed:
            jobs_for_gpu = idx
            gpu_satisfied_at = idx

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

            mem_status = f"Memory: {jobs_for_mem} job(s) required (provide {mem_jobs_cpus:.0f} CPUs, {mem_jobs_gpus} GPUs)" if jobs_for_mem > 0 else "Memory: Already satisfied"
            cpu_status = f"CPU: Satisfied at job #{cpu_satisfied_at}" if cpu_satisfied_at else "CPU: Already satisfied"
            gpu_status = f"GPU: Satisfied at job #{gpu_satisfied_at}" if gpu_satisfied_at else "GPU: Already satisfied"
            debug_log(f"STEP 4: DETERMINING MINIMUM JOB SET - {mem_status} | {cpu_status} | {gpu_status}")

            # Do memory jobs alone satisfy all requirements?
            if (
                jobs_for_mem > 0
                and mem_jobs_cpus >= target_cpus_needed
                and mem_jobs_gpus >= target_gpus_needed
            ):
                # Memory jobs provide everything we need
                min_jobs_needed = jobs_for_mem
                debug_log(f"Decision: Memory-required jobs ALONE satisfy ALL requirements, min_jobs_to_kill={min_jobs_needed}")
            else:
                # Need additional jobs beyond memory jobs for CPU/GPU
                min_jobs_needed = max(
                    jobs_for_cpu if jobs_for_cpu > 0 else 0,
                    jobs_for_mem if jobs_for_mem > 0 else 0,
                    jobs_for_gpu if jobs_for_gpu > 0 else 0,
                )
                debug_log(
                    f"Decision: Need additional jobs beyond memory requirement, min_jobs_to_kill={min_jobs_needed} "
                    f"(max of: CPU={jobs_for_cpu if jobs_for_cpu > 0 else 0}, "
                    f"MEM={jobs_for_mem if jobs_for_mem > 0 else 0}, "
                    f"GPU={jobs_for_gpu if jobs_for_gpu > 0 else 0})"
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
    insufficient_cpus = cumulative_cpus < target_cpus_needed
    insufficient_mem = (
        (best_node_mem_freed + max_free_mem < target_mem_needed)
        if target_mem_needed > 0
        else False
    )
    debug_log(f"insufficient_mem calculation: best_node_mem_freed={best_node_mem_freed:.1f}GB + max_free_mem={max_free_mem:.1f}GB = {best_node_mem_freed + max_free_mem:.1f}GB < target_mem_needed={target_mem_needed:.1f}GB => insufficient_mem={insufficient_mem}")
    insufficient_gpus = cumulative_gpus < target_gpus_needed

    return {
        "min_jobs_needed": min_jobs_needed,
        "jobs_for_cpu": display_jobs_for_cpu,
        "jobs_for_mem": display_jobs_for_mem,
        "jobs_for_gpu": display_jobs_for_gpu,
        "total_cpus_needed": target_cpus_needed,
        "total_mem_needed": target_mem_needed,
        "total_gpus_needed": target_gpus_needed,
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


def display_pending_jobs_summary(pending_jobs: List[Dict]) -> None:
    """
    Display summary of pending jobs in a single consolidated table.

    Args:
        pending_jobs: List of pending job dictionaries
    """
    if not pending_jobs:
        trace_log("No pending jobs to summarize")
        return

    # Aggregate statistics by (facility, repo, user) tuple
    def make_entry_stats():
        return {
            "jobs": 0,
            "exclusive_jobs": 0,
            "cpus": 0,
            "mem_gb": 0.0,
            "gpus": 0,
            "partitions": set(),
        }

    entry_stats = defaultdict(make_entry_stats)

    # Overall totals
    total_jobs = 0
    total_exclusive_jobs = 0
    total_cpus = 0
    total_mem_gb = 0.0
    total_gpus = 0

    for job in pending_jobs:
        parsed = parse_account(job["account"])
        facility = parsed["facility"]
        repo = parsed["repo"] or "default"
        user = job["user"]
        partition = job["partition"]

        # Get job count (handles job arrays)
        job_count = parse_job_array_count(job.get("job_id", ""))

        # Check if job is exclusive
        is_exclusive = job.get("exclusive", False)

        # Parse resources
        try:
            cpus = int(job.get("cpus", 0))
        except (ValueError, TypeError):
            cpus = 0

        try:
            mem_str = job.get("mem", "0GB")
            if isinstance(mem_str, str):
                if mem_str.endswith("GB"):
                    mem_gb = float(mem_str[:-2])
                elif mem_str.endswith("MB"):
                    mem_gb = float(mem_str[:-2]) / 1024.0
                else:
                    mem_gb = 0.0
            else:
                mem_gb = 0.0
        except (ValueError, TypeError):
            mem_gb = 0.0

        try:
            gpus = int(job.get("gpus", 0))
        except (ValueError, TypeError):
            gpus = 0

        # Create key for this facility/repo/user combination
        key = (facility, repo, user)

        # Update stats for this entry (multiply by job_count for arrays)
        entry_stats[key]["jobs"] += job_count
        if is_exclusive:
            entry_stats[key]["exclusive_jobs"] += job_count
        entry_stats[key]["cpus"] += cpus * job_count
        entry_stats[key]["mem_gb"] += mem_gb * job_count
        entry_stats[key]["gpus"] += gpus * job_count
        entry_stats[key]["partitions"].add(partition)

        # Update totals (multiply by job_count for arrays)
        total_jobs += job_count
        if is_exclusive:
            total_exclusive_jobs += job_count
        total_cpus += cpus * job_count
        total_mem_gb += mem_gb * job_count
        total_gpus += gpus * job_count

    # Detailed table only in verbose mode
    if VERBOSITY < 1:
        return

    verbose_log("")
    verbose_log("=" * 100)
    verbose_log("PENDING JOBS SUMMARY")
    verbose_log("=" * 100)

    # Display single consolidated table
    # Sort entries by facility, then repo, then user
    sorted_entries = sorted(
        entry_stats.items(), key=lambda x: (x[0][0], x[0][1], x[0][2])
    )

    # Prepare rows for table
    rows = []
    for (facility, repo, user), stats in sorted_entries:
        # Get first partition for display (most common case)
        partition = sorted(stats["partitions"])[0] if stats["partitions"] else "?"

        # Use condensed scope format: facility:repo/user@partition
        scope = f"{facility}:{repo}/{user}@{partition}"
        if len(stats["partitions"]) > 1:
            scope += f"+{len(stats['partitions'])-1}"  # Indicate multiple partitions

        rows.append([
            scope,
            stats['jobs'],
            stats['exclusive_jobs'],
            stats['cpus'],
            f"{stats['mem_gb']:.0f}",
            stats['gpus'],
        ])

    # Define columns
    columns = [
        TableColumn("Scope", 40, "left"),
        TableColumn("Jobs", 5, "right"),
        TableColumn("Excl", 4, "right"),
        TableColumn("CPUs", 5, "right"),
        TableColumn("Mem", 6, "right"),
        TableColumn("GPUs", 4, "right"),
    ]

    display_table("", columns, rows, log_level="debug", separator_width=80)


def display_resource_analysis(analysis: Dict, partition: str = "unknown", account: str = "unknown") -> None:
    """Display resource requirements analysis results.

    Args:
        analysis: Analysis results dictionary from calculate_minimum_jobs_needed
        partition: Name of the partition being analyzed
        account: Account being analyzed (used to extract facility)
    """
    # Extract facility from account
    parsed = parse_account(account)
    facility = parsed["facility"] if parsed["facility"] else "unknown"
    total_mem_freed = analysis["cumulative_mem_at_min"] + analysis["free_mem_available"]

    # Build status indicators
    cpu_ok = not analysis["insufficient_cpus"]
    mem_ok = not analysis["insufficient_mem"]
    gpu_ok = not analysis["insufficient_gpus"]

    # Single-line summary for info level
    logger.info(
        f"resource_analysis facility={facility} partition={partition} min_jobs_to_kill={analysis['min_jobs_needed']} "
        f"cpus_freed={analysis['cumulative_cpus_at_min']:.0f}/{analysis['total_cpus_needed']:.0f} "
        f"mem_freed_gb={total_mem_freed:.1f}/{analysis['total_mem_needed']:.1f} "
        f"gpus_freed={analysis['cumulative_gpus_at_min']}/{analysis['total_gpus_needed']} "
        f"cpu_ok={cpu_ok} mem_ok={mem_ok} gpu_ok={gpu_ok}"
    )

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
                f"mem={analysis['total_mem_needed']:.1f}GB_needed/{total_mem_available:.1f}GB_available"
            )
        if analysis["insufficient_cpus"]:
            issues.append(
                f"cpus={analysis['total_cpus_needed']:.0f}_needed/{analysis['cumulative_cpus_at_min']:.0f}_available"
            )
        if analysis["insufficient_gpus"]:
            issues.append(
                f"gpus={analysis['total_gpus_needed']}_needed/{analysis['cumulative_gpus_at_min']}_available"
            )

        part_qos = format_partition_qos(partition=partition, qos=None)
        part_display = part_qos if part_qos else partition
        debug_log(f"insufficient_resources facility={facility} partition={part_display} {' '.join(issues)}")


def select_jobs_to_terminate(sorted_jobs: List[Dict], analysis: Dict, node_mem_info: Optional[Dict[str, Dict[str, float]]] = None) -> List[Dict]:
    """
    Select which jobs to terminate based on resource requirements.

    Args:
        sorted_jobs: List of preemptable jobs sorted by priority
        analysis: Analysis results from calculate_minimum_jobs_needed
        node_mem_info: Optional node memory information for filtering viable nodes

    Returns:
        List of jobs to terminate
    """
    # If resources are insufficient even after killing all preemptable jobs, don't kill any
    # This prevents pointless terminations when the pending job cannot be satisfied
    debug_log(f"select_jobs_to_terminate: insufficient_mem={analysis.get('insufficient_mem')}, insufficient_cpus={analysis.get('insufficient_cpus')}, insufficient_gpus={analysis.get('insufficient_gpus')}")
    debug_log(f"select_jobs_to_terminate: total_mem_needed={analysis.get('total_mem_needed')}, best_node_for_mem={analysis.get('best_node_for_mem')}, mem_job_ids={analysis.get('mem_job_ids')}")

    if analysis.get("insufficient_mem"):
        debug_log("insufficient_mem reason=no_single_node_can_satisfy action=skip_termination")
        return []
    if analysis.get("insufficient_cpus"):
        debug_log("insufficient_cpus reason=cannot_satisfy_after_killing_all action=skip_termination")
        return []
    if analysis.get("insufficient_gpus"):
        debug_log("insufficient_gpus reason=cannot_satisfy_after_killing_all action=skip_termination")
        return []

    jobs_to_terminate = []
    mem_job_ids = analysis.get("mem_job_ids", set())

    # Get the memory requirement and best node for memory
    mem_needed = analysis.get("total_mem_needed", 0)
    best_node_for_mem = analysis.get("best_node_for_mem")

    # Build a set of nodes that can satisfy the memory requirement
    # A node is viable if:
    # 1. It's the best node for memory (already validated in calculate_minimum_jobs_needed), OR
    # 2. It has enough free memory already (no need to kill jobs for memory)
    viable_nodes = set()
    if best_node_for_mem:
        viable_nodes.add(best_node_for_mem)

    # Also add nodes that have enough free memory without killing any jobs
    if node_mem_info and mem_needed > 0:
        for node_name, node_info in node_mem_info.items():
            if node_info.get("free_mem_gb", 0) >= mem_needed:
                viable_nodes.add(node_name)
    elif mem_needed == 0:
        # No memory requirement - all nodes are viable
        for job in sorted_jobs:
            viable_nodes.update(job.get("nodes", []))

    # If we have viable nodes, filter jobs to only those on viable nodes
    # This prevents killing jobs on nodes that can't help satisfy memory requirements
    if viable_nodes:
        debug_log(f"Viable nodes for memory requirement ({mem_needed:.1f}GB): {', '.join(sorted(viable_nodes))}")

    # First, add all jobs needed for memory (these MUST be killed together on same node)
    mem_jobs = []
    for job in sorted_jobs:
        if job["job_id"] in mem_job_ids:
            mem_jobs.append(job)
            jobs_to_terminate.append(job)

    # Check if memory jobs alone satisfy all requirementsxs
    if mem_jobs:
        mem_jobs_cpus = sum(parse_tres_value(j.get("cpus", "0")) for j in mem_jobs)
        mem_jobs_gpus = sum(int(parse_tres_value(j.get("gpus", "0"))) for j in mem_jobs)

        if (
            mem_jobs_cpus >= analysis["total_cpus_needed"]
            and mem_jobs_gpus >= analysis["total_gpus_needed"]
        ):
            # Memory jobs provide everything - don't add more
            pass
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

            # If still need more, add from viable nodes only (not any node)
            for job in sorted_jobs:
                if (
                    job["job_id"] not in mem_job_ids
                    and len(jobs_to_terminate) < analysis["min_jobs_needed"]
                    and job not in jobs_to_terminate
                ):
                    # Only add if job is on a viable node
                    job_nodes = set(job.get("nodes", []))
                    if job_nodes & viable_nodes:
                        jobs_to_terminate.append(job)
    else:
        # No memory jobs needed (memory already satisfied with free memory on some node)
        # Note: insufficient_mem case is handled at the start of this function
        cpus_needed = analysis["total_cpus_needed"]
        gpus_needed = analysis["total_gpus_needed"]

        # Group jobs by node to find if any single node can satisfy all requirements
        # Only consider viable nodes (those that can satisfy memory requirement)
        jobs_by_node = defaultdict(list)
        for job in sorted_jobs:
            for node in job.get("nodes", []):
                # Only include jobs on viable nodes
                if node in viable_nodes:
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
            debug_log(f"Optimized: All requirements satisfied by killing {len(best_single_node_jobs)} job(s) on single node {best_single_node}")
        else:
            # No single node can satisfy requirements, fall back to multi-node approach
            # Only use jobs from viable nodes
            best_node = analysis.get("best_node_for_mem")

            if best_node:
                # First, add jobs from the node with most free memory
                for job in sorted_jobs:
                    if len(jobs_to_terminate) < analysis[
                        "min_jobs_needed"
                    ] and best_node in job.get("nodes", []):
                        jobs_to_terminate.append(job)

            # Add more jobs from viable nodes only (not any node)
            for job in sorted_jobs:
                if (
                    job not in jobs_to_terminate
                    and len(jobs_to_terminate) < analysis["min_jobs_needed"]
                ):
                    # Only add if job is on a viable node
                    job_nodes = set(job.get("nodes", []))
                    if job_nodes & viable_nodes:
                        jobs_to_terminate.append(job)

    return jobs_to_terminate


def display_all_jobs_with_status(
    sorted_jobs: List[Dict], jobs_to_terminate: List[Dict]
) -> None:
    """Display all jobs with their termination status."""
    # Single-line summary for info level
    logger.info(f"terminatable_jobs total={len(sorted_jobs)} to_kill={len(jobs_to_terminate)} to_preserve={len(sorted_jobs) - len(jobs_to_terminate)}")

    # Detailed table only in verbose mode
    if VERBOSITY < 1:
        return

    verbose_log("=" * 70)
    verbose_log("ALL TERMINATABLE JOBS (Sorted by Priority)")
    verbose_log("=" * 70)

    # Print header
    header = f"{'Status':<7} {'#':<4} {'Job ID':<14} {'Scope':<40} {'Priority':<8} {'CPUs':<5} {'Mem':<8} {'GPUs':<5} {'Nodes':<5} {'Nodelist'}"
    verbose_log(header)
    verbose_log("-" * 140)

    # Create a set of job IDs that will be killed for fast lookup
    jobs_to_kill_ids = {job["job_id"] for job in jobs_to_terminate}

    for idx, job in enumerate(sorted_jobs, 1):
        node_count = len(job["nodes"])

        # Use condensed scope format
        scope = format_job_scope(
            account=job.get("account"),
            user=job.get("user"),
            partition=job.get("partition"),
            qos=job.get("qos")
        )
        if not scope:
            # Fallback if scope can't be formed
            scope = f"{job.get('account', 'N/A')}/{job.get('user', 'N/A')}"

        # Truncate scope if too long
        if len(scope) > 40:
            scope = scope[:37] + "..."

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

        line = f"{status:<7} {idx:<4} {job['job_id']:<14} {scope:<40} {job['priority']:<8} {cpus:<5} {mem:<8} {gpus:<5} {node_count:<5} {nodelist}"
        verbose_log(line)

    verbose_log("")


def execute_job_termination(
    jobs_to_terminate: List[Dict],
    sorted_jobs: List[Dict],
    analysis: Dict,
    dry_run: bool,
) -> None:
    """Execute or simulate job termination."""
    remaining_jobs = sorted_jobs[analysis["min_jobs_needed"] :]

    if dry_run:
        job_ids = [job["job_id"] for job in jobs_to_terminate]
        logger.info(f"dry_run jobs_to_terminate={len(jobs_to_terminate)} job_ids={','.join(job_ids)}")
    else:
        success_count = 0
        fail_count = 0

        for idx, job in enumerate(jobs_to_terminate, 1):
            scope = format_job_scope(
                account=job.get("account"),
                user=job.get("user"),
                partition=job.get("partition"),
                qos=job.get("qos"),
            )
            scope_kv = f" scope={scope}" if scope else ""

            if kill_job(job["job_id"]):
                logger.info(
                    f"job_canceled{scope_kv} job_id={job['job_id']} priority={job['priority']} nodes={len(job['nodes'])}"
                )
                success_count += 1
            else:
                logger.error(
                    f"job_cancel_failed{scope_kv} job_id={job['job_id']} priority={job['priority']} nodes={len(job['nodes'])}"
                )
                fail_count += 1

        logger.info(f"termination_complete success={success_count} failed={fail_count} preserved={len(remaining_jobs)}")


def group_jobs_by_partition(jobs: List[Dict]) -> Dict[str, List[Dict]]:
    """
    Group jobs by their partition.

    Args:
        jobs: List of job dictionaries

    Returns:
        Dictionary mapping partition names to lists of jobs
    """
    jobs_by_partition = defaultdict(list)
    for job in jobs:
        partition = job.get("partition", "unknown")
        jobs_by_partition[partition].append(job)
    return dict(jobs_by_partition)


def process_partition(
    partition: str,
    pending_jobs: List[Dict[str, str]],
    preemptable_jobs: List[Dict[str, str]],
    node_mem_info: Dict[str, Dict[str, float]],
) -> Dict:
    """
    Process a single partition independently to determine which jobs to kill.

    Args:
        partition: Name of the partition to process
        pending_jobs: Pending jobs in this partition
        preemptable_jobs: Preemptable jobs in this partition
        node_mem_info: Node memory information

    Returns:
        Dictionary with analysis results and jobs to terminate for this partition
    """
    verbose_log(f"Processing partition: {partition} with {len(pending_jobs)} pending, {len(preemptable_jobs)} preemptable")

    if not preemptable_jobs:
        verbose_log(
            f"no_preemptable_jobs partition={partition} reason=none_found"
        )
        return {
            "partition": partition,
            "pending_count": len(pending_jobs),
            "preemptable_count": 0,
            "jobs_to_terminate": [],
            "analysis": None,
        }

    # Sort preemptable jobs by priority
    sorted_jobs = sort_jobs_by_priority(preemptable_jobs)

    # Calculate resource requirements for this partition
    analysis = calculate_minimum_jobs_needed(pending_jobs, sorted_jobs, node_mem_info)

    # Select jobs to terminate
    jobs_to_terminate = select_jobs_to_terminate(sorted_jobs, analysis, node_mem_info)

    return {
        "partition": partition,
        "pending_count": len(pending_jobs),
        "preemptable_count": len(preemptable_jobs),
        "jobs_to_terminate": jobs_to_terminate,
        "sorted_jobs": sorted_jobs,
        "analysis": analysis,
    }


def process_facility_consolidation(account_results: List[Dict], preemptable_jobs: List[Dict[str, Any]]) -> None:
    """
    Analyze job placement at the facility level to identify opportunities for consolidation.

    This function groups accounts by facility and analyzes whether jobs from the same facility
    could be better consolidated onto the same nodes by strategically terminating preemptable jobs.

    Args:
        account_results: List of results from process_account for each account
        preemptable_jobs: List of all preemptable jobs
    """
    verbose_log("Analyzing job placement by facility to identify consolidation opportunities")

    # Group accounts by facility
    facility_groups: Dict[str, List[Dict]] = {}
    for result in account_results:
        account = result["account"]
        parsed = parse_account(account)
        facility = parsed["facility"]

        if facility not in facility_groups:
            facility_groups[facility] = []
        facility_groups[facility].append(result)

    verbose_log(f"Found {len(facility_groups)} unique facility/facilities: {', '.join(sorted(facility_groups.keys()))}")

    # Process each facility
    for facility in sorted(facility_groups.keys()):
        facility_accounts = facility_groups[facility]
        process_facility(facility, facility_accounts, preemptable_jobs)


def process_facility(facility: str, facility_accounts: List[Dict], preemptable_jobs: List[Dict[str, Any]]) -> None:
    """
    Process a single facility to analyze consolidation opportunities.

    Args:
        facility: Facility name
        facility_accounts: List of account results for this facility
        preemptable_jobs: List of all preemptable jobs
    """
    # Calculate facility-wide statistics
    total_accounts = len(facility_accounts)
    total_pending = sum(r["pending_count"] for r in facility_accounts)
    total_preemptable = sum(r["preemptable_count"] for r in facility_accounts)
    total_to_kill = sum(len(r["jobs_to_terminate"]) for r in facility_accounts)

    accounts_list = ','.join([result['account'] for result in facility_accounts])

    # Single-line summary for info level
    logger.info(f"facility_process facility={facility} accounts={total_accounts} pending={total_pending} preemptable={total_preemptable} to_terminate={total_to_kill}")

    # Get all jobs from this facility (both running and preemptable)
    # Exclude jobs with <facility>:default@<partition> accounts as they don't count against AssocGrpNodeLimit
    facility_preemptable = [
        j for j in preemptable_jobs
        if parse_account(j.get("account", ""))["facility"] == facility
        and parse_account(j.get("account", ""))["repo"] != "default"
    ]

    if not facility_preemptable:
        trace_log(f"No preemptable jobs from facility {facility}")
        return

    # Analyze node distribution
    node_distribution = analyze_facility_node_distribution(facility, facility_accounts, facility_preemptable)

    # Log nodes being considered for this facility with detailed job information
    facility_nodes = set()
    node_to_preemptable_jobs = {}  # Map nodes to their preemptable jobs

    for job in facility_preemptable:
        nodes = job.get("nodes", [])
        facility_nodes.update(nodes)

        # Track which jobs are on each node
        for node in nodes:
            if node not in node_to_preemptable_jobs:
                node_to_preemptable_jobs[node] = []
            node_to_preemptable_jobs[node].append(job)

    if facility_nodes and VERBOSITY >= 1:
        nodes_by_partition = {}
        for job in facility_preemptable:
            partition = job.get("partition", "unknown")
            if partition not in nodes_by_partition:
                nodes_by_partition[partition] = set()
            nodes_by_partition[partition].update(job.get("nodes", []))

        debug_log("")
        debug_log(f"Discovered Nodes with Preemptable Jobs for Facility '{facility}': {len(facility_nodes)} total nodes")
        debug_log("")

        for partition in sorted(nodes_by_partition.keys()):
            nodes = sorted(nodes_by_partition[partition])
            debug_log(f"  Partition '{partition}': {len(nodes)} nodes")

            for node in nodes:
                jobs_on_node = node_to_preemptable_jobs.get(node, [])
                total_mem_gb = sum(job.get("mem_gb", 0) for job in jobs_on_node)
                accounts_on_node = set(job.get("account", "") for job in jobs_on_node)

                debug_log(f"    Node: {node} jobs={len(jobs_on_node)} mem_gb={total_mem_gb:.2f} accounts={','.join(sorted(accounts_on_node))}")

                # Show job details for jobs that may be terminated
                for job in jobs_on_node:
                    job_id = job.get("job_id", "N/A")
                    account = job.get("account", "N/A")
                    user = job.get("user")
                    mem_gb = job.get("mem_gb", 0)
                    state = job.get("state", "N/A")
                    account_user = format_account_user(account=account, user=user)
                    account_display = account_user if account_user else account
                    debug_log(f"      job_id={job_id} account={account_display} mem_gb={mem_gb:.2f} state={state}")

        debug_log("")

    # Display node distribution analysis
    display_facility_node_analysis(facility, node_distribution)


def analyze_facility_node_distribution(
    facility: str,
    facility_accounts: List[Dict],
    facility_preemptable: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """
    Analyze how jobs from different accounts within the same facility are distributed across nodes.

    Args:
        facility: Facility name
        facility_accounts: List of account results for this facility
        facility_preemptable: List of preemptable jobs from this facility

    Returns:
        Dictionary containing node distribution analysis
    """
    # Map nodes to the accounts using them
    node_to_accounts: Dict[str, set] = {}
    node_to_jobs: Dict[str, List[Dict]] = {}

    for job in facility_preemptable:
        job_account = job.get("account", "")
        nodes = job.get("nodes", [])

        for node in nodes:
            if node not in node_to_accounts:
                node_to_accounts[node] = set()
                node_to_jobs[node] = []

            node_to_accounts[node].add(job_account)
            node_to_jobs[node].append(job)

    # Classify nodes by sharing pattern
    single_account_nodes = []  # Nodes used by only one account
    multi_account_nodes = []   # Nodes shared by multiple accounts

    for node, accounts in node_to_accounts.items():
        if len(accounts) == 1:
            single_account_nodes.append((node, list(accounts)[0]))
        else:
            multi_account_nodes.append((node, list(accounts)))

    # Calculate consolidation potential
    # Multi-account nodes represent fragmentation - consolidation opportunities
    fragmentation_score = len(multi_account_nodes) / len(node_to_accounts) if node_to_accounts else 0.0

    return {
        "total_nodes": len(node_to_accounts),
        "single_account_nodes": single_account_nodes,
        "multi_account_nodes": multi_account_nodes,
        "fragmentation_score": fragmentation_score,
        "node_to_accounts": node_to_accounts,
        "node_to_jobs": node_to_jobs,
    }


def display_facility_node_analysis(facility: str, distribution: Dict[str, Any]) -> None:
    """
    Display the node distribution analysis for a facility.

    Args:
        facility: Facility name
        distribution: Node distribution analysis dictionary
    """
    total_nodes = distribution["total_nodes"]
    single_account = len(distribution["single_account_nodes"])
    multi_account = len(distribution["multi_account_nodes"])
    fragmentation = distribution["fragmentation_score"]

    # Single-line summary for daemon mode
    single_pct = (single_account / total_nodes * 100) if total_nodes > 0 else 0
    multi_pct = (multi_account / total_nodes * 100) if total_nodes > 0 else 0
    logger.info(f"node_distribution facility={facility} total_nodes={total_nodes} single_account={single_account} multi_account={multi_account} fragmentation={fragmentation:.2f}")

    # Detailed output only in verbose mode
    if VERBOSITY < 1:
        return

    if fragmentation > 0.3:
        verbose_log(f"fragmentation_high facility={facility} status=multiple_accounts_sharing_nodes")
    elif fragmentation > 0.1:
        verbose_log(f"fragmentation_moderate facility={facility} status=some_node_sharing")
    else:
        verbose_log(f"fragmentation_low facility={facility} status=good_consolidation")

    # Show details of multi-account nodes
    if distribution["multi_account_nodes"]:
        verbose_log("Nodes with multiple accounts (consolidation opportunities):")
        for node, accounts in sorted(distribution["multi_account_nodes"][:10]):  # Show first 10
            accounts_str = ", ".join(sorted(accounts))
            job_count = len(distribution["node_to_jobs"][node])
            verbose_log(f"  {node}: {len(accounts)} accounts ({accounts_str}), {job_count} jobs")

        if len(distribution["multi_account_nodes"]) > 10:
            verbose_log(f"  ... and {len(distribution['multi_account_nodes']) - 10} more nodes")


def display_summary(account_results: List[Dict]) -> None:
    """
    Display a comprehensive summary of both account-based and facility-based processing.
    This provides a high-level overview without duplicating detailed output from previous steps.

    Args:
        account_results: List of results from process_account for each account
    """
    # Overall statistics
    total_to_kill = sum(len(r["jobs_to_terminate"]) for r in account_results)
    total_pending = sum(r["pending_count"] for r in account_results)
    total_preemptable = sum(r["preemptable_count"] for r in account_results)

    # Group by facility for summary
    facility_summary: Dict[str, Dict] = {}
    accounts_with_kills = 0
    accounts_at_limit = 0

    for result in account_results:
        account = result["account"]
        parsed = parse_account(account)
        facility = parsed["facility"]
        to_kill = len(result["jobs_to_terminate"])
        at_limit = result.get("at_limit", False)

        if to_kill > 0:
            accounts_with_kills += 1
        if at_limit:
            accounts_at_limit += 1

        if facility not in facility_summary:
            facility_summary[facility] = {
                "accounts": [],
                "total_pending": 0,
                "total_preemptable": 0,
                "total_to_kill": 0,
                "accounts_at_limit": 0
            }

        facility_summary[facility]["accounts"].append(account)
        facility_summary[facility]["total_pending"] += result["pending_count"]
        facility_summary[facility]["total_preemptable"] += result["preemptable_count"]
        facility_summary[facility]["total_to_kill"] += to_kill
        if at_limit:
            facility_summary[facility]["accounts_at_limit"] += 1

    # Single-line summary for daemon mode
    facility_names = ",".join(sorted(facility_summary.keys()))
    logger.info(f"summary accounts={len(account_results)} facilities={len(facility_summary)} pending={total_pending} preemptable={total_preemptable} to_kill={total_to_kill} accounts_with_kills={accounts_with_kills} accounts_at_limit={accounts_at_limit}")

    # Detailed output only in verbose mode
    if VERBOSITY < 1:
        return

    verbose_log("")
    verbose_log("=" * 100)
    verbose_log("SUMMARY")
    verbose_log("=" * 100)
    verbose_log(f"Overall: Accounts: {len(account_results)}, Pending: {total_pending}, Preemptable: {total_preemptable}, To terminate: {total_to_kill}")
    verbose_log(f"Facilities: {len(facility_summary)}, Accounts with kills: {accounts_with_kills}/{len(account_results)}, Accounts at limit: {accounts_at_limit}/{len(account_results)}")

    for facility in sorted(facility_summary.keys()):
        summary = facility_summary[facility]
        accounts_str = ', '.join(summary["accounts"])
        verbose_log(
            f"Facility '{facility}': {len(summary['accounts'])} accounts ({accounts_str}) | "
            f"Pending: {summary['total_pending']}, Preemptable: {summary['total_preemptable']}, "
            f"To kill: {summary['total_to_kill']}, At limit: {summary['accounts_at_limit']}"
        )


def display_consolidated_preemptable_jobs(account_results: List[Dict]) -> None:
    """
    Display a consolidated list of all currently running preemptable jobs with their termination status.
    Since preemptable jobs affect all accounts, we show them in a single unified list.

    Args:
        account_results: List of results from process_account for each account
    """
    # Collect all unique preemptable jobs across all accounts
    all_jobs_dict = {}  # job_id -> job dict
    jobs_to_kill_ids = set()

    for result in account_results:
        sorted_jobs = result.get("sorted_jobs", [])
        jobs_to_terminate = result["jobs_to_terminate"]

        for job in sorted_jobs:
            job_id = job["job_id"]
            if job_id not in all_jobs_dict:
                all_jobs_dict[job_id] = job

        for job in jobs_to_terminate:
            jobs_to_kill_ids.add(job["job_id"])

    if not all_jobs_dict:
        return

    # Sort jobs by priority (descending) then job_id
    all_jobs = sorted(all_jobs_dict.values(), key=lambda j: (-int(j["priority"]), j["job_id"]))

    # Single-line summary for daemon mode
    logger.info(f"preemptable_jobs total={len(all_jobs)} to_kill={len(jobs_to_kill_ids)} preserved={len(all_jobs) - len(jobs_to_kill_ids)}")

    # Detailed table output only in verbose mode
    if VERBOSITY < 1:
        return

    verbose_log("")
    verbose_log("=" * 80)
    verbose_log("CURRENTLY RUNNING PREEMPTABLE JOBS (CONSOLIDATED)")
    verbose_log("=" * 80)
    verbose_log(f"Total: {len(all_jobs)} | WILL BE KILLED: {len(jobs_to_kill_ids)} (★) | PRESERVED: {len(all_jobs) - len(jobs_to_kill_ids)} (○)")
    verbose_log("")

    # Print header
    header = f"{'St':<3} {'#':<4} {'Job ID':<14} {'Scope':<40} {'Pri':<5} {'CPUs':<5} {'Mem':<6} {'GPUs':<4} {'Nodes':<5} {'Nodelist'}"
    verbose_log(header)
    verbose_log("-" * 120)

    for idx, job in enumerate(all_jobs, 1):
        node_count = len(job["nodes"])

        # Use condensed scope format
        scope = format_job_scope(
            account=job.get("account"),
            user=job.get("user"),
            partition=job.get("partition"),
            qos=job.get("qos")
        )
        if not scope:
            # Fallback if scope can't be formed
            scope = f"{job.get('account', 'N/A')}/{job.get('user', 'N/A')}"

        # Truncate scope if too long
        if len(scope) > 40:
            scope = scope[:37] + "..."

        nodelist = job["nodelist"]
        if len(nodelist) > 20:
            nodelist = nodelist[:17] + "..."

        # Get TRES info
        cpus = job.get("cpus", "N/A")
        mem = job.get("mem", "N/A")
        # Remove GB suffix if present
        if isinstance(mem, str) and mem.endswith("GB"):
            mem = mem[:-2]
        gpus = job.get("gpus", "0")

        # Determine status marker
        if job["job_id"] in jobs_to_kill_ids:
            status = "★"
        else:
            status = "○"

        line = f"{status:<3} {idx:<4} {job['job_id']:<14} {scope:<40} {job['priority']:<5} {cpus:<5} {mem:<6} {gpus:<4} {node_count:<5} {nodelist}"
        verbose_log(line)


def execute_account_terminations(
    account_results: List[Dict],
    dry_run: bool,
    max_jobs_to_terminate: int = 10,
) -> None:
    """
    Execute or simulate job termination for all accounts.

    Args:
        account_results: List of results from process_account for each account
        dry_run: If True, only simulate the termination
        max_jobs_to_terminate: Maximum number of jobs to terminate (default: 10)
    """
    # Collect all jobs to terminate, deduplicating by job_id
    all_jobs_dict = {}
    for result in account_results:
        for job in result["jobs_to_terminate"]:
            job_id = job["job_id"]
            if job_id not in all_jobs_dict:
                all_jobs_dict[job_id] = job

    all_jobs_to_terminate = list(all_jobs_dict.values())

    # Limit the number of jobs to terminate
    if len(all_jobs_to_terminate) > max_jobs_to_terminate:
        logger.info(f"termination_limit total_candidates={len(all_jobs_to_terminate)} max_allowed={max_jobs_to_terminate}")
        all_jobs_to_terminate = all_jobs_to_terminate[:max_jobs_to_terminate]

    if not all_jobs_to_terminate:
        logger.info("termination_result action=none reason=no_jobs_selected")
        return

    # Log each job to be terminated with dry_run status
    for job in all_jobs_to_terminate:
        nodelist = job.get('nodelist', ','.join(job.get('nodes', [])))
        scope = format_job_scope(
            account=job.get("account"),
            user=job.get("user"),
            partition=job.get("partition"),
            qos=job.get("qos"),
        )
        scope_kv = f" scope={scope}" if scope else ""
        logger.info(f"job_to_kill{scope_kv} job_id={job['job_id']} priority={job['priority']} cpus={job.get('cpus', 0)} mem={job.get('mem', 'N/A')} gpus={job.get('gpus', 0)} node_count={len(job['nodes'])} nodelist={nodelist} dry_run={dry_run}")

    # Build causal intent map: job_id -> pending jobs that caused this job to be selected.
    # We take this directly from per-account planning results to preserve causality.
    # If multiple accounts select the same victim job, we union their pending jobs.
    intent_by_job_id = defaultdict(list)
    for result in account_results:
        per_job_intent = result.get("jobs_to_terminate_intent", {}) or {}
        for job_id, pjs in per_job_intent.items():
            intent_by_job_id[job_id].extend(pjs or [])

    # De-duplicate pending jobs per victim job_id
    dedup_intent_by_job_id = {}
    for job_id, pjs in intent_by_job_id.items():
        uniq = {}
        for pj in pjs:
            pj_id = pj.get("job_id")
            if pj_id and pj_id not in uniq:
                uniq[pj_id] = pj
        dedup_intent_by_job_id[job_id] = list(uniq.values())

    if dry_run:
        logger.info(f"termination_result dry_run=true would_cancel={len(all_jobs_to_terminate)}")
    else:
        success_count = 0
        fail_count = 0

        for job in all_jobs_to_terminate:
            nodelist = job.get('nodelist', ','.join(job.get('nodes', [])))

            intended_pending = dedup_intent_by_job_id.get(job.get("job_id"), [])
            intended_pending_count = len(intended_pending)

            # Provide a compact summary plus a small sample for log readability
            intended_ids = [pj.get("job_id", "unknown") for pj in intended_pending]
            intended_ids_sample = ",".join(intended_ids[:5])
            if intended_pending_count > 5:
                intended_ids_sample = f"{intended_ids_sample},...(+{intended_pending_count - 5})"

            if kill_job(job["job_id"]):
                scope = format_job_scope(
                    account=job.get("account"),
                    user=job.get("user"),
                    partition=job.get("partition"),
                    qos=job.get("qos"),
                )
                scope_kv = f" scope={scope}" if scope else ""
                logger.info(
                    f"job_canceled{scope_kv} job_id={job['job_id']} nodelist={nodelist} "
                    f"intended_pending_jobs={intended_pending_count} intended_pending_job_ids={intended_ids_sample}"
                )
                success_count += 1

                # In verbose mode, log a few per-job details (requested resources and reason) for the intended pending jobs
                if VERBOSITY >= 1 and intended_pending:
                    for pj in intended_pending[:5]:
                        pj_scope = format_job_scope(
                            account=pj.get('account'),
                            user=pj.get('user'),
                            partition=pj.get('partition'),
                            qos=pj.get('qos')
                        )
                        pj_scope_kv = f" scope={pj_scope}" if pj_scope else ""
                        logger.debug(
                            f"job_canceled_intent{pj_scope_kv} canceled_job_id={job['job_id']} "
                            f"pending_job_id={pj.get('job_id','unknown')} pending_reason={pj.get('reason','unknown')} "
                            f"pending_cpus={pj.get('cpus','0')} pending_mem={pj.get('mem','0GB')} pending_gpus={pj.get('gpus','0')} pending_exclusive={pj.get('exclusive', False)}"
                        )
            else:
                scope = format_job_scope(
                    account=job.get("account"),
                    user=job.get("user"),
                    partition=job.get("partition"),
                    qos=job.get("qos"),
                )
                scope_kv = f" scope={scope}" if scope else ""
                logger.error(
                    f"job_cancel_failed{scope_kv} job_id={job['job_id']} nodelist={nodelist} "
                    f"intended_pending_jobs={intended_pending_count} intended_pending_job_ids={intended_ids_sample}"
                )
                fail_count += 1

        logger.info(f"termination_result dry_run=false success={success_count} failed={fail_count} total={success_count + fail_count}")


def filter_pending_jobs_by_account_capacity(
    pending_jobs_by_account: Dict[str, List[Dict[str, Any]]]
) -> Dict[str, List[Dict[str, Any]]]:
    """
    Filter pending jobs to only include those whose accounts have capacity.

    Args:
        pending_jobs_by_account: Dictionary mapping account names to lists of pending jobs

    Returns:
        Dictionary mapping account names to lists of pending jobs that have available account capacity
    """
    trace_log("Checking account capacity for pending jobs...")

    jobs_with_capacity_by_account = {}
    jobs_at_limit = []

    # Track unique accounts we've already checked to avoid redundant checks
    account_capacity_cache = {}
    # Separate dict to store capacity checks for all jobs
    job_capacity_checks = {}
    # Track paused facilities
    paused_facilities = {}
    jobs_in_paused_facilities = []

    # First pass: check if facilities are paused, then check capacity for each account
    for account, jobs in pending_jobs_by_account.items():
        # Check if the facility is paused (GrpNodes=0 on parent account)
        facility = get_facility_from_account(account)

        # Check facility pause status (cached per facility)
        if facility not in paused_facilities:
            is_paused, pause_reason = is_facility_paused(account)
            paused_facilities[facility] = (is_paused, pause_reason)

        is_paused, pause_reason = paused_facilities[facility]

        if is_paused:
            # Skip all jobs from paused facilities
            logger.info(f"Skipping account {account}: {pause_reason}")
            for job in jobs:
                jobs_in_paused_facilities.append(job)
                # Create a special capacity check result for paused facilities
                job_capacity_checks[job["job_id"]] = {
                    "has_capacity": False,
                    "limits": None,
                    "usage": None,
                    "available": {},
                    "required": {},
                    "blocking_resources": ["facility_paused"],
                    "reason": pause_reason,
                }
            continue

        # Facility not paused - proceed with normal capacity check
        # Check capacity once per account using the first job as representative
        if jobs:
            capacity_check = check_account_capacity(account, jobs[0])
            account_capacity_cache[account] = capacity_check

            if capacity_check["has_capacity"]:
                # All jobs in this account can potentially run
                jobs_with_capacity_by_account[account] = jobs
                for job in jobs:
                    job_capacity_checks[job["job_id"]] = capacity_check
            else:
                # All jobs in this account are blocked by limits
                for job in jobs:
                    jobs_at_limit.append(job)
                    job_capacity_checks[job["job_id"]] = capacity_check

    # Prepare comprehensive table showing all pending jobs with their capacity status
    # Collect all jobs from all three categories (avoiding duplicates since they're mutually exclusive)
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

            # Format available resources
            avail_cpus_str = "∞" if avail.get("cpus") == "unlimited" else str(avail.get("cpus", "N/A"))
            avail_mem_str = "∞" if avail.get("mem_gb") == "unlimited" else (f"{avail['mem_gb']:.1f}GB" if "mem_gb" in avail else "N/A")
            avail_gpus_str = "∞" if avail.get("gpus") == "unlimited" else str(avail.get("gpus", "N/A"))

            # Get job count for arrays
            job_count = parse_job_array_count(job['job_id'])

            # Check if job is exclusive
            is_exclusive = "Y" if job.get("exclusive", False) else "N"

            # Use condensed scope format (account/user@partition)
            partition = job.get('partition', '?')
            account_user = format_account_user(account=job['account'], user=job['user'])
            if not account_user:
                account_user = f"{job['account'][:15]}../{job['user']}"
            
            # Add partition to create scope-like format
            scope = f"{account_user}@{partition}"
            if len(scope) > 28:
                scope = scope[:25] + "..."

            rows.append([
                job['job_id'],
                job_count,
                scope,
                status[:8],
                blocked_by[:8],
                is_exclusive,
                req.get('cpus', 'N/A'),
                f"{req['mem_gb']:.0f}" if 'mem_gb' in req else 'N/A',
                req.get('gpus', 'N/A'),
                avail_cpus_str,
                avail_mem_str,
                avail_gpus_str,
            ])

        # Define columns (condensed)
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

        # Count total jobs including job arrays
        total_job_count = sum(parse_job_array_count(job['job_id']) for job in all_pending_jobs)
        title = f"PENDING JOBS CAPACITY CHECK ({total_job_count} total jobs, {len(all_pending_jobs)} entries)"
        display_table(title, columns, rows, log_level="debug", separator_width=109, separator_char="-")

    # Report summary - count job arrays properly
    total_jobs_with_capacity = sum(
        parse_job_array_count(job['job_id'])
        for jobs in jobs_with_capacity_by_account.values()
        for job in jobs
    )
    total_jobs_at_limit = sum(parse_job_array_count(job['job_id']) for job in jobs_at_limit)
    total_jobs_paused = sum(parse_job_array_count(job['job_id']) for job in jobs_in_paused_facilities)

    # Calculate resource totals for jobs with capacity
    total_cpus = 0
    total_mem_gb = 0.0
    total_gpus = 0
    total_exclusive_jobs = 0
    unique_facilities = set()
    unique_users = set()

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

            try:
                mem_str = job.get("mem", "0GB")
                if isinstance(mem_str, str):
                    if mem_str.endswith("GB"):
                        mem_gb = float(mem_str[:-2])
                    elif mem_str.endswith("MB"):
                        mem_gb = float(mem_str[:-2]) / 1024.0
                    else:
                        mem_gb = 0.0
                else:
                    mem_gb = 0.0
            except (ValueError, TypeError):
                mem_gb = 0.0

            try:
                gpus = int(job.get("gpus", 0))
            except (ValueError, TypeError):
                gpus = 0

            total_cpus += cpus * job_count
            total_mem_gb += mem_gb * job_count
            total_gpus += gpus * job_count

            # Count exclusive jobs
            if job.get("exclusive", False):
                total_exclusive_jobs += job_count

    # Single consolidated line for daemon mode
    # Calculate total from the original input (all jobs are now categorized into the three mutually exclusive lists)
    original_total = total_jobs_with_capacity + total_jobs_at_limit + total_jobs_paused
    # Count unique accounts across all categories
    all_accounts = set()
    all_accounts.update(jobs_with_capacity_by_account.keys())
    all_accounts.update(job["account"] for job in jobs_at_limit)
    all_accounts.update(job["account"] for job in jobs_in_paused_facilities)
    logger.info(f"pending_jobs total_found={original_total} accounts={len(all_accounts)} with_capacity={total_jobs_with_capacity} at_limit={total_jobs_at_limit} paused={total_jobs_paused} exclusive={total_exclusive_jobs} facilities={len(unique_facilities)} users={len(unique_users)} cpus={total_cpus} mem_gb={total_mem_gb:.1f} gpus={total_gpus}")

    if jobs_in_paused_facilities:
        num_paused_facilities = len([f for f, (paused, _) in paused_facilities.items() if paused])
        verbose_log(f"paused_facilities jobs={total_jobs_paused} facilities={num_paused_facilities} reason=external_limits")

    if jobs_at_limit:
        num_accounts_at_limit = len(set(job["account"] for job in jobs_at_limit))
        verbose_log(f"at_limit jobs={total_jobs_at_limit} accounts={num_accounts_at_limit} reason=account_limits_exceeded")

    if not jobs_with_capacity_by_account:
        logger.info("no_actionable_jobs reason=all_pending_jobs_at_account_limits")

    return jobs_with_capacity_by_account


def get_nodes_for_pending_jobs(pending_jobs_by_account: Dict[str, List[Dict[str, Any]]]) -> Optional[Dict[str, Set[str]]]:
    """
    Get all nodes currently in use by accounts that have pending jobs.

    Args:
        pending_jobs_by_account: Dictionary mapping account names to lists of pending jobs

    Returns:
        Dictionary mapping account names to sets of node names, or None if no nodes found
    """
    accounts = set(pending_jobs_by_account.keys())

    # Build mapping of facility -> partitions where that facility has pending jobs
    # This ensures we only collect nodes on partitions where the facility could actually
    # run its pending jobs (e.g., mli pending on ampere shouldn't cause milano nodes to be collected)
    pending_partitions_by_facility: Dict[str, Set[str]] = defaultdict(set)
    for account, jobs in pending_jobs_by_account.items():
        facility = get_facility_from_account(account)
        for job in jobs:
            partition = job.get("partition")
            if partition:
                pending_partitions_by_facility[facility].add(partition)

    trace_log(f"Pending partitions by facility: {dict(pending_partitions_by_facility)}")

    account_nodes = get_nodes_by_account(accounts, pending_partitions_by_facility)

    if not account_nodes:
        logger.info(
            "no_nodes_in_use reason=no_running_jobs_for_pending_accounts"
        )
        return None

    # Collect all unique nodes for display
    all_nodes = set()
    for nodes in account_nodes.values():
        all_nodes.update(nodes)

    # Display node information
    partition_info = ", ".join(
        [
            f"{part}: {count}"
            for part, count in sorted(get_partition_counts(all_nodes).items())
        ]
    )
    verbose_log(
        f"Found {len(all_nodes)} node(s) in use by accounts that have pending jobs. ({partition_info})"
    )

    # Display per-account breakdown (summary only)
    if account_nodes:
        verbose_log(f"Nodes by account: {', '.join(f'{acc}: {len(nodes)}' for acc, nodes in sorted(account_nodes.items()))}")

    return account_nodes


def get_and_filter_preemptable_jobs(
    account_nodes: Dict[str, Set[str]], pending_jobs_by_account: Dict[str, List[Dict[str, Any]]]
) -> Optional[List[Dict[str, Any]]]:
    """
    Get preemptable jobs on specified nodes and filter by partition.

    Args:
        account_nodes: Dictionary mapping account names to sets of node names
        pending_jobs_by_account: Dictionary mapping account names to lists of pending jobs

    Returns:
        List of preemptable job dictionaries, or None if none found
    """
    # Collect all unique nodes
    all_nodes = set()
    for nodes in account_nodes.values():
        all_nodes.update(nodes)

    preemptable_jobs = get_preemptable_jobs_on_nodes(all_nodes)
    if not preemptable_jobs:
        logger.info("no_preemptable_jobs reason=none_on_target_nodes")
        return None

    logger.info(f"preemptable_jobs_on_nodes count={len(preemptable_jobs)} nodes={len(all_nodes)}")

    # Filter by partition - collect partitions from all pending jobs
    pending_partitions = set()
    for jobs in pending_jobs_by_account.values():
        for job in jobs:
            pending_partitions.add(job["partition"])
    preemptable_jobs_before_filter = len(preemptable_jobs)
    preemptable_jobs = [
        job for job in preemptable_jobs if job["partition"] in pending_partitions
    ]

    if len(preemptable_jobs) < preemptable_jobs_before_filter:
        filtered_out = preemptable_jobs_before_filter - len(preemptable_jobs)
        if filtered_out > 0:
            trace_log(f"Filtered out {filtered_out} job(s) on different partitions")

    if not preemptable_jobs:
        logger.info(
            "no_preemptable_jobs reason=none_on_same_partition_as_pending"
        )
        return None

    return preemptable_jobs


def process_account(
    account: str,
    pending_jobs: List[Dict[str, Any]],
    preemptable_jobs: List[Dict[str, Any]],
    node_mem_info: Dict[str, Dict[str, float]]
) -> Dict:
    """
    Process a single account to determine which preemptable jobs to terminate
    based on account limits and current usage.

    Args:
        account: Account name to process
        pending_jobs: List of pending jobs for this account
        preemptable_jobs: List of preemptable jobs that could be terminated
        node_mem_info: Node memory information dictionary

    Returns:
        Dictionary with account analysis results and jobs to terminate
    """
    verbose_log(f"Processing account: {account} with {len(pending_jobs)} pending jobs")

    # Get account limits
    account_limits = get_account_limits(account)
    if not account_limits:
        logger.warning(f"Could not retrieve limits for account: {account}")
        return {
            "account": account,
            "pending_count": len(pending_jobs),
            "preemptable_count": 0,
            "jobs_to_terminate": [],
            "jobs_to_terminate_intent": {},  # job_id -> list[pending_job]
            "analysis": None,
            "limits": None,
            "usage": None,
        }

    # Get current account usage
    account_usage = get_account_usage(account)
    if not account_usage:
        trace_log(f"No current usage for account: {account}")
        account_usage = {
            "account": account,
            "total_jobs": 0,
            "total_cpus": 0,
            "total_mem_gb": 0.0,
            "total_gpus": 0,
            "total_nodes": 0,
            "nodes": [],
            "jobs": [],
        }

    # Consider all preemptable jobs from any facility/account
    account_preemptable = preemptable_jobs
    verbose_log(f"Total preemptable jobs available: {len(account_preemptable)}")

    if not account_preemptable:
        verbose_log(
            f"no_preemptable_jobs account={account} reason=none_available"
        )
        return {
            "account": account,
            "pending_count": len(pending_jobs),
            "preemptable_count": 0,
            "jobs_to_terminate": [],
            "jobs_to_terminate_intent": {},  # job_id -> list[pending_job]
            "analysis": None,
            "limits": account_limits,
            "usage": account_usage,
        }

    # Display account limits and usage
    parsed_limits = account_limits.get("parsed_limits", {})
    parsed = parse_account(account)
    facility = parsed.get("facility", "unknown")
    repo = parsed.get("repo", "unknown")
    debug_log(f"account_limits account={facility}:{repo} nodes={parsed_limits.get('nodes', 0)} cpus={parsed_limits.get('cpus', 0)} mem_gb={parsed_limits.get('mem_gb', 0):.1f} gpus={parsed_limits.get('gpus', 0)}")
    debug_log(f"account_usage account={facility}:{repo} nodes={account_usage['total_nodes']} cpus={account_usage['total_cpus']} mem_gb={account_usage['total_mem_gb']:.1f} gpus={account_usage['total_gpus']}")

    # Check if account is at or over limit
    at_limit = False
    limit_type = None
    if parsed_limits.get('nodes', 0) > 0 and account_usage['total_nodes'] >= parsed_limits['nodes']:
        at_limit = True
        limit_type = "nodes"
    elif parsed_limits.get('cpus', 0) > 0 and account_usage['total_cpus'] >= parsed_limits['cpus']:
        at_limit = True
        limit_type = "cpus"
    elif parsed_limits.get('mem_gb', 0) > 0 and account_usage['total_mem_gb'] >= parsed_limits['mem_gb']:
        at_limit = True
        limit_type = "memory"
    elif parsed_limits.get('gpus', 0) > 0 and account_usage['total_gpus'] >= parsed_limits['gpus']:
        at_limit = True
        limit_type = "gpus"

    if at_limit:
        debug_log(f"Account is at or over limit for: {limit_type}")
    else:
        debug_log("Account is within limits")

    # Sort preemptable jobs by priority (lowest priority first)
    sorted_jobs = sort_jobs_by_priority(account_preemptable)

    # Group by partition for resource calculation
    pending_by_partition = group_jobs_by_partition(pending_jobs)
    preemptable_by_partition = group_jobs_by_partition(sorted_jobs)

    # Process each partition within this account
    partition_analyses = {}
    all_jobs_to_terminate = []
    jobs_to_terminate_intent = defaultdict(list)  # job_id -> list[pending_job]

    for partition in sorted(pending_by_partition.keys()):
        partition_pending = pending_by_partition[partition]
        partition_preemptable = preemptable_by_partition.get(partition, [])

        if not partition_preemptable:
            debug_log(f"  Partition '{partition}': No preemptable jobs available")
            continue

        debug_log(f"  Partition '{partition}': {len(partition_pending)} pending, {len(partition_preemptable)} preemptable")

        # Calculate resource requirements for this partition
        analysis = calculate_minimum_jobs_needed(
            partition_pending,
            partition_preemptable,
            node_mem_info
        )
        partition_analyses[partition] = analysis

        # Select jobs to terminate for this partition
        partition_jobs_to_terminate = select_jobs_to_terminate(partition_preemptable, analysis, node_mem_info)
        all_jobs_to_terminate.extend(partition_jobs_to_terminate)

        # Causal mapping: these terminations are intended to relieve pressure from THIS account's pending jobs
        # on this partition. Attach the pending job list as intent for each selected termination.
        for j in partition_jobs_to_terminate:
            jobs_to_terminate_intent[j.get("job_id")].extend(partition_pending)

    # De-duplicate intent list per job_id (avoid repeats if multiple partitions/paths append same pending jobs)
    deduped_intent = {}
    for job_id, pjs in jobs_to_terminate_intent.items():
        uniq = {}
        for pj in pjs:
            pj_id = pj.get("job_id")
            if pj_id and pj_id not in uniq:
                uniq[pj_id] = pj
        deduped_intent[job_id] = list(uniq.values())

    # Log nodes being considered (only from preemptable jobs on relevant partitions)
    # Filter to only show preemptable jobs on partitions where this account has pending jobs
    relevant_partitions = set(pending_by_partition.keys())
    relevant_preemptable = [job for job in account_preemptable if job.get("partition") in relevant_partitions]

    account_nodes = set()
    for job in relevant_preemptable:
        account_nodes.update(job.get("nodes", []))
    if account_nodes:
        nodes_by_partition = {}
        accounts_by_partition = {}
        for job in relevant_preemptable:
            partition = job.get("partition", "unknown")
            job_account = job.get("account", "unknown")
            if partition not in nodes_by_partition:
                nodes_by_partition[partition] = set()
                accounts_by_partition[partition] = set()
            nodes_by_partition[partition].update(job.get("nodes", []))
            accounts_by_partition[partition].add(job_account)

        partition_summaries = []
        for partition in sorted(nodes_by_partition.keys()):
            nodes = sorted(nodes_by_partition[partition])
            accounts = sorted(accounts_by_partition[partition])
            partition_summaries.append(f"{partition}: {', '.join(nodes)} ({', '.join(accounts)})")
        debug_log(f"Nodes being considered ({len(account_nodes)} total): {' | '.join(partition_summaries)}")

    # Single-line summary for daemon mode
    logger.info(f"process_account account={facility}:{repo} pending={len(pending_jobs)} preemptable={len(account_preemptable)} to_terminate={len(all_jobs_to_terminate)} at_limit={at_limit} limit_type={limit_type or 'none'}")

    return {
        "account": account,
        # Include full pending job details so termination logging can correlate cancellations
        # with the pending pressure they are intended to relieve.
        "pending_jobs": pending_jobs,
        "pending_count": len(pending_jobs),
        "preemptable_count": len(account_preemptable),
        "jobs_to_terminate": all_jobs_to_terminate,
        # Causal mapping: job_id -> pending jobs that triggered selection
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
    node_mem_info: Dict[str, Dict[str, float]]
) -> List[Dict]:
    """
    Process each account independently to determine jobs to terminate based on
    account limits and current usage.

    Args:
        pending_jobs_by_account: Dictionary mapping account names to lists of pending jobs
        preemptable_jobs: List of preemptable job dictionaries
        node_mem_info: Node memory information dictionary

    Returns:
        List of account results
    """
    accounts = sorted(pending_jobs_by_account.keys())
    logger.info(f"account_processing accounts={len(accounts)} account_list={','.join(accounts)}")

    # Process each account independently
    account_results = []

    for account in accounts:
        account_pending = pending_jobs_by_account[account]

        result = process_account(
            account,
            account_pending,
            preemptable_jobs,
            node_mem_info if node_mem_info else {},
        )
        account_results.append(result)

        # Display resource analysis for partitions within this account
        if result["analysis"]:
            for partition, analysis in result["analysis"].items():
                if analysis:
                    display_resource_analysis(analysis, partition=partition, account=account)

    return account_results


def run_once(dry_run: bool, verbose: int, disable_exclusive_processing: bool, disable_grpnodelimit_processing: bool, max_jobs_to_terminate: int):
    """
    Run one iteration of the preemptable job management process.

    This function identifies pending jobs that are blocked due to AssocGrpNodeLimit or Priority
    and finds preemptable jobs that can be terminated to free up resources.
    """

    start_time = time.time()
    logger.info("slurm_whacker_start dry_run={} verbosity={} exclusive={} grpnodelimit={} max_terminate={}".format(
        dry_run, verbose, not disable_exclusive_processing, not disable_grpnodelimit_processing, max_jobs_to_terminate))
    try:
        _run_once_inner(dry_run, verbose, disable_exclusive_processing, disable_grpnodelimit_processing, max_jobs_to_terminate, start_time)
    except SlurmCommandError as e:
        logger.error(f"slurm_command_failed error={e} action=skipping_iteration")


def _run_once_inner(dry_run: bool, verbose: int, disable_exclusive_processing: bool, disable_grpnodelimit_processing: bool, max_jobs_to_terminate: int, start_time: float):
    # Log nodelist expansion method
    if not HAS_HOSTLIST:
        verbose_log("Using scontrol for nodelist expansion (consider installing 'python-hostlist' for better performance)")

    # Step 1: Get pending jobs with AssocGrpNodeLimit (organized by account)
    pending_jobs_by_account = get_pending_jobs_with_assocgrpnodelimit(
        process_grpnodelimit=not disable_grpnodelimit_processing
    )
    if not pending_jobs_by_account:
        elapsed = time.time() - start_time
        logger.info(f"slurm_whacker_complete status=no_pending_jobs elapsed={elapsed:.2f}s")
        return

    # Step 2: Filter pending jobs by account capacity
    pending_jobs_by_account = filter_pending_jobs_by_account_capacity(pending_jobs_by_account)
    if not pending_jobs_by_account:
        elapsed = time.time() - start_time
        logger.info(f"slurm_whacker_complete status=no_actionable_jobs elapsed={elapsed:.2f}s")
        return

    # Step 3: Separate exclusive and non-exclusive pending jobs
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

    # Step 4: Display pending jobs detailed table (verbose mode only)
    all_pending_jobs = []
    for jobs in pending_jobs_by_account.values():
        all_pending_jobs.extend(jobs)
    display_pending_jobs_summary(all_pending_jobs)

    # Step 5: Process exclusive pending jobs (find nodes with only preemptable jobs)
    exclusive_jobs_to_terminate: Dict[str, List[Dict[str, Any]]] = {}
    if exclusive_jobs_by_account and not disable_exclusive_processing:
        # Get node memory info for exclusive job processing
        # We need to query all nodes on relevant partitions
        exclusive_partitions = set()
        for jobs in exclusive_jobs_by_account.values():
            for job in jobs:
                if job.get("partition"):
                    exclusive_partitions.add(job["partition"])

        exclusive_jobs_to_terminate = process_exclusive_pending_jobs(
            dict(exclusive_jobs_by_account),
            {},  # node_mem_info not needed for exclusive processing
        )

    # Step 6: Process non-exclusive pending jobs with existing flow
    account_results = []
    preemptable_jobs = []
    node_mem_info = {}

    if non_exclusive_jobs_by_account:
        # Get nodes for non-exclusive pending jobs (organized by account)
        account_nodes = get_nodes_for_pending_jobs(dict(non_exclusive_jobs_by_account))

        if account_nodes:
            # Get and filter preemptable jobs
            preemptable_jobs = get_and_filter_preemptable_jobs(account_nodes, dict(non_exclusive_jobs_by_account))

            if preemptable_jobs:
                # Get node memory information
                all_nodes = set()
                for nodes in account_nodes.values():
                    all_nodes.update(nodes)
                node_mem_info = get_node_memory_info(all_nodes)

                # Process each account independently based on limits and usage
                account_results = process_accounts(dict(non_exclusive_jobs_by_account), preemptable_jobs, node_mem_info)

    # Step 7: Merge exclusive job terminations into account results
    for account, jobs_to_terminate in exclusive_jobs_to_terminate.items():
        # Find existing account result or create new one
        existing_result = None
        for result in account_results:
            if result["account"] == account:
                existing_result = result
                break

        if existing_result:
            # Add exclusive jobs to existing termination list (avoid duplicates)
            existing_job_ids = {j["job_id"] for j in existing_result["jobs_to_terminate"]}
            for job in jobs_to_terminate:
                if job["job_id"] not in existing_job_ids:
                    existing_result["jobs_to_terminate"].append(job)
        else:
            # Create new account result for exclusive jobs
            account_results.append({
                "account": account,
                "pending_count": len(exclusive_jobs_by_account.get(account, [])),
                "preemptable_count": len(jobs_to_terminate),
                "jobs_to_terminate": jobs_to_terminate,
                "analysis": None,
                "limits": None,
                "usage": None,
                "at_limit": False,
                "limit_type": None,
            })

    # Check if we have any work to do
    total_jobs_to_terminate = sum(len(r.get("jobs_to_terminate", [])) for r in account_results)
    if not account_results or total_jobs_to_terminate == 0:
        elapsed = time.time() - start_time
        logger.info(f"slurm_whacker_complete status=no_jobs_to_terminate elapsed={elapsed:.2f}s")
        return

    # Step 8: Facility-based processing and analysis (only if we have preemptable jobs from non-exclusive flow)
    if preemptable_jobs:
        process_facility_consolidation(account_results, preemptable_jobs)

    # Step 9: Display summary
    display_summary(account_results)

    # Step 10: Display consolidated list of all preemptable jobs with status
    display_consolidated_preemptable_jobs(account_results)

    # Step 11: Execute termination (or dry-run) for all accounts
    execute_account_terminations(account_results, dry_run, max_jobs_to_terminate)

    elapsed = time.time() - start_time
    logger.info(f"slurm_whacker_complete status=finished elapsed={elapsed:.2f}s")


@click.command()
@click.option(
    "--dry-run",
    is_flag=True,
    help="Show what would be done without actually killing jobs",
)
@click.option(
    "--verbose",
    "-v",
    count=True,
    help="Increase verbosity: -v for tables, -vv for debug logs"
)
@click.option(
    "--disable-exclusive-processing",
    is_flag=True,
    default=False,
    help="Disable processing of pending exclusive jobs (enabled by default)",
)
@click.option(
    "--disable-grpnodelimit-processing",
    is_flag=True,
    default=False,
    help="Disable processing of pending GrpNodeLimit jobs (enabled by default)",
)
@click.option(
    "--max-jobs-to-terminate",
    type=int,
    default=10,
    help="Maximum number of jobs to terminate per run (default: 10)",
)
@click.option(
    "--daemonize",
    "-d",
    type=int,
    is_flag=False,
    flag_value=60,
    default=None,
    help="Run continuously in the background, processing jobs at regular intervals (default: 60 seconds)",
)
def main(dry_run: bool, verbose: int, disable_exclusive_processing: bool, disable_grpnodelimit_processing: bool, max_jobs_to_terminate: int, daemonize: Optional[int]):
    """
    Manage preemptable Slurm jobs blocking AssocGrpNodeLimit or Priority pending jobs.

    This tool identifies pending jobs that are blocked due to AssocGrpNodeLimit or Priority
    and finds preemptable jobs that can be terminated to free up resources.

    Account Format: Accounts are expected in format <facility>:<repo> or <facility>:<repo>@<cluster>

    Jobs are matched by facility AND partition - each partition is processed independently
    to ensure preemptable jobs only serve pending jobs on the same partition.

    For exclusive jobs (requesting full nodes), the tool finds nodes running only
    preemptable jobs and terminates all jobs on those nodes to free them up.

    Use --daemonize [SECONDS] to run continuously in the background, processing at regular
    intervals. Default interval is 60 seconds if not specified.
    """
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
