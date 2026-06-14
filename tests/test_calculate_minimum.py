"""Tests for calculate_minimum_jobs_needed — all major branches.

Input contract: job dicts must use STRING TRES values (e.g. "48", "30GB", "2")
because the function calls parse_tres_value() internally, which expects strings.
"""
import pytest
import kill_preemptable_jobs as kjp
from tests.conftest import node, pending_job, running_job


# ---------------------------------------------------------------------------
# Branch 1: Memory already satisfied (free mem >= pending job's requirement)
# ---------------------------------------------------------------------------

def test_memory_already_satisfied():
    """When free memory on a node already covers the pending job, no memory jobs needed."""
    pending = [pending_job("100", cpus="48", mem="30GB", gpus="0")]
    terminatable = [running_job("200", cpus="48", mem="30GB", nodes=["node1"])]
    node_mem = {"node1": node(free=100.0, alloc=380.0, total=480.0)}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    assert result["insufficient_mem"] is False
    assert result["jobs_for_mem"] == 0       # memory was pre-satisfied
    assert result["min_jobs_needed"] == 1    # 1 job needed for CPU
    assert result["best_node_for_mem"] == "node1"


# ---------------------------------------------------------------------------
# Branch 2: Memory needs killing — must free jobs on best node
# ---------------------------------------------------------------------------

def test_memory_needs_killing():
    """When free memory is insufficient, must kill jobs on best node to free enough."""
    pending = [pending_job("100", cpus="16", mem="150GB", gpus="0")]
    # Two jobs on node1, each 60GB. free=50, need 150. Kill both: 50+120=170 >= 150.
    # non_terminatable = 310 - 120 = 190. fits: 190+150=340 <= 480.
    terminatable = [
        running_job("200", cpus="16", mem="60GB", priority="1", nodes=["node1"]),
        running_job("201", cpus="16", mem="60GB", priority="2", nodes=["node1"]),
    ]
    node_mem = {"node1": node(free=50.0, alloc=310.0, total=480.0)}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    assert result["insufficient_mem"] is False
    assert result["best_node_for_mem"] == "node1"
    assert result["mem_job_ids"] == {"200", "201"}
    assert result["jobs_for_mem"] == 2


# ---------------------------------------------------------------------------
# Branch 3: Node too small — insufficient_mem=True
# ---------------------------------------------------------------------------

def test_node_too_small_insufficient_mem():
    """When no single node can provide enough memory, insufficient_mem is True."""
    pending = [pending_job("100", cpus="16", mem="400GB", gpus="0")]
    terminatable = [running_job("200", cpus="16", mem="30GB", nodes=["node1"])]
    # free=50 + preemptable=30 = 80 < 400
    node_mem = {"node1": node(free=50.0, alloc=430.0, total=480.0)}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    assert result["insufficient_mem"] is True
    assert result["best_node_for_mem"] is None


# ---------------------------------------------------------------------------
# Branch 4: CPU bottleneck only (no memory constraint)
# ---------------------------------------------------------------------------

def test_cpu_bottleneck_only():
    """When pending job needs 0 memory, only CPU drives min_jobs_needed."""
    pending = [pending_job("100", cpus="96", mem="0", gpus="0")]
    terminatable = [
        running_job("200", cpus="48", mem="30GB", priority="1", nodes=["node1"]),
        running_job("201", cpus="48", mem="30GB", priority="2", nodes=["node1"]),
    ]
    node_mem = {"node1": node(free=100.0, alloc=380.0, total=480.0)}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    assert result["jobs_for_mem"] == 0       # no memory requirement
    assert result["jobs_for_cpu"] == 2       # need both jobs for 96 CPUs
    assert result["min_jobs_needed"] == 2
    assert result["insufficient_cpus"] is False


# ---------------------------------------------------------------------------
# Branch 5: GPU bottleneck only
# ---------------------------------------------------------------------------

def test_gpu_bottleneck_only():
    """When GPUs are the binding constraint, min_jobs_needed is driven by GPU count."""
    pending = [pending_job("100", cpus="4", mem="10GB", gpus="4")]
    terminatable = [
        running_job("200", cpus="16", mem="20GB", gpus="1", priority="1", nodes=["gpu1"]),
        running_job("201", cpus="16", mem="20GB", gpus="1", priority="2", nodes=["gpu1"]),
        running_job("202", cpus="16", mem="20GB", gpus="1", priority="3", nodes=["gpu1"]),
        running_job("203", cpus="16", mem="20GB", gpus="1", priority="4", nodes=["gpu1"]),
    ]
    node_mem = {"gpu1": node(free=200.0, alloc=280.0, total=480.0)}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    assert result["jobs_for_gpu"] == 4       # need 4 jobs for 4 GPUs
    assert result["min_jobs_needed"] == 4    # GPU is binding
    assert result["insufficient_gpus"] is False


# ---------------------------------------------------------------------------
# Branch 6: Memory jobs alone satisfy CPU+GPU — shortcut branch
# ---------------------------------------------------------------------------

def test_memory_jobs_alone_satisfy_all():
    """When memory-required jobs also provide enough CPU+GPU, no extra jobs needed."""
    pending = [pending_job("100", cpus="32", mem="200GB", gpus="0")]
    # Two jobs on node1, each 80GB. free=50, need 200. Kill both: 50+160=210>=200.
    # non_terminatable = 270-160=110. fits: 110+200=310<=480.
    # Memory jobs provide 48+48=96 CPUs >= 32 needed → shortcut triggers.
    terminatable = [
        running_job("200", cpus="48", mem="80GB", priority="1", nodes=["node1"]),
        running_job("201", cpus="48", mem="80GB", priority="2", nodes=["node1"]),
    ]
    node_mem = {"node1": node(free=50.0, alloc=270.0, total=480.0)}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    assert result["jobs_for_mem"] == 2
    assert result["min_jobs_needed"] == 2    # memory jobs alone cover everything
    assert result["insufficient_mem"] is False


# ---------------------------------------------------------------------------
# Branch 7: Job array multiplies CPU/GPU but memory uses max (per-node constraint)
# ---------------------------------------------------------------------------

def test_job_array_multiplies_resources():
    """Arrays multiply CPU/GPU totals but memory uses max (single-node constraint)."""
    # Array of 5 tasks, each needing 8 CPUs and 30GB memory
    pending = [pending_job("100_[1-5]", cpus="8", mem="30GB", gpus="0")]
    terminatable = [
        running_job("200", cpus="48", mem="30GB", priority="2", nodes=["node1"]),
    ]
    node_mem = {"node1": node(free=100.0, alloc=380.0, total=480.0)}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    # target_cpus_needed = 8 * 5 = 40 (summed across array tasks)
    assert result["total_cpus_needed"] == 40.0
    # target_mem_needed = max(30GB) = 30 (NOT multiplied — single node constraint)
    assert result["total_mem_needed"] == 30.0
    # 48 CPUs from 1 job >= 40 needed
    assert result["min_jobs_needed"] == 1
    assert result["insufficient_cpus"] is False


# ---------------------------------------------------------------------------
# Branch 8: No terminatable jobs — all requirements unmet
# ---------------------------------------------------------------------------

def test_no_terminatable_jobs():
    """With no terminatable jobs and insufficient free resources, all flags are True."""
    pending = [pending_job("100", cpus="48", mem="30GB", gpus="1")]
    terminatable = []
    node_mem = {"node1": node(free=10.0, alloc=470.0, total=480.0)}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    assert result["min_jobs_needed"] == 0    # len([]) = 0
    assert result["insufficient_cpus"] is True
    assert result["insufficient_gpus"] is True
    # best_node_mem_freed=0 + max_free=10 = 10 < 30 → insufficient
    assert result["insufficient_mem"] is True


# ---------------------------------------------------------------------------
# Branch 9a: Empty node_mem_info with memory target — memory IS insufficient
# ---------------------------------------------------------------------------

def test_empty_node_mem_info_with_mem_target():
    """Empty node_mem_info + memory requirement → insufficient_mem=True.

    The PRD originally said 'memory treated as satisfied' — this is WRONG.
    With node_mem_info={}, max_free_mem=0.0. If target_mem > 0 then
    memory_already_satisfied = (0.0 >= target_mem) = False → insufficient.
    """
    pending = [pending_job("100", cpus="48", mem="30GB", gpus="0")]
    terminatable = [running_job("200", cpus="48", mem="30GB", nodes=["node1"])]
    node_mem = {}  # no memory info available

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    assert result["insufficient_mem"] is True
    assert result["best_node_for_mem"] is None


# ---------------------------------------------------------------------------
# Branch 9b: Empty node_mem_info with ZERO memory target — memory is satisfied
# ---------------------------------------------------------------------------

def test_empty_node_mem_info_zero_mem_target():
    """Empty node_mem_info + zero memory requirement → memory is trivially satisfied."""
    pending = [pending_job("100", cpus="48", mem="0", gpus="0")]
    terminatable = [running_job("200", cpus="48", mem="0", nodes=["node1"])]
    node_mem = {}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    # target_mem_needed=0 → memory_already_satisfied=True (the else branch)
    assert result["insufficient_mem"] is False
    assert result["jobs_for_mem"] == 0
    assert result["min_jobs_needed"] == 1    # CPU drives it


# ---------------------------------------------------------------------------
# jobs_by_node passthrough (#011)
# ---------------------------------------------------------------------------

def test_calculate_minimum_returns_jobs_by_node():
    """Return dict must contain jobs_by_node — a plain dict keyed by node name."""
    terminatable = [
        running_job("200", cpus="48", mem="30GB", nodes=["node1"]),
        running_job("201", cpus="48", mem="30GB", nodes=["node2"]),
    ]
    pending = [pending_job("100", cpus="48", mem="30GB")]
    node_mem = {"node1": node(), "node2": node()}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    assert "jobs_by_node" in result
    jbn = result["jobs_by_node"]
    assert type(jbn) is dict           # plain dict, not defaultdict
    assert "node1" in jbn
    assert "node2" in jbn
    assert jbn["node1"][0]["job_id"] == "200"
    assert jbn["node2"][0]["job_id"] == "201"


def test_calculate_minimum_jobs_by_node_multi_node_job():
    """A job spanning multiple nodes appears under both node keys."""
    terminatable = [running_job("200", cpus="48", mem="30GB", nodes=["node1", "node2"])]
    pending = [pending_job("100", cpus="48", mem="30GB")]
    node_mem = {"node1": node(), "node2": node()}

    result = kjp.calculate_minimum_jobs_needed(pending, terminatable, node_mem)

    jbn = result["jobs_by_node"]
    assert "200" in {j["job_id"] for j in jbn.get("node1", [])}
    assert "200" in {j["job_id"] for j in jbn.get("node2", [])}


def test_calculate_minimum_jobs_by_node_empty_terminatable():
    """Empty terminatable_jobs → jobs_by_node is {} (present, not absent)."""
    pending = [pending_job("100", cpus="48", mem="30GB")]
    result = kjp.calculate_minimum_jobs_needed(pending, [], {})

    assert "jobs_by_node" in result
    assert result["jobs_by_node"] == {}
