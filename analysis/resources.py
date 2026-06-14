"""Pure resource analysis: calculate_minimum_jobs_needed, select_jobs_to_terminate,
parse_tres_value, sort_jobs_by_priority, group_jobs_by_partition."""
from collections import defaultdict
from typing import Any, Dict, List, Optional

from loguru import logger
from helpers import parse_account, parse_job_array_count
from logging_utils import debug_log


def parse_tres_value(tres_str: str, is_memory: bool = False) -> float:
    """Parse TRES value to numeric format.

    Args:
        tres_str: TRES value (e.g., "32", "30.0GB")
        is_memory: If True, parse as GB (strips "GB" suffix), otherwise parse as count.
    """
    if not tres_str or tres_str == "N/A":
        return 0.0
    try:
        if is_memory:
            if tres_str.endswith("GB"):
                return float(tres_str[:-2])
            return float(tres_str)
        else:
            return float(tres_str)
    except (ValueError, AttributeError):
        return 0.0


def sort_jobs_by_priority(jobs: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """Sort jobs by priority ascending (lowest first), preferring 'default' repo at equal priority."""
    # Precompute once per unique account string — parse_account uses a regex
    # and dict construction; most clusters have many jobs sharing few accounts.
    # Use a set to deduplicate before calling parse_account, so it fires exactly
    # once per unique string regardless of how many jobs share the same account.
    account_cache: Dict[str, Dict] = {
        acct: parse_account(acct)
        for acct in {job.get("account", "") for job in jobs}
    }

    def get_sort_key(job):
        try:
            priority = int(job["priority"])
        except (ValueError, KeyError):
            priority = float("inf")
        # account_cache captured from enclosing scope — no closure-over-loop hazard
        parsed = account_cache[job.get("account", "")]
        is_default = 0 if parsed.get("repo") == "default" else 1
        return (priority, is_default)

    return sorted(jobs, key=get_sort_key)


def group_jobs_by_partition(jobs: List[Dict]) -> Dict[str, List[Dict]]:
    """Group jobs by their partition field."""
    jobs_by_partition = defaultdict(list)
    for job in jobs:
        jobs_by_partition[job.get("partition", "unknown")].append(job)
    return dict(jobs_by_partition)


def calculate_minimum_jobs_needed(
    pending_jobs: List[Dict[str, str]],
    terminatable_jobs: List[Dict[str, str]],
    node_mem_info: Dict[str, Dict[str, float]],
) -> Dict:
    """Calculate minimum terminatable jobs needed to free resources for pending jobs.

    Returns a dict with analysis results including min_jobs_needed, insufficient_* flags,
    mem_job_ids, and best_node_for_mem.
    """
    debug_log("STEP 1: ANALYZING RESOURCE REQUIREMENTS")

    sorted_pending = sorted(
        pending_jobs,
        key=lambda j: (
            int(parse_tres_value(j.get("gpus", "0"))),
            parse_tres_value(j.get("mem", "0"), is_memory=True),
            parse_tres_value(j.get("cpus", "0")),
        ),
        reverse=True,
    )

    target_jobs = sorted_pending

    max_cpus_needed = 0.0
    max_mem_needed = 0.0
    max_gpus_needed = 0
    target_cpus_needed = 0.0
    target_mem_needed = 0.0
    target_gpus_needed = 0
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
        total_cpus_needed += cpus * job_count
        total_mem_needed += mem * job_count
        total_gpus_needed += gpus * job_count

    for job in target_jobs:
        job_count = parse_job_array_count(job.get("job_id", ""))
        cpus = parse_tres_value(job.get("cpus", "0"))
        mem = parse_tres_value(job.get("mem", "0"), is_memory=True)
        gpus = int(parse_tres_value(job.get("gpus", "0")))
        target_cpus_needed += cpus * job_count
        target_mem_needed = max(target_mem_needed, mem)
        target_gpus_needed += gpus * job_count

    debug_log(
        f"  Total pending jobs: {total_pending_job_count} | "
        f"Largest: {max_cpus_needed:.0f} CPUs, {max_mem_needed:.1f}GB mem, {max_gpus_needed} GPUs | "
        f"All jobs: {target_cpus_needed:.0f} CPUs, {target_mem_needed:.1f}GB mem, {target_gpus_needed} GPUs "
        f"(CPUs/GPUs summed, Memory: largest must fit single node)"
    )
    # Gap 1.1 — identify which pending job set each ceiling
    if sorted_pending:
        mem_driver = sorted_pending[0]
        debug_log(
            f"  pending_ceilings mem_driver=job_id={mem_driver.get('job_id','?')} "
            f"mem={parse_tres_value(mem_driver.get('mem','0'), is_memory=True):.1f}GB "
            f"cpus={parse_tres_value(mem_driver.get('cpus','0')):.0f} "
            f"gpus={int(parse_tres_value(mem_driver.get('gpus','0')))}"
        )

    jobs_by_node = defaultdict(list)
    for job in terminatable_jobs:
        for node in job.get("nodes", []):
            jobs_by_node[node].append(job)

    best_node_for_mem = None
    best_node_mem_freed = 0.0
    best_node_jobs_needed = []
    max_free_mem = (
        max(node_mem_info[n]["free_mem_gb"] for n in node_mem_info) if node_mem_info else 0.0
    )
    mem_needed_from_jobs = target_mem_needed - max_free_mem
    memory_already_satisfied = (max_free_mem >= target_mem_needed) if target_mem_needed > 0 else True

    if mem_needed_from_jobs > 0 and node_mem_info:
        debug_log(
            f"STEP 2: MEMORY ANALYSIS (Per-Node) - Target: {target_mem_needed:.1f}GB | "
            f"Free: {max_free_mem:.1f}GB (max) | Need to free: {mem_needed_from_jobs:.1f}GB"
        )

        # Precompute outside the per-node loop — multi-node jobs would otherwise
        # trigger parse_account once per node they appear on.
        account_cache: Dict[str, Dict] = {
            acct: parse_account(acct)
            for acct in {job.get("account", "") for job in terminatable_jobs}
        }

        for node_name in sorted(jobs_by_node.keys()):
            if node_name not in node_mem_info:
                continue

            free_mem = node_mem_info[node_name]["free_mem_gb"]
            node_jobs = jobs_by_node[node_name]
            node_jobs_sorted = sorted(
                node_jobs,
                key=lambda j: (
                    int(j.get("priority", 0)),
                    "default" not in account_cache[j.get("account", "")]["repo"].lower(),
                ),
            )

            total_preemptable_mem = sum(
                parse_tres_value(job.get("mem", "0"), is_memory=True) for job in node_jobs
            )

            cumulative_mem = 0.0
            jobs_needed_on_node = 0
            for job in node_jobs_sorted:
                cumulative_mem += parse_tres_value(job.get("mem", "0"), is_memory=True)
                jobs_needed_on_node += 1
                if free_mem + cumulative_mem >= target_mem_needed:
                    break

            total_available = free_mem + cumulative_mem
            total_node_mem = node_mem_info[node_name]["total_mem_gb"]
            non_terminatable_mem = node_mem_info[node_name]["allocated_mem_gb"] - total_preemptable_mem
            fits_on_node = (non_terminatable_mem + target_mem_needed) <= total_node_mem

            if total_available >= target_mem_needed and fits_on_node:
                if best_node_for_mem is None or jobs_needed_on_node < len(best_node_jobs_needed):
                    best_node_for_mem = node_name
                    best_node_mem_freed = cumulative_mem
                    best_node_jobs_needed = node_jobs_sorted[:jobs_needed_on_node]
                    debug_log(
                        f"  Node {node_name} accepted: can free {cumulative_mem:.1f}GB "
                        f"({jobs_needed_on_node} preemptable jobs), "
                        f"non-terminatable={non_terminatable_mem:.1f}GB, "
                        f"pending needs {target_mem_needed:.1f}GB, "
                        f"total capacity={total_node_mem:.1f}GB, "
                        f"would use {non_terminatable_mem + target_mem_needed:.1f}GB"
                    )
            elif total_available >= target_mem_needed and not fits_on_node:
                debug_log(
                    f"  Node {node_name} rejected: killing {jobs_needed_on_node} preemptable job(s) "
                    f"would free {cumulative_mem:.1f}GB, but non-preemptable jobs use "
                    f"{non_terminatable_mem:.1f}GB + pending job needs {target_mem_needed:.1f}GB = "
                    f"{non_terminatable_mem + target_mem_needed:.1f}GB > node capacity {total_node_mem:.1f}GB "
                    f"(total {len(node_jobs)} preemptable jobs on node: {total_preemptable_mem:.1f}GB)"
                )
            else:
                debug_log(
                    f"  Node {node_name} skipped: can only free {cumulative_mem:.1f}GB + "
                    f"{free_mem:.1f}GB free = {total_available:.1f}GB < {target_mem_needed:.1f}GB needed"
                )

        if best_node_for_mem:
            debug_log(
                f"  Memory Decision: Node {best_node_for_mem} | "
                f"Free: {node_mem_info[best_node_for_mem]['free_mem_gb']:.1f}GB + "
                f"Will free: {best_node_mem_freed:.1f}GB ({len(best_node_jobs_needed)} jobs) = "
                f"{node_mem_info[best_node_for_mem]['free_mem_gb'] + best_node_mem_freed:.1f}GB / "
                f"{target_mem_needed:.1f}GB needed"
            )
        else:
            debug_log(f"  Cannot satisfy {target_mem_needed:.1f}GB memory requirement on any single node")
    elif memory_already_satisfied and node_mem_info:
        best_node_for_mem = max(node_mem_info.keys(), key=lambda n: node_mem_info[n]["free_mem_gb"])
        debug_log(
            f"STEP 2: MEMORY ANALYSIS (Per-Node) - Target: {target_mem_needed:.1f}GB | "
            f"Sufficient memory available: {max_free_mem:.1f}GB on {best_node_for_mem} (no jobs to kill)"
        )

    debug_log(
        f"STEP 3: CPU & GPU ANALYSIS (aggregates across nodes) - "
        f"Target: CPUs={target_cpus_needed:.0f}, GPUs={target_gpus_needed} | "
        f"Evaluating preemptable jobs (by priority, lowest first)"
    )

    cumulative_cpus = 0.0
    cumulative_gpus = 0
    min_jobs_needed = 0
    jobs_for_cpu = 0 if target_cpus_needed > 0 else -1
    if best_node_jobs_needed:
        jobs_for_mem = len(best_node_jobs_needed)
    elif memory_already_satisfied:
        jobs_for_mem = -1
    else:
        jobs_for_mem = 0
    jobs_for_gpu = 0 if target_gpus_needed > 0 else -1

    mem_job_ids = {job["job_id"] for job in best_node_jobs_needed} if best_node_jobs_needed else set()
    cpu_satisfied_at = None
    gpu_satisfied_at = None

    for idx, job in enumerate(terminatable_jobs, 1):
        job_cpus = parse_tres_value(job.get("cpus", "0"))
        job_gpus = int(parse_tres_value(job.get("gpus", "0")))
        cumulative_cpus += job_cpus
        cumulative_gpus += job_gpus

        if jobs_for_cpu == 0 and cumulative_cpus >= target_cpus_needed:
            jobs_for_cpu = idx
            cpu_satisfied_at = idx
        if jobs_for_gpu == 0 and cumulative_gpus >= target_gpus_needed:
            jobs_for_gpu = idx
            gpu_satisfied_at = idx

        cpu_met = jobs_for_cpu != 0
        mem_met = jobs_for_mem != 0
        gpu_met = jobs_for_gpu != 0

        if cpu_met and mem_met and gpu_met:
            mem_jobs_cpus = sum(parse_tres_value(j.get("cpus", "0")) for j in best_node_jobs_needed) if best_node_jobs_needed else 0.0
            mem_jobs_gpus = sum(int(parse_tres_value(j.get("gpus", "0"))) for j in best_node_jobs_needed) if best_node_jobs_needed else 0

            mem_status = f"Memory: {jobs_for_mem} job(s) required" if jobs_for_mem > 0 else "Memory: Already satisfied"
            cpu_status = f"CPU: Satisfied at job #{cpu_satisfied_at}" if cpu_satisfied_at else "CPU: Already satisfied"
            gpu_status = f"GPU: Satisfied at job #{gpu_satisfied_at}" if gpu_satisfied_at else "GPU: Already satisfied"
            debug_log(f"STEP 4: DETERMINING MINIMUM JOB SET - {mem_status} | {cpu_status} | {gpu_status}")

            if (jobs_for_mem > 0 and mem_jobs_cpus >= target_cpus_needed and mem_jobs_gpus >= target_gpus_needed):
                min_jobs_needed = jobs_for_mem
                debug_log(f"Decision: Memory-required jobs ALONE satisfy ALL requirements, min_jobs_to_kill={min_jobs_needed}")
            else:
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

    if min_jobs_needed == 0:
        min_jobs_needed = len(terminatable_jobs)
        if jobs_for_cpu == 0:
            jobs_for_cpu = len(terminatable_jobs)
        if jobs_for_mem == 0:
            jobs_for_mem = len(terminatable_jobs)
        if jobs_for_gpu == 0:
            jobs_for_gpu = len(terminatable_jobs)

    display_jobs_for_cpu = jobs_for_cpu if jobs_for_cpu >= 0 else 0
    display_jobs_for_mem = jobs_for_mem if jobs_for_mem >= 0 else 0
    display_jobs_for_gpu = jobs_for_gpu if jobs_for_gpu >= 0 else 0

    max_free_mem = (
        max(node_mem_info[n]["free_mem_gb"] for n in node_mem_info) if node_mem_info else 0.0
    )
    insufficient_cpus = cumulative_cpus < target_cpus_needed
    insufficient_mem = (
        (best_node_mem_freed + max_free_mem < target_mem_needed) if target_mem_needed > 0 else False
    )
    debug_log(
        f"insufficient_mem calculation: best_node_mem_freed={best_node_mem_freed:.1f}GB + "
        f"max_free_mem={max_free_mem:.1f}GB = {best_node_mem_freed + max_free_mem:.1f}GB < "
        f"target_mem_needed={target_mem_needed:.1f}GB => insufficient_mem={insufficient_mem}"
    )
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
        "mem_job_ids": mem_job_ids,
        "best_node_for_mem": best_node_for_mem,
        # jobs_by_node passed through so select_jobs_to_terminate can reuse it
        # rather than rebuilding from terminatable_jobs. Plain dict (not defaultdict).
        "jobs_by_node": dict(jobs_by_node),
    }


def select_jobs_to_terminate(
    sorted_jobs: List[Dict],
    analysis: Dict,
    node_mem_info: Optional[Dict[str, Dict[str, float]]] = None,
) -> List[Dict]:
    """Select which jobs to terminate based on resource analysis."""
    debug_log(
        f"select_jobs_to_terminate: insufficient_mem={analysis.get('insufficient_mem')}, "
        f"insufficient_cpus={analysis.get('insufficient_cpus')}, "
        f"insufficient_gpus={analysis.get('insufficient_gpus')}"
    )
    debug_log(
        f"select_jobs_to_terminate: total_mem_needed={analysis.get('total_mem_needed')}, "
        f"best_node_for_mem={analysis.get('best_node_for_mem')}, "
        f"mem_job_ids={analysis.get('mem_job_ids')}"
    )

    # Gap 1.3 — promote insufficient-resource skips to INFO (visible without -vv)
    if analysis.get("insufficient_mem"):
        logger.info(
            f"skip_termination reason=insufficient_mem "
            f"target_mem_gb={analysis.get('total_mem_needed', 0):.1f} "
            f"best_node_can_free_gb={analysis.get('cumulative_mem_at_min', 0):.1f} "
            f"max_free_mem_gb={analysis.get('free_mem_available', 0):.1f}"
        )
        return []
    if analysis.get("insufficient_cpus"):
        logger.info(
            f"skip_termination reason=insufficient_cpus "
            f"target_cpus={analysis.get('total_cpus_needed', 0):.0f} "
            f"all_preemptable_cpus={analysis.get('cumulative_cpus_at_min', 0):.0f}"
        )
        return []
    if analysis.get("insufficient_gpus"):
        logger.info(
            f"skip_termination reason=insufficient_gpus "
            f"target_gpus={analysis.get('total_gpus_needed', 0)} "
            f"all_preemptable_gpus={analysis.get('cumulative_gpus_at_min', 0)}"
        )
        return []

    jobs_to_terminate = []
    mem_job_ids = analysis.get("mem_job_ids", set())
    mem_needed = analysis.get("total_mem_needed", 0)
    best_node_for_mem = analysis.get("best_node_for_mem")

    viable_nodes = set()
    if best_node_for_mem:
        viable_nodes.add(best_node_for_mem)

    if node_mem_info and mem_needed > 0:
        for node_name, node_info in node_mem_info.items():
            if node_info.get("free_mem_gb", 0) >= mem_needed:
                viable_nodes.add(node_name)
    elif mem_needed == 0:
        for job in sorted_jobs:
            viable_nodes.update(job.get("nodes", []))

    if viable_nodes:
        debug_log(f"Viable nodes for memory requirement ({mem_needed:.1f}GB): {', '.join(sorted(viable_nodes))}")

    mem_jobs = []
    for job in sorted_jobs:
        if job["job_id"] in mem_job_ids:
            mem_jobs.append(job)
            jobs_to_terminate.append(job)
            # Gap 1.4 — log why this specific job was selected
            debug_log(
                f"  select_job job_id={job['job_id']} reason=memory_node "
                f"node={best_node_for_mem} "
                f"mem_contribution_gb={parse_tres_value(job.get('mem', '0'), is_memory=True):.1f} "
                f"priority={job.get('priority', '?')}"
            )

    if mem_jobs:
        mem_jobs_cpus = sum(parse_tres_value(j.get("cpus", "0")) for j in mem_jobs)
        mem_jobs_gpus = sum(int(parse_tres_value(j.get("gpus", "0"))) for j in mem_jobs)

        if mem_jobs_cpus >= analysis["total_cpus_needed"] and mem_jobs_gpus >= analysis["total_gpus_needed"]:
            pass
        else:
            best_node = analysis.get("best_node_for_mem")
            for job in sorted_jobs:
                if (
                    job["job_id"] not in mem_job_ids
                    and len(jobs_to_terminate) < analysis["min_jobs_needed"]
                    and best_node
                    and best_node in job.get("nodes", [])
                ):
                    jobs_to_terminate.append(job)
                    debug_log(
                        f"  select_job job_id={job['job_id']} reason=cpu_gpu_fill_same_node "
                        f"node={best_node} cpus={parse_tres_value(job.get('cpus', '0')):.0f} "
                        f"gpus={int(parse_tres_value(job.get('gpus', '0')))} "
                        f"priority={job.get('priority', '?')}"
                    )

            for job in sorted_jobs:
                if (
                    job["job_id"] not in mem_job_ids
                    and len(jobs_to_terminate) < analysis["min_jobs_needed"]
                    and job not in jobs_to_terminate
                ):
                    job_nodes = set(job.get("nodes", []))
                    if job_nodes & viable_nodes:
                        jobs_to_terminate.append(job)
                        debug_log(
                            f"  select_job job_id={job['job_id']} reason=cpu_gpu_fill_viable_node "
                            f"node={next(iter(job_nodes & viable_nodes), '?')} "
                            f"cpus={parse_tres_value(job.get('cpus', '0')):.0f} "
                            f"gpus={int(parse_tres_value(job.get('gpus', '0')))} "
                            f"priority={job.get('priority', '?')}"
                        )

            # Post-selection verification: min_jobs_needed is computed from a sequential
            # CPU/GPU scan that may not account for the specific jobs actually chosen for
            # memory. Recompute the actual resources in jobs_to_terminate and extend if
            # the selected set still doesn't satisfy CPU or GPU targets.
            selected_ids = {j["job_id"] for j in jobs_to_terminate}
            actual_cpus = sum(parse_tres_value(j.get("cpus", "0")) for j in jobs_to_terminate)
            actual_gpus = sum(int(parse_tres_value(j.get("gpus", "0"))) for j in jobs_to_terminate)
            cpu_target = analysis["total_cpus_needed"]
            gpu_target = analysis["total_gpus_needed"]

            if actual_cpus < cpu_target or actual_gpus < gpu_target:
                debug_log(
                    f"  post_selection_gap: actual_cpus={actual_cpus:.0f}/{cpu_target:.0f} "
                    f"actual_gpus={actual_gpus}/{gpu_target} — extending selection"
                )
                # Memory is already handled by the memory-required jobs above.
                # Additional jobs here are purely for CPU/GPU — any sorted job qualifies,
                # not just those on viable-memory nodes.
                for job in sorted_jobs:
                    if actual_cpus >= cpu_target and actual_gpus >= gpu_target:
                        break
                    if job["job_id"] in selected_ids:
                        continue
                    jobs_to_terminate.append(job)
                    selected_ids.add(job["job_id"])
                    actual_cpus += parse_tres_value(job.get("cpus", "0"))
                    actual_gpus += int(parse_tres_value(job.get("gpus", "0")))
                    debug_log(
                        f"  select_job job_id={job['job_id']} reason=post_selection_cpu_gpu_gap "
                        f"node={job.get('nodes', ['?'])[0]} "
                        f"cpus={parse_tres_value(job.get('cpus', '0')):.0f} "
                        f"gpus={int(parse_tres_value(job.get('gpus', '0')))} "
                        f"priority={job.get('priority', '?')}"
                    )
    else:
        cpus_needed = analysis["total_cpus_needed"]
        gpus_needed = analysis["total_gpus_needed"]

        # Use the jobs_by_node dict already built by calculate_minimum_jobs_needed
        # if available. The cached dict maps ALL nodes (no viable_nodes filter), so
        # apply the filter here to preserve the same selection semantics.
        _cached_jbn = analysis.get("jobs_by_node")
        if _cached_jbn is not None:
            jobs_by_node = {n: jobs for n, jobs in _cached_jbn.items() if n in viable_nodes}
        else:
            jobs_by_node = defaultdict(list)
            for job in sorted_jobs:
                for node in job.get("nodes", []):
                    if node in viable_nodes:
                        jobs_by_node[node].append(job)

        best_single_node = None
        best_single_node_jobs = []
        min_jobs_on_single_node = float("inf")

        # Precompute outside the per-node loop — same rationale as calculate_minimum
        account_cache: Dict[str, Dict] = {
            acct: parse_account(acct)
            for acct in {job.get("account", "") for job in sorted_jobs}
        }

        for node, node_jobs in jobs_by_node.items():
            seen = set()
            unique_node_jobs = []
            for job in node_jobs:
                if job["job_id"] not in seen:
                    seen.add(job["job_id"])
                    unique_node_jobs.append(job)

            node_jobs_sorted = sorted(
                unique_node_jobs,
                key=lambda j: (
                    float(j.get("priority", "0")),
                    0 if account_cache[j.get("account", "")].get("repo") == "default" else 1,
                ),
            )

            cumulative_cpus = 0.0
            cumulative_gpus = 0
            jobs_needed = []

            for job in node_jobs_sorted:
                cumulative_cpus += parse_tres_value(job.get("cpus", "0"))
                cumulative_gpus += int(parse_tres_value(job.get("gpus", "0")))
                jobs_needed.append(job)

                if cumulative_cpus >= cpus_needed and cumulative_gpus >= gpus_needed:
                    if len(jobs_needed) < min_jobs_on_single_node:
                        best_single_node = node
                        best_single_node_jobs = jobs_needed.copy()
                        min_jobs_on_single_node = len(jobs_needed)
                    break

        if best_single_node:
            jobs_to_terminate.extend(best_single_node_jobs)
            debug_log(f"Optimized: All requirements satisfied by killing {len(best_single_node_jobs)} job(s) on single node {best_single_node}")
            for j in best_single_node_jobs:
                debug_log(
                    f"  select_job job_id={j['job_id']} reason=single_node_optimal "
                    f"node={best_single_node} cpus={parse_tres_value(j.get('cpus', '0')):.0f} "
                    f"gpus={int(parse_tres_value(j.get('gpus', '0')))} "
                    f"priority={j.get('priority', '?')}"
                )
        else:
            best_node = analysis.get("best_node_for_mem")
            if best_node:
                for job in sorted_jobs:
                    if len(jobs_to_terminate) < analysis["min_jobs_needed"] and best_node in job.get("nodes", []):
                        jobs_to_terminate.append(job)
                        debug_log(
                            f"  select_job job_id={job['job_id']} reason=multi_node_best_mem_node "
                            f"node={best_node} cpus={parse_tres_value(job.get('cpus', '0')):.0f} "
                            f"gpus={int(parse_tres_value(job.get('gpus', '0')))} "
                            f"priority={job.get('priority', '?')}"
                        )

            for job in sorted_jobs:
                if job not in jobs_to_terminate and len(jobs_to_terminate) < analysis["min_jobs_needed"]:
                    job_nodes = set(job.get("nodes", []))
                    if job_nodes & viable_nodes:
                        jobs_to_terminate.append(job)
                        debug_log(
                            f"  select_job job_id={job['job_id']} reason=multi_node_viable "
                            f"node={next(iter(job_nodes & viable_nodes), '?')} "
                            f"cpus={parse_tres_value(job.get('cpus', '0')):.0f} "
                            f"gpus={int(parse_tres_value(job.get('gpus', '0')))} "
                            f"priority={job.get('priority', '?')}"
                        )

    return jobs_to_terminate
