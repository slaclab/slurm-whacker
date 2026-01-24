#!/usr/bin/env python3
"""
Test for select_jobs_to_terminate function.

This test verifies that the job selection logic correctly handles cases where
resources are insufficient even after killing all preemptable jobs.

Bug scenario (fixed):
- Pending job needs 468.8GB memory
- No single node can provide this much memory even after killing all preemptable jobs
- Previously: script would still select jobs for termination based on CPU/GPU requirements
- Fixed: script now returns empty list when any resource requirement cannot be satisfied
"""

import sys
from pathlib import Path

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from kill_preemptable_jobs import select_jobs_to_terminate


def test_select_jobs_returns_empty_when_memory_insufficient():
    """
    Test that select_jobs_to_terminate returns empty list when memory is insufficient.
    """
    sorted_jobs = [
        {
            "job_id": "19523230",
            "user": "ytl",
            "account": "shared:default@milano",
            "priority": "2",
            "cpus": "48",
            "mem": "30GB",
            "gpus": "0",
            "nodes": ["sdfmilan170"],
            "partition": "milano",
        }
    ]

    # Analysis indicates memory is insufficient
    analysis = {
        "min_jobs_needed": 1,
        "jobs_for_cpu": 1,
        "jobs_for_mem": 1,
        "jobs_for_gpu": 0,
        "total_cpus_needed": 48,
        "total_mem_needed": 468.8,
        "total_gpus_needed": 0,
        "cumulative_cpus_at_min": 48,
        "cumulative_mem_at_min": 30.0,
        "cumulative_gpus_at_min": 0,
        "insufficient_cpus": False,
        "insufficient_mem": True,  # Key flag: memory cannot be satisfied
        "insufficient_gpus": False,
        "free_mem_available": 59.4,
        "mem_needed_from_jobs": 409.4,
        "mem_job_ids": set(),
        "best_node_for_mem": None,
    }

    result = select_jobs_to_terminate(sorted_jobs, analysis)

    assert result == [], (
        f"Expected empty list when memory is insufficient, but got {len(result)} jobs"
    )
    print("✓ Test passed: Returns empty list when memory is insufficient")


def test_select_jobs_returns_empty_when_cpus_insufficient():
    """
    Test that select_jobs_to_terminate returns empty list when CPUs are insufficient.
    """
    sorted_jobs = [
        {
            "job_id": "12345",
            "user": "user1",
            "account": "shared:default",
            "priority": "2",
            "cpus": "48",
            "mem": "30GB",
            "gpus": "0",
            "nodes": ["node001"],
            "partition": "milano",
        }
    ]

    analysis = {
        "min_jobs_needed": 1,
        "jobs_for_cpu": 1,
        "jobs_for_mem": 0,
        "jobs_for_gpu": 0,
        "total_cpus_needed": 500,  # Need 500 CPUs
        "total_mem_needed": 30.0,
        "total_gpus_needed": 0,
        "cumulative_cpus_at_min": 48,  # Can only free 48
        "cumulative_mem_at_min": 30.0,
        "cumulative_gpus_at_min": 0,
        "insufficient_cpus": True,  # Key flag: CPUs cannot be satisfied
        "insufficient_mem": False,
        "insufficient_gpus": False,
        "free_mem_available": 100.0,
        "mem_needed_from_jobs": 0,
        "mem_job_ids": set(),
        "best_node_for_mem": "node001",
    }

    result = select_jobs_to_terminate(sorted_jobs, analysis)

    assert result == [], (
        f"Expected empty list when CPUs are insufficient, but got {len(result)} jobs"
    )
    print("✓ Test passed: Returns empty list when CPUs are insufficient")


def test_select_jobs_returns_empty_when_gpus_insufficient():
    """
    Test that select_jobs_to_terminate returns empty list when GPUs are insufficient.
    """
    sorted_jobs = [
        {
            "job_id": "12345",
            "user": "user1",
            "account": "shared:default",
            "priority": "2",
            "cpus": "16",
            "mem": "30GB",
            "gpus": "1",
            "nodes": ["gpu001"],
            "partition": "gpu",
        }
    ]

    analysis = {
        "min_jobs_needed": 1,
        "jobs_for_cpu": 0,
        "jobs_for_mem": 0,
        "jobs_for_gpu": 1,
        "total_cpus_needed": 16,
        "total_mem_needed": 30.0,
        "total_gpus_needed": 8,  # Need 8 GPUs
        "cumulative_cpus_at_min": 16,
        "cumulative_mem_at_min": 30.0,
        "cumulative_gpus_at_min": 1,  # Can only free 1
        "insufficient_cpus": False,
        "insufficient_mem": False,
        "insufficient_gpus": True,  # Key flag: GPUs cannot be satisfied
        "free_mem_available": 100.0,
        "mem_needed_from_jobs": 0,
        "mem_job_ids": set(),
        "best_node_for_mem": "gpu001",
    }

    result = select_jobs_to_terminate(sorted_jobs, analysis)

    assert result == [], (
        f"Expected empty list when GPUs are insufficient, but got {len(result)} jobs"
    )
    print("✓ Test passed: Returns empty list when GPUs are insufficient")


def test_select_jobs_returns_jobs_when_all_resources_sufficient():
    """
    Test that select_jobs_to_terminate returns jobs when all resources can be satisfied.
    """
    sorted_jobs = [
        {
            "job_id": "12345",
            "user": "user1",
            "account": "shared:default",
            "priority": "2",
            "cpus": "48",
            "mem": "30GB",
            "gpus": "0",
            "nodes": ["node001"],
            "partition": "milano",
        }
    ]

    analysis = {
        "min_jobs_needed": 1,
        "jobs_for_cpu": 1,
        "jobs_for_mem": 0,
        "jobs_for_gpu": 0,
        "total_cpus_needed": 48,
        "total_mem_needed": 30.0,
        "total_gpus_needed": 0,
        "cumulative_cpus_at_min": 48,
        "cumulative_mem_at_min": 30.0,
        "cumulative_gpus_at_min": 0,
        "insufficient_cpus": False,
        "insufficient_mem": False,
        "insufficient_gpus": False,
        "free_mem_available": 100.0,
        "mem_needed_from_jobs": 0,
        "mem_job_ids": set(),
        "best_node_for_mem": "node001",
    }

    result = select_jobs_to_terminate(sorted_jobs, analysis)

    assert len(result) == 1, (
        f"Expected 1 job to be selected, but got {len(result)}"
    )
    assert result[0]["job_id"] == "12345", (
        f"Expected job 12345, but got {result[0]['job_id']}"
    )
    print("✓ Test passed: Returns jobs when all resources are sufficient")


def test_select_jobs_with_memory_jobs_needed():
    """
    Test that select_jobs_to_terminate correctly includes memory-required jobs.
    """
    sorted_jobs = [
        {
            "job_id": "job1",
            "user": "user1",
            "account": "shared:default",
            "priority": "1",
            "cpus": "16",
            "mem": "50GB",
            "gpus": "0",
            "nodes": ["node001"],
            "partition": "milano",
        },
        {
            "job_id": "job2",
            "user": "user2",
            "account": "shared:default",
            "priority": "2",
            "cpus": "32",
            "mem": "100GB",
            "gpus": "0",
            "nodes": ["node001"],
            "partition": "milano",
        },
    ]

    analysis = {
        "min_jobs_needed": 2,
        "jobs_for_cpu": 2,
        "jobs_for_mem": 2,
        "jobs_for_gpu": 0,
        "total_cpus_needed": 48,
        "total_mem_needed": 150.0,
        "total_gpus_needed": 0,
        "cumulative_cpus_at_min": 48,
        "cumulative_mem_at_min": 150.0,
        "cumulative_gpus_at_min": 0,
        "insufficient_cpus": False,
        "insufficient_mem": False,
        "insufficient_gpus": False,
        "free_mem_available": 10.0,
        "mem_needed_from_jobs": 140.0,
        "mem_job_ids": {"job1", "job2"},  # Both jobs needed for memory
        "best_node_for_mem": "node001",
    }

    result = select_jobs_to_terminate(sorted_jobs, analysis)

    assert len(result) == 2, (
        f"Expected 2 jobs to be selected, but got {len(result)}"
    )
    result_ids = {job["job_id"] for job in result}
    assert result_ids == {"job1", "job2"}, (
        f"Expected jobs job1 and job2, but got {result_ids}"
    )
    print("✓ Test passed: Correctly selects memory-required jobs")


if __name__ == "__main__":
    print("Testing select_jobs_to_terminate logic...\n")

    test_select_jobs_returns_empty_when_memory_insufficient()
    test_select_jobs_returns_empty_when_cpus_insufficient()
    test_select_jobs_returns_empty_when_gpus_insufficient()
    test_select_jobs_returns_jobs_when_all_resources_sufficient()
    test_select_jobs_with_memory_jobs_needed()

    print("\n✅ All tests passed!")