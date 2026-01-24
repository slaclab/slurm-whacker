# Node Capacity Bug Fix

## Problem

The script was incorrectly deciding to evict preemptable jobs in scenarios where doing so would not actually allow a pending job to be scheduled. This happened when a node had multiple preemptable jobs, but even after killing some of them, the remaining jobs (non-preemptable + other preemptable jobs not being killed) plus the pending job would exceed the node's total capacity.

## Example Scenario

Consider a node with the following characteristics:
- **Total capacity**: 480GB
- **Currently allocated**: 420GB
  - 2 non-preemptable jobs: 195GB each = 390GB
  - 1 preemptable job: 30GB
- **Pending job**: Requires 195GB

The script was deciding to kill the 30GB preemptable job, but this would be pointless because:
- After killing the 30GB job, non-preemptable jobs still use 390GB
- Pending job needs 195GB
- Total required: 390GB + 195GB = 585GB
- **Node capacity: 480GB** ❌

The pending job cannot fit even after eviction!

## Root Cause

In the `calculate_minimum_jobs_needed()` function, when determining if a node can accommodate a pending job after evicting preemptable jobs, the calculation of `non_terminatable_mem` was incorrect:

```python
# OLD (BUGGY) CODE:
non_terminatable_mem = node_mem_info[node_name]["allocated_mem_gb"] - cumulative_mem
```

Where:
- `allocated_mem_gb` = total memory allocated on the node (ALL jobs)
- `cumulative_mem` = memory that would be freed by killing specific preemptable jobs

**The bug**: This calculation assumed that `cumulative_mem` represented ALL preemptable jobs on the node, but it only represented the subset of preemptable jobs being considered for termination.

If there were additional preemptable jobs on the node that weren't being killed, they would remain in `non_terminatable_mem`, incorrectly making it appear that more memory was available than actually would be.

## The Fix

The fix properly calculates the true non-preemptable memory by accounting for ALL preemptable jobs on the node:

```python
# Calculate total memory of ALL preemptable jobs on this node
total_preemptable_mem = sum(
    parse_tres_value(job.get("mem", "0"), is_memory=True)
    for job in node_jobs
)

# Non-terminatable memory = total allocated - ALL preemptable jobs
non_terminatable_mem = node_mem_info[node_name]["allocated_mem_gb"] - total_preemptable_mem

# Node is only viable if: non-terminatable jobs + pending job <= total capacity
fits_on_node = (non_terminatable_mem + target_mem_needed) <= total_node_mem
```

Now the check correctly verifies that the node has enough capacity to fit the pending job alongside truly non-preemptable workloads, regardless of how many preemptable jobs we decide to kill.

## Testing

A comprehensive test suite was added in `tests/test_node_capacity_check.py` that verifies:

1. ✅ Nodes are correctly rejected when non-preemptable + pending exceeds capacity
2. ✅ Nodes are correctly accepted when there's sufficient capacity after accounting for non-preemptable jobs
3. ✅ Multiple preemptable jobs on the same node are handled correctly
4. ✅ Edge cases like exact-fit scenarios work properly

## Impact

With this fix, the script will:
- **Avoid pointless evictions**: Won't kill preemptable jobs when doing so wouldn't actually help
- **Better resource utilization**: Preemptable jobs can keep running when they're not blocking pending work
- **More accurate logging**: The warning messages now correctly identify when a node is rejected due to capacity constraints

## Files Changed

- `kill_preemptable_jobs.py`: Fixed calculation in `calculate_minimum_jobs_needed()` function (lines ~1986-2012)
- `tests/test_node_capacity_check.py`: New comprehensive test suite
- `docs/node_capacity_fix.md`: This documentation