"""Facility-level analysis: consolidation opportunities and node distribution."""
from typing import Any, Dict, List

from loguru import logger

from helpers import parse_account
import logging_utils
from logging_utils import verbose_log, debug_log, trace_log
from display.formatting import format_account_user
from display.tables import display_facility_node_analysis


def analyze_facility_node_distribution(
    facility: str,
    facility_accounts: List[Dict],
    facility_preemptable: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Analyze job placement across nodes within a facility."""
    node_to_accounts: Dict[str, set] = {}
    node_to_jobs: Dict[str, List[Dict]] = {}

    for job in facility_preemptable:
        job_account = job.get("account", "")
        for node in job.get("nodes", []):
            if node not in node_to_accounts:
                node_to_accounts[node] = set()
                node_to_jobs[node] = []
            node_to_accounts[node].add(job_account)
            node_to_jobs[node].append(job)

    single_account_nodes = []
    multi_account_nodes = []
    for node, accounts in node_to_accounts.items():
        if len(accounts) == 1:
            single_account_nodes.append((node, list(accounts)[0]))
        else:
            multi_account_nodes.append((node, list(accounts)))

    fragmentation_score = len(multi_account_nodes) / len(node_to_accounts) if node_to_accounts else 0.0

    return {
        "total_nodes": len(node_to_accounts),
        "single_account_nodes": single_account_nodes,
        "multi_account_nodes": multi_account_nodes,
        "fragmentation_score": fragmentation_score,
        "node_to_accounts": node_to_accounts,
        "node_to_jobs": node_to_jobs,
    }


def process_facility(
    facility: str,
    facility_accounts: List[Dict],
    preemptable_jobs: List[Dict[str, Any]],
) -> None:
    """Process a single facility to log consolidation opportunities."""
    total_accounts = len(facility_accounts)
    total_pending = sum(r["pending_count"] for r in facility_accounts)
    total_preemptable = sum(r["preemptable_count"] for r in facility_accounts)
    total_to_kill = sum(len(r["jobs_to_terminate"]) for r in facility_accounts)

    logger.info(
        f"facility_process facility={facility} accounts={total_accounts} "
        f"pending={total_pending} preemptable={total_preemptable} to_terminate={total_to_kill}"
    )

    facility_preemptable = [
        j for j in preemptable_jobs
        if parse_account(j.get("account", ""))["facility"] == facility
        and parse_account(j.get("account", ""))["repo"] != "default"
    ]

    if not facility_preemptable:
        trace_log(f"No preemptable jobs from facility {facility}")
        return

    node_distribution = analyze_facility_node_distribution(facility, facility_accounts, facility_preemptable)

    facility_nodes = set()
    node_to_preemptable_jobs = {}

    for job in facility_preemptable:
        nodes = job.get("nodes", [])
        facility_nodes.update(nodes)
        for node in nodes:
            if node not in node_to_preemptable_jobs:
                node_to_preemptable_jobs[node] = []
            node_to_preemptable_jobs[node].append(job)

    if facility_nodes and logging_utils.VERBOSITY >= 1:
        nodes_by_partition: Dict[str, set] = {}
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
                accounts_on_node = {job.get("account", "") for job in jobs_on_node}
                debug_log(f"    Node: {node} jobs={len(jobs_on_node)} mem_gb={total_mem_gb:.2f} accounts={','.join(sorted(accounts_on_node))}")
                for job in jobs_on_node:
                    account_user = format_account_user(account=job.get("account"), user=job.get("user"))
                    account_display = account_user if account_user else job.get("account", "N/A")
                    debug_log(f"      job_id={job.get('job_id','N/A')} account={account_display} mem_gb={job.get('mem_gb',0):.2f} state={job.get('state','N/A')}")
        debug_log("")

    display_facility_node_analysis(facility, node_distribution)


def process_facility_consolidation(
    account_results: List[Dict],
    preemptable_jobs: List[Dict[str, Any]],
) -> None:
    """Analyze job placement at the facility level to identify consolidation opportunities."""
    verbose_log("Analyzing job placement by facility to identify consolidation opportunities")

    facility_groups: Dict[str, List[Dict]] = {}
    for result in account_results:
        facility = parse_account(result["account"])["facility"]
        if facility not in facility_groups:
            facility_groups[facility] = []
        facility_groups[facility].append(result)

    verbose_log(f"Found {len(facility_groups)} unique facility/facilities: {', '.join(sorted(facility_groups.keys()))}")

    for facility in sorted(facility_groups.keys()):
        process_facility(facility, facility_groups[facility], preemptable_jobs)
