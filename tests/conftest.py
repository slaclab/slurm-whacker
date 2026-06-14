import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest
import kill_preemptable_jobs as kjp
import logging_utils
import slurm.nodes as slurm_nodes
from loguru import logger


@pytest.fixture(autouse=True)
def reset_global_state():
    """Reset module-level mutable state before and after each test."""
    logging_utils.VERBOSITY = 0
    kjp.VERBOSITY = 0  # kept for backwards compat with tests that import kjp.VERBOSITY
    slurm_nodes._nodelist_cache.clear()
    kjp._nodelist_cache.clear()  # same object, but clear both refs to be explicit
    logger.disable("kill_preemptable_jobs")
    yield
    logging_utils.VERBOSITY = 0
    kjp.VERBOSITY = 0
    slurm_nodes._nodelist_cache.clear()
    kjp._nodelist_cache.clear()
    logger.enable("kill_preemptable_jobs")


def node(free=100.0, alloc=380.0, total=480.0, partition="milano"):
    """Build a node_mem_info entry dict."""
    return {
        "free_mem_gb": free,
        "allocated_mem_gb": alloc,
        "total_mem_gb": total,
        "partition": partition,
    }


def pending_job(job_id="100", cpus="48", mem="30GB", gpus="0"):
    """Build a minimal pending job dict with string TRES values."""
    return {"job_id": job_id, "cpus": cpus, "mem": mem, "gpus": gpus}


def running_job(job_id="200", cpus="48", mem="30GB", gpus="0",
                account="shared:default@milano", priority="2", nodes=None):
    """Build a minimal running/terminatable job dict with string TRES values."""
    return {
        "job_id": job_id,
        "cpus": cpus,
        "mem": mem,
        "gpus": gpus,
        "account": account,
        "priority": priority,
        "nodes": nodes or ["node1"],
    }
