"""Tests for jobs_by_node passthrough from calculate_minimum to select (#011).

Verifies that select_jobs_to_terminate uses the pre-built jobs_by_node dict
from the analysis result rather than rebuilding it, and falls back correctly
when the dict is absent.
"""
import pytest
from kill_preemptable_jobs import select_jobs_to_terminate
from tests.conftest import node


def _job(job_id, priority="1", cpus="48", mem="30GB", gpus="0",
         account="shared:default@milano", nodes=None):
    return {
        "job_id": job_id, "user": "u1", "account": account,
        "qos": "preemptable", "nodelist": nodes[0] if nodes else "node1",
        "priority": priority, "state": "RUNNING",
        "nodes": nodes or ["node1"], "cpus": cpus, "mem": mem, "gpus": gpus,
        "partition": "milano",
    }


def _base_analysis(**overrides):
    """Minimal analysis dict for the else-branch (memory already satisfied)."""
    base = {
        "min_jobs_needed": 1,
        "jobs_for_cpu": 1,
        "jobs_for_mem": 0,
        "jobs_for_gpu": 0,
        "total_cpus_needed": 48.0,
        "total_mem_needed": 0.0,
        "total_gpus_needed": 0,
        "cumulative_cpus_at_min": 48.0,
        "cumulative_mem_at_min": 0.0,
        "cumulative_gpus_at_min": 0,
        "insufficient_cpus": False,
        "insufficient_mem": False,
        "insufficient_gpus": False,
        "free_mem_available": 200.0,
        "mem_needed_from_jobs": 0.0,
        "mem_job_ids": set(),
        "best_node_for_mem": "node1",
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Test 4 — cache path taken when jobs_by_node is present
# ---------------------------------------------------------------------------

def test_select_uses_cached_jobs_by_node():
    """When analysis contains jobs_by_node, select uses it instead of rebuilding.

    Proof: inject a jobs_by_node that points to job_B on nodeX, but sorted_jobs
    only contains job_A on nodeX. If the function rebuilds from sorted_jobs it
    finds job_A; if it uses the cache it finds job_B.
    """
    job_a = _job("job_A", priority="1", cpus="48", nodes=["nodeX"])
    job_b = _job("job_B", priority="1", cpus="48", nodes=["nodeX"])

    node_mem_info = {"nodeX": node(free=200.0, alloc=280.0, total=480.0)}

    # Inject a jobs_by_node that points to job_B — not derivable from sorted_jobs
    analysis = _base_analysis(
        jobs_by_node={"nodeX": [job_b]},
        best_node_for_mem="nodeX",
    )

    result = select_jobs_to_terminate([job_a], analysis, node_mem_info)

    result_ids = {j["job_id"] for j in result}
    assert "job_B" in result_ids, "Should use cached jobs_by_node containing job_B"
    assert "job_A" not in result_ids, "Should NOT rebuild from sorted_jobs"


# ---------------------------------------------------------------------------
# Test 5 — fallback when jobs_by_node absent
# ---------------------------------------------------------------------------

def test_select_falls_back_when_jobs_by_node_absent():
    """Without jobs_by_node in analysis, select rebuilds from sorted_jobs."""
    job = _job("100", priority="1", cpus="48", nodes=["node1"])
    node_mem_info = {"node1": node(free=200.0, alloc=280.0, total=480.0)}

    # analysis has no jobs_by_node key
    analysis = _base_analysis()

    result = select_jobs_to_terminate([job], analysis, node_mem_info)
    assert len(result) == 1
    assert result[0]["job_id"] == "100"


# ---------------------------------------------------------------------------
# Test 6 — explicit None value triggers fallback
# ---------------------------------------------------------------------------

def test_select_falls_back_when_jobs_by_node_is_none():
    """Explicit None value for jobs_by_node triggers fallback without error."""
    job = _job("100", priority="1", cpus="48", nodes=["node1"])
    node_mem_info = {"node1": node(free=200.0, alloc=280.0, total=480.0)}

    analysis = _base_analysis(jobs_by_node=None)

    result = select_jobs_to_terminate([job], analysis, node_mem_info)
    assert len(result) == 1
    assert result[0]["job_id"] == "100"


# ---------------------------------------------------------------------------
# Test 7 — round-trip: cached and fallback paths produce identical selections
# ---------------------------------------------------------------------------

def test_round_trip_calculate_to_select_same_result():
    """Passing calculate's output directly to select gives the same result as
    using an analysis dict without jobs_by_node (fallback path)."""
    from kill_preemptable_jobs import calculate_minimum_jobs_needed
    from tests.conftest import pending_job, running_job

    terminatable = [
        running_job("200", cpus="48", mem="30GB", nodes=["node1"]),
        running_job("201", cpus="16", mem="8GB", nodes=["node1"]),
    ]
    pending = [pending_job("100", cpus="64", mem="0")]
    node_mem_info = {"node1": node(free=200.0, alloc=280.0, total=480.0)}

    # Calculate returns jobs_by_node in the analysis dict
    analysis_with_jbn = calculate_minimum_jobs_needed(pending, terminatable, node_mem_info)

    # Strip jobs_by_node to force the fallback path
    analysis_without_jbn = {k: v for k, v in analysis_with_jbn.items() if k != "jobs_by_node"}

    result_cached = select_jobs_to_terminate(terminatable, analysis_with_jbn, node_mem_info)
    result_fallback = select_jobs_to_terminate(terminatable, analysis_without_jbn, node_mem_info)

    assert {j["job_id"] for j in result_cached} == {j["job_id"] for j in result_fallback}


# ---------------------------------------------------------------------------
# Test 8 — viable_nodes filter applied to cached dict (engineering review fix)
# ---------------------------------------------------------------------------

def test_select_filters_cached_jobs_by_node_by_viable_nodes():
    """The cached jobs_by_node (all nodes) must be filtered by viable_nodes.

    Without the filter a node with insufficient memory could be chosen for
    CPU/GPU optimisation — incorrect behaviour per the selection semantics.
    """
    job_good = _job("good", priority="1", cpus="48", nodes=["node_viable"])
    job_bad  = _job("bad",  priority="1", cpus="48", nodes=["node_not_viable"])

    # node_viable has enough free memory; node_not_viable does not
    node_mem_info = {
        "node_viable":     node(free=200.0, alloc=280.0, total=480.0),
        "node_not_viable": node(free=5.0,   alloc=475.0, total=480.0),
    }

    analysis = _base_analysis(
        total_mem_needed=100.0,   # pending job needs 100GB
        best_node_for_mem="node_viable",
        # cached dict contains BOTH nodes (unfiltered, as calculate would build)
        jobs_by_node={
            "node_viable":     [job_good],
            "node_not_viable": [job_bad],
        },
    )

    result = select_jobs_to_terminate([job_good, job_bad], analysis, node_mem_info)
    result_ids = {j["job_id"] for j in result}

    assert "bad" not in result_ids, (
        "Job on non-viable node must not be selected even if it's in the cached dict"
    )
