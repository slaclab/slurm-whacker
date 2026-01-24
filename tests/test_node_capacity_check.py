#!/usr/bin/env python3
"""
Test for node capacity checking logic when multiple preemptable jobs exist.

This test verifies that the eviction logic correctly accounts for ALL preemptable
jobs on a node when determining if a pending job can fit, not just the ones being
considered for eviction.

Bug scenario:
- Node has 480GB total capacity
- Running: 2 non-preemptable jobs (195GB each = 390GB) + 1 preemptable job (30GB)
- AllocMem = 420GB
- Pending job needs 195GB
- Even if we kill the 30GB preemptable job, the node cannot fit the pending job:
  390GB (non-preemptable) + 195GB (pending) = 585GB > 480GB capacity
- Therefore, the script should NOT evict the preemptable job
"""

import sys
from pathlib import Path

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from kill_preemptable_jobs import (
    calculate_minimum_jobs_needed,
    parse_tres_value,
)


def test_node_capacity_with_multiple_preemptable_jobs():
    """
    Test that we correctly reject a node when non-preemptable jobs + pending job
    exceeds node capacity, even if we have preemptable jobs to kill.
    """
    # Node info: 480GB total, 420GB allocated (390GB non-preempt + 30GB preempt)
    node_mem_info = {
        "sdfmilan088": {
            "total_mem_gb": 480.0,
            "allocated_mem_gb": 420.0,
            "free_mem_gb": 60.0,  # Some small amount free
            "partition": "milano",
        }
    }

    # Pending job needs 195GB
    pending_jobs = [
        {
            "job_id": "pending001",
            "cpus": "16",
            "mem": "195GB",
            "gpus": "0",
        }
    ]

    # One preemptable job with 30GB (the only job we could kill)
    # This job runs on sdfmilan088
    terminatable_jobs = [
        {
            "job_id": "18859361",
            "user": "ytl",
            "account": "shared:default",
            "priority": "2",
            "cpus": "80",
            "mem": "30GB",
            "gpus": "0",
            "nodes": ["sdfmilan088"],
        }
    ]

    result = calculate_minimum_jobs_needed(
        pending_jobs, terminatable_jobs, node_mem_info
    )

    # The key assertion: we should NOT find a viable node
    # because non-preemptable memory (390GB) + pending job (195GB) = 585GB > 480GB
    assert result["best_node_for_mem"] is None, (
        f"Expected no viable node, but found {result['best_node_for_mem']}. "
        f"Node capacity check failed: 390GB non-preemptable + 195GB pending = 585GB > 480GB capacity"
    )

    # Additional checks
    assert result["insufficient_mem"] is True, "Should report insufficient memory"
    print("✓ Test passed: Correctly rejected node when capacity insufficient")


def test_node_capacity_with_sufficient_space():
    """
    Test that we correctly accept a node when there's enough capacity
    after accounting for non-preemptable jobs.
    """
    # Node info: 480GB total, 300GB allocated (250GB non-preempt + 50GB preempt)
    node_mem_info = {
        "sdfmilan088": {
            "total_mem_gb": 480.0,
            "allocated_mem_gb": 300.0,
            "free_mem_gb": 180.0,
            "partition": "milano",
        }
    }

    # Pending job needs 195GB
    pending_jobs = [
        {
            "job_id": "pending001",
            "cpus": "16",
            "mem": "195GB",
            "gpus": "0",
        }
    ]

    # One preemptable job with 50GB
    terminatable_jobs = [
        {
            "job_id": "preempt001",
            "user": "user1",
            "account": "shared:default",
            "priority": "2",
            "cpus": "40",
            "mem": "50GB",
            "gpus": "0",
            "nodes": ["sdfmilan088"],
        }
    ]

    result = calculate_minimum_jobs_needed(
        pending_jobs, terminatable_jobs, node_mem_info
    )

    # Should find a viable node because:
    # - Non-preemptable: 300GB allocated - 50GB preemptable = 250GB
    # - 250GB + 195GB = 445GB < 480GB capacity ✓
    assert result["best_node_for_mem"] == "sdfmilan088", (
        f"Expected sdfmilan088 to be viable, got {result['best_node_for_mem']}"
    )

    assert result["insufficient_mem"] is False, "Should have sufficient memory"
    assert result["min_jobs_needed"] == 1, "Should need to kill 1 job"
    print("✓ Test passed: Correctly accepted node when capacity sufficient")


def test_node_capacity_with_multiple_preemptable_jobs_same_node():
    """
    Test with multiple preemptable jobs on the same node.
    Even after killing all preemptable jobs, if non-preemptable + pending exceeds capacity, reject.
    """
    # Node: 480GB total, 450GB allocated
    # 350GB non-preemptable + 100GB preemptable (split across 2 jobs: 60GB + 40GB)
    node_mem_info = {
        "sdfmilan088": {
            "total_mem_gb": 480.0,
            "allocated_mem_gb": 450.0,
            "free_mem_gb": 30.0,
            "partition": "milano",
        }
    }

    # Pending job needs 150GB (more than can fit even after killing all preemptable)
    pending_jobs = [
        {
            "job_id": "pending001",
            "cpus": "16",
            "mem": "150GB",
            "gpus": "0",
        }
    ]

    # Two preemptable jobs: 60GB and 40GB (total 100GB)
    terminatable_jobs = [
        {
            "job_id": "preempt001",
            "user": "user1",
            "account": "shared:default",
            "priority": "1",  # Lower priority, will be killed first
            "cpus": "48",
            "mem": "60GB",
            "gpus": "0",
            "nodes": ["sdfmilan088"],
        },
        {
            "job_id": "preempt002",
            "user": "user2",
            "account": "shared:repo2",
            "priority": "2",  # Higher priority, would be killed second
            "cpus": "32",
            "mem": "40GB",
            "gpus": "0",
            "nodes": ["sdfmilan088"],
        },
    ]

    result = calculate_minimum_jobs_needed(
        pending_jobs, terminatable_jobs, node_mem_info
    )

    # The key check: we need to account for ALL preemptable jobs (100GB total)
    # Non-preemptable = 450GB - 100GB = 350GB
    # Even after killing ALL preemptable jobs: 350GB (non-preempt) + 150GB (pending) = 500GB > 480GB
    # So this should FAIL
    assert result["best_node_for_mem"] is None, (
        f"Expected no viable node, but found {result['best_node_for_mem']}. "
        f"Even after killing all preemptable jobs (100GB), "
        f"350GB non-preempt + 150GB pending = 500GB > 480GB capacity"
    )

    print("✓ Test passed: Correctly rejects when non-preemptable + pending exceeds capacity")


def test_node_capacity_edge_case_exact_fit():
    """
    Test edge case where pending job exactly fits after eviction.
    """
    # Node: 480GB total, 480GB allocated (430GB non-preempt + 50GB preempt)
    node_mem_info = {
        "sdfmilan088": {
            "total_mem_gb": 480.0,
            "allocated_mem_gb": 480.0,
            "free_mem_gb": 0.0,
            "partition": "milano",
        }
    }

    # Pending job needs exactly 50GB
    pending_jobs = [
        {
            "job_id": "pending001",
            "cpus": "16",
            "mem": "50GB",
            "gpus": "0",
        }
    ]

    # One 50GB preemptable job
    terminatable_jobs = [
        {
            "job_id": "preempt001",
            "user": "user1",
            "account": "shared:default",
            "priority": "1",
            "cpus": "40",
            "mem": "50GB",
            "gpus": "0",
            "nodes": ["sdfmilan088"],
        }
    ]

    result = calculate_minimum_jobs_needed(
        pending_jobs, terminatable_jobs, node_mem_info
    )

    # Should work: 430GB + 50GB = 480GB (exact fit)
    assert result["best_node_for_mem"] == "sdfmilan088", (
        f"Expected exact fit to work, got {result['best_node_for_mem']}"
    )
    assert result["min_jobs_needed"] == 1, "Should kill exactly 1 job"
    print("✓ Test passed: Exact fit case works correctly")


if __name__ == "__main__":
    print("Testing node capacity checking logic...\n")
    
    test_node_capacity_with_multiple_preemptable_jobs()
    test_node_capacity_with_sufficient_space()
    test_node_capacity_with_multiple_preemptable_jobs_same_node()
    test_node_capacity_edge_case_exact_fit()
    
    print("\n✅ All tests passed!")