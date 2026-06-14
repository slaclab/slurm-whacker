"""Display functions: TableColumn, display_table, and all display_* functions."""
from collections import defaultdict
from typing import Any, Dict, List, Optional

from loguru import logger

from helpers import parse_account, parse_job_array_count
from logging_utils import is_verbose, verbose_log, debug_log, trace_log
from display.formatting import format_job_scope, format_account_user, format_partition_qos


class TableColumn:
    """Definition for a table column."""
    def __init__(self, header: str, width: int, align: str = "left"):
        self.header = header
        self.width = width
        self.align = align

    def format_value(self, value: Any) -> str:
        if value is None:
            str_value = ""
        elif isinstance(value, float):
            str_value = f"{value:.1f}"
        else:
            str_value = str(value)

        if self.align == "right":
            return f"{str_value:>{self.width}}"
        elif self.align == "center":
            return f"{str_value:^{self.width}}"
        else:
            return f"{str_value:<{self.width}}"

    def format_header(self) -> str:
        if self.align == "right":
            return f"{self.header:>{self.width}}"
        elif self.align == "center":
            return f"{self.header:^{self.width}}"
        else:
            return f"{self.header:<{self.width}}"


def display_table(
    title: str,
    columns: List[TableColumn],
    rows: List[List[Any]],
    log_level: str = "debug",
    separator_width: Optional[int] = None,
    separator_char: str = "=",
) -> None:
    """Display data in a formatted table (only shown at verbosity >= 1)."""
    if not is_verbose():
        return

    log_func = logger.debug

    if separator_width is None:
        separator_width = sum(col.width for col in columns) + (len(columns) - 1) * 2

    if title:
        log_func("")
        log_func(separator_char * separator_width)
        log_func(title)
        log_func(separator_char * separator_width)

    header_parts = [col.format_header() for col in columns]
    log_func("  ".join(header_parts))
    log_func("-" * separator_width)

    for row in rows:
        if len(row) != len(columns):
            logger.warning(f"Row has {len(row)} values but table has {len(columns)} columns")
            continue
        row_parts = [col.format_value(val) for col, val in zip(columns, row)]
        log_func("  ".join(row_parts))

    if title:
        log_func(separator_char * separator_width)
    log_func("")


def display_node_job_statistics(node_stats: Dict[str, Dict]) -> None:
    """Display per-node job statistics."""
    if not node_stats:
        trace_log("No node statistics to display")
        return

    total_preempt_jobs = sum(s["preemptable_jobs"] for s in node_stats.values())
    total_non_preempt_jobs = sum(s["non_preemptable_jobs"] for s in node_stats.values())
    total_preempt_cpus = sum(s["preemptable_resources"]["cpus"] for s in node_stats.values())
    total_non_preempt_cpus = sum(s["non_preemptable_resources"]["cpus"] for s in node_stats.values())
    total_preempt_mem = sum(s["preemptable_resources"]["mem_gb"] for s in node_stats.values())
    total_non_preempt_mem = sum(s["non_preemptable_resources"]["mem_gb"] for s in node_stats.values())
    total_preempt_gpus = sum(s["preemptable_resources"]["gpus"] for s in node_stats.values())
    total_non_preempt_gpus = sum(s["non_preemptable_resources"]["gpus"] for s in node_stats.values())
    total_free_cpus = sum(s["free_resources"]["cpus"] for s in node_stats.values())
    total_free_mem = sum(s["free_resources"]["mem_gb"] for s in node_stats.values())
    total_free_gpus = sum(s["free_resources"]["gpus"] for s in node_stats.values())

    logger.info(
        f"node_stats nodes={len(node_stats)} free_cpus={total_free_cpus:.0f} "
        f"free_mem_gb={total_free_mem:.1f} free_gpus={total_free_gpus:.0f} "
        f"preempt_jobs={total_preempt_jobs} preempt_cpus={total_preempt_cpus:.0f} "
        f"preempt_mem_gb={total_preempt_mem:.1f} preempt_gpus={total_preempt_gpus:.0f} "
        f"non_preempt_jobs={total_non_preempt_jobs}"
    )

    if not is_verbose():
        return

    verbose_log("")
    verbose_log("=" * 150)
    verbose_log("PER-NODE JOB STATISTICS")
    verbose_log("=" * 150)

    nodes_by_partition = defaultdict(list)
    for node, stats in node_stats.items():
        nodes_by_partition[stats.get("partition", "unknown")].append((node, stats))

    for partition in sorted(nodes_by_partition.keys()):
        nodes_list = nodes_by_partition[partition]
        verbose_log(f"Partition: {partition} ({len(nodes_list)} nodes)")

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


def display_pending_jobs_summary(pending_jobs: List[Dict]) -> None:
    """Display summary of pending jobs aggregated by facility/repo/user."""
    if not pending_jobs:
        trace_log("No pending jobs to summarize")
        return

    def make_entry_stats():
        return {"jobs": 0, "exclusive_jobs": 0, "cpus": 0, "mem_gb": 0.0, "gpus": 0, "partitions": set()}

    entry_stats = defaultdict(make_entry_stats)
    total_jobs = total_exclusive_jobs = total_cpus = total_gpus = 0
    total_mem_gb = 0.0

    for job in pending_jobs:
        parsed = parse_account(job["account"])
        facility = parsed["facility"]
        repo = parsed["repo"] or "default"
        user = job["user"]
        partition = job["partition"]
        job_count = parse_job_array_count(job.get("job_id", ""))
        is_exclusive = job.get("exclusive", False)

        try:
            cpus = int(job.get("cpus", 0))
        except (ValueError, TypeError):
            cpus = 0

        mem_str = job.get("mem", "0GB")
        try:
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

        key = (facility, repo, user)
        entry_stats[key]["jobs"] += job_count
        if is_exclusive:
            entry_stats[key]["exclusive_jobs"] += job_count
        entry_stats[key]["cpus"] += cpus * job_count
        entry_stats[key]["mem_gb"] += mem_gb * job_count
        entry_stats[key]["gpus"] += gpus * job_count
        entry_stats[key]["partitions"].add(partition)

        total_jobs += job_count
        if is_exclusive:
            total_exclusive_jobs += job_count
        total_cpus += cpus * job_count
        total_mem_gb += mem_gb * job_count
        total_gpus += gpus * job_count

    if not is_verbose():
        return

    verbose_log("")
    verbose_log("=" * 100)
    verbose_log("PENDING JOBS SUMMARY")
    verbose_log("=" * 100)

    sorted_entries = sorted(entry_stats.items(), key=lambda x: (x[0][0], x[0][1], x[0][2]))
    rows = []
    for (facility, repo, user), stats in sorted_entries:
        partition = sorted(stats["partitions"])[0] if stats["partitions"] else "?"
        scope = f"{facility}:{repo}/{user}@{partition}"
        if len(stats["partitions"]) > 1:
            scope += f"+{len(stats['partitions'])-1}"
        rows.append([scope, stats['jobs'], stats['exclusive_jobs'],
                     stats['cpus'], f"{stats['mem_gb']:.0f}", stats['gpus']])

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
    """Display resource requirements analysis results."""
    parsed = parse_account(account)
    facility = parsed["facility"] if parsed["facility"] else "unknown"
    total_mem_freed = analysis["cumulative_mem_at_min"] + analysis["free_mem_available"]

    cpu_ok = not analysis["insufficient_cpus"]
    mem_ok = not analysis["insufficient_mem"]
    gpu_ok = not analysis["insufficient_gpus"]

    # Gap 1.2 — identify the binding constraint (resource that drove the kill count)
    binding_jobs = {"cpu": analysis["jobs_for_cpu"], "mem": analysis["jobs_for_mem"], "gpu": analysis["jobs_for_gpu"]}
    binding = max(binding_jobs, key=binding_jobs.get) if any(binding_jobs.values()) else "none"

    logger.info(
        f"resource_analysis facility={facility} partition={partition} "
        f"min_jobs_to_kill={analysis['min_jobs_needed']} binding_constraint={binding} "
        f"cpus_freed={analysis['cumulative_cpus_at_min']:.0f}/{analysis['total_cpus_needed']:.0f} "
        f"mem_freed_gb={total_mem_freed:.1f}/{analysis['total_mem_needed']:.1f} "
        f"gpus_freed={analysis['cumulative_gpus_at_min']}/{analysis['total_gpus_needed']} "
        f"cpu_ok={cpu_ok} mem_ok={mem_ok} gpu_ok={gpu_ok}"
    )

    if analysis["insufficient_cpus"] or analysis["insufficient_mem"] or analysis["insufficient_gpus"]:
        issues = []
        if analysis["insufficient_mem"]:
            total_mem_available = analysis["cumulative_mem_at_min"] + analysis["free_mem_available"]
            issues.append(f"mem={analysis['total_mem_needed']:.1f}GB_needed/{total_mem_available:.1f}GB_available")
        if analysis["insufficient_cpus"]:
            issues.append(f"cpus={analysis['total_cpus_needed']:.0f}_needed/{analysis['cumulative_cpus_at_min']:.0f}_available")
        if analysis["insufficient_gpus"]:
            issues.append(f"gpus={analysis['total_gpus_needed']}_needed/{analysis['cumulative_gpus_at_min']}_available")

        part_qos = format_partition_qos(partition=partition, qos=None)
        debug_log(f"insufficient_resources facility={facility} partition={part_qos or partition} {' '.join(issues)}")


def display_all_jobs_with_status(sorted_jobs: List[Dict], jobs_to_terminate: List[Dict]) -> None:
    """Display all terminatable jobs with kill/keep status."""
    logger.info(
        f"terminatable_jobs total={len(sorted_jobs)} to_kill={len(jobs_to_terminate)} "
        f"to_preserve={len(sorted_jobs) - len(jobs_to_terminate)}"
    )

    if not is_verbose():
        return

    verbose_log("=" * 70)
    verbose_log("ALL TERMINATABLE JOBS (Sorted by Priority)")
    verbose_log("=" * 70)

    header = (f"{'Status':<7} {'#':<4} {'Job ID':<14} {'Scope':<40} "
              f"{'Priority':<8} {'CPUs':<5} {'Mem':<8} {'GPUs':<5} {'Nodes':<5} {'Nodelist'}")
    verbose_log(header)
    verbose_log("-" * 140)

    jobs_to_kill_ids = {job["job_id"] for job in jobs_to_terminate}

    for idx, job in enumerate(sorted_jobs, 1):
        scope = format_job_scope(
            account=job.get("account"), user=job.get("user"),
            partition=job.get("partition"), qos=job.get("qos"),
        )
        if not scope:
            scope = f"{job.get('account', 'N/A')}/{job.get('user', 'N/A')}"
        if len(scope) > 40:
            scope = scope[:37] + "..."

        nodelist = job["nodelist"]
        if len(nodelist) > 20:
            nodelist = nodelist[:17] + "..."

        status = "★ KILL" if job["job_id"] in jobs_to_kill_ids else "○ KEEP"
        line = (f"{status:<7} {idx:<4} {job['job_id']:<14} {scope:<40} "
                f"{job['priority']:<8} {job.get('cpus', 'N/A'):<5} "
                f"{job.get('mem', 'N/A'):<8} {job.get('gpus', '0'):<5} "
                f"{len(job['nodes']):<5} {nodelist}")
        verbose_log(line)

    verbose_log("")


def display_facility_node_analysis(facility: str, distribution: Dict[str, Any]) -> None:
    """Display node distribution analysis for a facility."""
    total_nodes = distribution["total_nodes"]
    single_account = len(distribution["single_account_nodes"])
    multi_account = len(distribution["multi_account_nodes"])
    fragmentation = distribution["fragmentation_score"]

    logger.info(
        f"node_distribution facility={facility} total_nodes={total_nodes} "
        f"single_account={single_account} multi_account={multi_account} "
        f"fragmentation={fragmentation:.2f}"
    )

    if not is_verbose():
        return

    if fragmentation > 0.3:
        verbose_log(f"fragmentation_high facility={facility} status=multiple_accounts_sharing_nodes")
    elif fragmentation > 0.1:
        verbose_log(f"fragmentation_moderate facility={facility} status=some_node_sharing")
    else:
        verbose_log(f"fragmentation_low facility={facility} status=good_consolidation")

    if distribution["multi_account_nodes"]:
        verbose_log("Nodes with multiple accounts (consolidation opportunities):")
        for node, accounts in sorted(distribution["multi_account_nodes"][:10]):
            accounts_str = ", ".join(sorted(accounts))
            job_count = len(distribution["node_to_jobs"][node])
            verbose_log(f"  {node}: {len(accounts)} accounts ({accounts_str}), {job_count} jobs")
        if len(distribution["multi_account_nodes"]) > 10:
            verbose_log(f"  ... and {len(distribution['multi_account_nodes']) - 10} more nodes")


def display_summary(account_results: List[Dict]) -> None:
    """Display a high-level summary of processing across all accounts and facilities."""
    total_to_kill = sum(len(r["jobs_to_terminate"]) for r in account_results)
    total_pending = sum(r["pending_count"] for r in account_results)
    total_preemptable = sum(r["preemptable_count"] for r in account_results)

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
                "accounts": [], "total_pending": 0, "total_preemptable": 0,
                "total_to_kill": 0, "accounts_at_limit": 0,
            }

        facility_summary[facility]["accounts"].append(account)
        facility_summary[facility]["total_pending"] += result["pending_count"]
        facility_summary[facility]["total_preemptable"] += result["preemptable_count"]
        facility_summary[facility]["total_to_kill"] += to_kill
        if at_limit:
            facility_summary[facility]["accounts_at_limit"] += 1

    logger.info(
        f"summary accounts={len(account_results)} facilities={len(facility_summary)} "
        f"pending={total_pending} preemptable={total_preemptable} to_kill={total_to_kill} "
        f"accounts_with_kills={accounts_with_kills} accounts_at_limit={accounts_at_limit}"
    )

    if not is_verbose():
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
    """Display a consolidated list of all running preemptable jobs with termination status."""
    all_jobs_dict = {}
    jobs_to_kill_ids = set()

    for result in account_results:
        for job in result.get("sorted_jobs", []):
            if job["job_id"] not in all_jobs_dict:
                all_jobs_dict[job["job_id"]] = job
        for job in result["jobs_to_terminate"]:
            jobs_to_kill_ids.add(job["job_id"])

    if not all_jobs_dict:
        return

    all_jobs = sorted(all_jobs_dict.values(), key=lambda j: (-int(j["priority"]), j["job_id"]))

    logger.info(
        f"preemptable_jobs total={len(all_jobs)} to_kill={len(jobs_to_kill_ids)} "
        f"preserved={len(all_jobs) - len(jobs_to_kill_ids)}"
    )

    if not is_verbose():
        return

    verbose_log("")
    verbose_log("=" * 80)
    verbose_log("CURRENTLY RUNNING PREEMPTABLE JOBS (CONSOLIDATED)")
    verbose_log("=" * 80)
    verbose_log(f"Total: {len(all_jobs)} | WILL BE KILLED: {len(jobs_to_kill_ids)} (★) | PRESERVED: {len(all_jobs) - len(jobs_to_kill_ids)} (○)")
    verbose_log("")

    header = (f"{'St':<3} {'#':<4} {'Job ID':<14} {'Scope':<40} "
              f"{'Pri':<5} {'CPUs':<5} {'Mem':<6} {'GPUs':<4} {'Nodes':<5} {'Nodelist'}")
    verbose_log(header)
    verbose_log("-" * 120)

    for idx, job in enumerate(all_jobs, 1):
        scope = format_job_scope(
            account=job.get("account"), user=job.get("user"),
            partition=job.get("partition"), qos=job.get("qos"),
        )
        if not scope:
            scope = f"{job.get('account', 'N/A')}/{job.get('user', 'N/A')}"
        if len(scope) > 40:
            scope = scope[:37] + "..."

        nodelist = job["nodelist"]
        if len(nodelist) > 20:
            nodelist = nodelist[:17] + "..."

        mem = job.get("mem", "N/A")
        if isinstance(mem, str) and mem.endswith("GB"):
            mem = mem[:-2]

        status = "★" if job["job_id"] in jobs_to_kill_ids else "○"
        line = (f"{status:<3} {idx:<4} {job['job_id']:<14} {scope:<40} "
                f"{job['priority']:<5} {job.get('cpus', 'N/A'):<5} {mem:<6} "
                f"{job.get('gpus', '0'):<4} {len(job['nodes']):<5} {nodelist}")
        verbose_log(line)
