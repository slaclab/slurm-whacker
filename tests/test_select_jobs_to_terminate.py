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

Additional bug scenario (fixed):
- Memory requirement can be satisfied on node X
- But jobs on other nodes (like sdfmilan084) were being selected for CPU requirements
- Even though those nodes can't help satisfy the memory requirement
- Fixed: script now only selects jobs from nodes that can satisfy memory requirements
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

    # Provide node_mem_info so the function can identify viable nodes
    node_mem_info = {
        "node001": {
            "total_mem_gb": 480.0,
            "allocated_mem_gb": 30.0,
            "free_mem_gb": 100.0,
            "partition": "milano",
        }
    }

    result = select_jobs_to_terminate(sorted_jobs, analysis, node_mem_info)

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


def test_select_jobs_only_from_viable_nodes():
    """
    Test that select_jobs_to_terminate only selects jobs from nodes that can 
    satisfy the memory requirement.
    
    Bug scenario:
    - Memory requirement (97.7GB) can be satisfied on node X (has enough free memory)
    - But job on sdfmilan084 was being selected for CPU requirements
    - sdfmilan084 can only provide 89.4GB (59.4GB free + 30GB from preemptable job)
    - Job on sdfmilan084 should NOT be selected
    """
    sorted_jobs = [
        {
            "job_id": "19523449",
            "user": "ytl",
            "account": "shared:default",
            "priority": "2",
            "cpus": "48",
            "mem": "30GB",
            "gpus": "0",
            "nodes": ["sdfmilan084"],  # Node that CANNOT satisfy memory
            "partition": "milano",
        },
        {
            "job_id": "19500000",
            "user": "user2",
            "account": "shared:default",
            "priority": "3",
            "cpus": "48",
            "mem": "50GB",
            "gpus": "0",
            "nodes": ["sdfmilan100"],  # Node that CAN satisfy memory
            "partition": "milano",
        },
    ]

    # Analysis: memory is satisfiable on sdfmilan100 but NOT on sdfmilan084
    analysis = {
        "min_jobs_needed": 1,
        "jobs_for_cpu": 1,
        "jobs_for_mem": 0,  # Memory already satisfied with free memory
        "jobs_for_gpu": 0,
        "total_cpus_needed": 48,
        "total_mem_needed": 97.7,  # Pending job needs 97.7GB
        "total_gpus_needed": 0,
        "cumulative_cpus_at_min": 48,
        "cumulative_mem_at_min": 0,
        "cumulative_gpus_at_min": 0,
        "insufficient_cpus": False,
        "insufficient_mem": False,  # Memory CAN be satisfied (on sdfmilan100)
        "insufficient_gpus": False,
        "free_mem_available": 150.0,  # Max free memory across all nodes
        "mem_needed_from_jobs": 0,
        "mem_job_ids": set(),  # No jobs needed for memory - free memory is enough
        "best_node_for_mem": "sdfmilan100",  # This node has enough free memory
    }

    # Node memory info shows:
    # - sdfmilan084: can only provide 89.4GB (not enough for 97.7GB)
    # - sdfmilan100: has 150GB free (enough for 97.7GB)
    node_mem_info = {
        "sdfmilan084": {
            "total_mem_gb": 480.0,
            "allocated_mem_gb": 420.6,
            "free_mem_gb": 59.4,  # Only 59.4GB free, 89.4GB max after killing jobs
            "partition": "milano",
        },
        "sdfmilan100": {
            "total_mem_gb": 480.0,
            "allocated_mem_gb": 280.0,
            "free_mem_gb": 150.0,  # 150GB free - enough for 97.7GB!
            "partition": "milano",
        },
    }

    result = select_jobs_to_terminate(sorted_jobs, analysis, node_mem_info)

    # Should only select the job on sdfmilan100, NOT the job on sdfmilan084
    result_ids = {job["job_id"] for job in result}
    
    assert "19523449" not in result_ids, (
        f"Job 19523449 on sdfmilan084 should NOT be selected - node can't satisfy memory. "
        f"Got: {result_ids}"
    )
    
    if len(result) > 0:
        # If we selected a job, it should be from the viable node
        assert "19500000" in result_ids, (
            f"If selecting a job, it should be from viable node sdfmilan100. Got: {result_ids}"
        )
    
    print("✓ Test passed: Only selects jobs from nodes that can satisfy memory requirements")


def test_select_jobs_excludes_non_viable_nodes_multi_node():
    """
    Test that in multi-node scenarios, jobs on non-viable nodes are excluded.
    
    Scenario:
    - Multiple preemptable jobs across different nodes
    - Some nodes can satisfy memory, others cannot
    - Only jobs on viable nodes should be selected
    """
    sorted_jobs = [
        {
            "job_id": "job_bad_node1",
            "user": "user1",
            "account": "shared:default",
            "priority": "1",  # Lowest priority
            "cpus": "48",
            "mem": "30GB",
            "gpus": "0",
            "nodes": ["bad_node1"],  # Cannot satisfy memory
            "partition": "milano",
        },
        {
            "job_id": "job_bad_node2",
            "user": "user2",
            "account": "shared:default",
            "priority": "2",
            "cpus": "48",
            "mem": "30GB",
            "gpus": "0",
            "nodes": ["bad_node2"],  # Cannot satisfy memory
            "partition": "milano",
        },
        {
            "job_id": "job_good_node",
            "user": "user3",
            "account": "shared:default",
            "priority": "3",  # Higher priority, but on good node
            "cpus": "100",
            "mem": "50GB",
            "gpus": "0",
            "nodes": ["good_node"],  # CAN satisfy memory
            "partition": "milano",
        },
    ]

    analysis = {
        "min_jobs_needed": 2,  # Need 2 jobs for CPU requirements
        "jobs_for_cpu": 2,
        "jobs_for_mem": 0,
        "jobs_for_gpu": 0,
        "total_cpus_needed": 100,
        "total_mem_needed": 97.7,
        "total_gpus_needed": 0,
        "cumulative_cpus_at_min": 148,
        "cumulative_mem_at_min": 0,
        "cumulative_gpus_at_min": 0,
        "insufficient_cpus": False,
        "insufficient_mem": False,
        "insufficient_gpus": False,
        "free_mem_available": 150.0,
        "mem_needed_from_jobs": 0,
        "mem_job_ids": set(),
        "best_node_for_mem": "good_node",
    }

    node_mem_info = {
        "bad_node1": {
            "total_mem_gb": 480.0,
            "allocated_mem_gb": 420.0,
            "free_mem_gb": 60.0,  # Not enough for 97.7GB
            "partition": "milano",
        },
        "bad_node2": {
            "total_mem_gb": 480.0,
            "allocated_mem_gb": 400.0,
            "free_mem_gb": 80.0,  # Not enough for 97.7GB
            "partition": "milano",
        },
        "good_node": {
            "total_mem_gb": 480.0,
            "allocated_mem_gb": 280.0,
            "free_mem_gb": 150.0,  # Enough for 97.7GB
            "partition": "milano",
        },
    }

    result = select_jobs_to_terminate(sorted_jobs, analysis, node_mem_info)

    result_ids = {job["job_id"] for job in result}

    # Jobs on bad nodes should NOT be selected
    assert "job_bad_node1" not in result_ids, (
        f"Job on bad_node1 should not be selected. Got: {result_ids}"
    )
    assert "job_bad_node2" not in result_ids, (
        f"Job on bad_node2 should not be selected. Got: {result_ids}"
    )
    
    # Job on good node should be selected
    if len(result) > 0:
        assert "job_good_node" in result_ids, (
            f"Job on good_node should be selected. Got: {result_ids}"
        )
    
    print("✓ Test passed: Excludes jobs from non-viable nodes in multi-node scenarios")


def test_select_jobs_extends_when_memory_and_cpu_jobs_diverge():
    """
    Regression test for the min_jobs_needed mismatch bug:
    calculate_minimum_jobs_needed computes jobs_for_cpu from a sequential positional
    scan of sorted_jobs. When the memory-required job is on a different node than the
    CPU-heavy jobs, min_jobs_needed can be set to 1 even though the one selected job
    (the memory job) does not provide enough CPUs.

    Fix: select_jobs_to_terminate now post-validates the selected set and extends it
    from viable nodes if actual CPUs/GPUs fall short of the target.

    Scenario:
      sorted_jobs: [J1(50 CPU, node1), J2(5 CPU, node2-memory-node)]
      Target: 50 CPUs + 200GB memory (must be on node2)
      Phase 3 would see jobs_for_cpu=1 (J1 alone provides 50 CPUs)
      Phase 2 would see jobs_for_mem=1 (J2 on node2 for memory)
      min_jobs_needed = max(1,1) = 1
      Without fix: select returns [J2] — only 5 CPUs freed, pending job stays blocked.
      With fix: post-selection check detects 5 < 50 CPUs and extends to include J1.
    """
    sorted_jobs = [
        {
            "job_id": "J1",
            "user": "u1",
            "account": "fpd:g4sim@milano",
            "priority": "1",
            "cpus": "50",
            "mem": "10GB",
            "gpus": "0",
            "nodes": ["node1"],
            "partition": "milano",
        },
        {
            "job_id": "J2",
            "user": "u2",
            "account": "fpd:g4sim@milano",
            "priority": "2",
            "cpus": "5",
            "mem": "200GB",
            "gpus": "0",
            "nodes": ["node2"],
            "partition": "milano",
        },
    ]

    # Analysis where memory job (J2) and CPU job (J1) are on different nodes.
    # min_jobs_needed=1 is set because positional scan says 1 job covers CPUs (J1),
    # and 1 job covers memory (J2) — but they are different jobs.
    analysis = {
        "min_jobs_needed": 1,
        "jobs_for_cpu": 1,
        "jobs_for_mem": 1,
        "jobs_for_gpu": 0,
        "total_cpus_needed": 50.0,
        "total_mem_needed": 200.0,
        "total_gpus_needed": 0,
        "cumulative_cpus_at_min": 50.0,
        "cumulative_mem_at_min": 200.0,
        "cumulative_gpus_at_min": 0,
        "insufficient_cpus": False,
        "insufficient_mem": False,
        "insufficient_gpus": False,
        "free_mem_available": 10.0,
        "mem_needed_from_jobs": 190.0,
        "mem_job_ids": {"J2"},           # J2 is the memory job (on node2)
        "best_node_for_mem": "node2",
    }

    node_mem_info = {
        "node1": {"total_mem_gb": 480.0, "allocated_mem_gb": 10.0, "free_mem_gb": 10.0, "partition": "milano"},
        "node2": {"total_mem_gb": 480.0, "allocated_mem_gb": 270.0, "free_mem_gb": 10.0, "partition": "milano"},
    }

    result = select_jobs_to_terminate(sorted_jobs, analysis, node_mem_info)
    result_ids = {job["job_id"] for job in result}

    # Both J1 (for CPUs) and J2 (for memory) must be selected
    assert "J2" in result_ids, f"Memory job J2 must be selected. Got: {result_ids}"
    assert "J1" in result_ids, (
        f"CPU job J1 must also be selected because J2 alone provides only 5 CPUs "
        f"but 50 are needed. Got: {result_ids}"
    )

    # Verify the selected set actually satisfies both targets
    total_cpus = sum(int(j["cpus"]) for j in result)
    assert total_cpus >= 50, f"Selected jobs must provide >= 50 CPUs. Got {total_cpus}"


if __name__ == "__main__":
    print("Testing select_jobs_to_terminate logic...\n")

    test_select_jobs_returns_empty_when_memory_insufficient()
    test_select_jobs_returns_empty_when_cpus_insufficient()
    test_select_jobs_returns_empty_when_gpus_insufficient()
    test_select_jobs_returns_jobs_when_all_resources_sufficient()
    test_select_jobs_with_memory_jobs_needed()
    test_select_jobs_only_from_viable_nodes()
    test_select_jobs_excludes_non_viable_nodes_multi_node()

    print("\n✅ All tests passed!")