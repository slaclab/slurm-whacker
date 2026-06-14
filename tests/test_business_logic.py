"""
End-to-end business logic tests.

These tests verify that the full pipeline — from a set of pending
blocked jobs + running preemptable jobs — produces the correct
termination decisions.

The Slurm I/O layer (get_account_limits, get_account_usage) is mocked
at the boundary. Everything else runs real: process_account →
calculate_minimum_jobs_needed → select_jobs_to_terminate.

Test naming convention:
    test_<scenario>_terminates_<expectation>
"""
import pytest
from unittest.mock import patch
import kill_preemptable_jobs as kjp
from tests.conftest import node, pending_job, running_job


# ---------------------------------------------------------------------------
# Shared mock builders
# ---------------------------------------------------------------------------

def account_limits(cpus=240, mem_gb=960.0, gpus=0, nodes=0):
    """Build an account_limits dict as returned by get_account_limits()."""
    return {
        "account": "fpd:g4sim",
        "cluster": "milano",
        "grp_tres": f"cpu={cpus},mem={int(mem_gb)}G",
        "grp_nodes": nodes,
        "grp_cpus": cpus,
        "grp_mem_mb": int(mem_gb * 1024),
        "grp_gpus": gpus,
        "max_tres": "",
        "max_nodes": 0,
        "max_cpus": 0,
        "parsed_limits": {
            "nodes": nodes,
            "cpus": cpus,
            "mem_gb": mem_gb,
            "gpus": gpus,
        },
        "grp_mem_gb": mem_gb,
    }


def account_usage(cpus=192, mem_gb=768.0, gpus=0, nodes=4):
    """Build an account_usage dict as returned by get_account_usage()."""
    return {
        "account": "fpd:g4sim@milano",
        "total_jobs": nodes,
        "total_cpus": cpus,
        "total_mem_gb": mem_gb,
        "total_gpus": gpus,
        "total_nodes": nodes,
        "nodes": [f"node{i}" for i in range(nodes)],
        "jobs": [],
    }


def preemptable(job_id, cpus="48", mem="30GB", gpus="0",
                priority="100", partition="milano", nodes=None):
    """Build a preemptable running job dict."""
    return {
        "job_id": job_id,
        "user": "preemptuser",
        "account": "shared:default@milano",
        "qos": "preemptable",
        "cpus": cpus,
        "mem": mem,
        "gpus": gpus,
        "priority": priority,
        "partition": partition,
        "nodelist": nodes[0] if nodes else "node1",
        "nodes": nodes or ["node1"],
        "state": "RUNNING",
    }


# ---------------------------------------------------------------------------
# Scenario 1: Basic CPU-limited account — lowest-priority job is terminated
# ---------------------------------------------------------------------------

class TestCpuLimitedAccount:
    """Account at CPU limit with two preemptable jobs — lowest priority killed first."""

    ACCOUNT = "fpd:g4sim@milano"

    # Account has 240 CPU limit; currently using 192. One pending job needs 96 CPUs.
    # Only 48 free → must kill preemptable jobs.
    # Two preemptable jobs available: priorities 50 (lower) and 200 (higher).
    # Should kill the priority-50 job first; if that frees enough CPUs, stop there.

    PENDING = [
        {**pending_job("PEND-1", cpus="96", mem="10GB", gpus="0"),
         "account": ACCOUNT, "user": "scientist1", "qos": "normal",
         "partition": "milano", "reason": "AssocGrpNodeLimit", "exclusive": False},
    ]

    PREEMPTABLE = [
        preemptable("PREEMPT-LOW",  cpus="96", mem="30GB", priority="50",  nodes=["node1"]),
        preemptable("PREEMPT-HIGH", cpus="48", mem="30GB", priority="200", nodes=["node2"]),
    ]

    NODE_MEM = {
        "node1": node(free=200.0, alloc=280.0, total=480.0),
        "node2": node(free=200.0, alloc=280.0, total=480.0),
    }

    def _run(self, limits=None, usage=None):
        limits = limits or account_limits(cpus=240, mem_gb=960.0)
        usage  = usage  or account_usage(cpus=192, mem_gb=768.0)
        with patch.object(kjp, "get_account_limits", return_value=limits), \
             patch.object(kjp, "get_account_usage",  return_value=usage):
            return kjp.process_account(
                self.ACCOUNT, self.PENDING, self.PREEMPTABLE, self.NODE_MEM
            )

    def test_lower_priority_job_terminated_first(self):
        result = self._run()
        terminated_ids = {j["job_id"] for j in result["jobs_to_terminate"]}
        assert "PREEMPT-LOW" in terminated_ids, \
            "Lowest-priority preemptable job must be selected for termination"

    def test_higher_priority_job_preserved_when_not_needed(self):
        """96 CPUs freed from PREEMPT-LOW is enough for the 96-CPU pending job."""
        result = self._run()
        terminated_ids = {j["job_id"] for j in result["jobs_to_terminate"]}
        assert "PREEMPT-HIGH" not in terminated_ids, \
            "Higher-priority job must be preserved when lower-priority job frees enough CPUs"

    def test_intent_maps_terminated_job_to_pending_job(self):
        result = self._run()
        # Causal mapping: the terminated job should know which pending job caused it
        intent = result["jobs_to_terminate_intent"]
        assert "PREEMPT-LOW" in intent
        pending_ids = [j["job_id"] for j in intent["PREEMPT-LOW"]]
        assert "PEND-1" in pending_ids

    def test_at_limit_flag_set(self):
        # 192 used / 240 limit — not yet at limit but pending job tips it over
        result = self._run()
        # The account is within limits currently; at_limit reflects current usage
        assert result["at_limit"] is False

    def test_account_at_cpu_limit_flagged(self):
        # If current usage == limit, at_limit should be True
        result = self._run(usage=account_usage(cpus=240, mem_gb=768.0))
        assert result["at_limit"] is True
        assert result["limit_type"] == "cpus"


# ---------------------------------------------------------------------------
# Scenario 2: GPU-limited account — only GPU jobs are terminated
# ---------------------------------------------------------------------------

class TestGpuLimitedAccount:
    """Account at GPU limit with mixed preemptable jobs — GPU job killed, CPU-only preserved."""

    ACCOUNT = "atlas:atlas@ampere"

    PENDING = [
        {**pending_job("PEND-GPU", cpus="8", mem="64GB", gpus="2"),
         "account": ACCOUNT, "user": "mluser", "qos": "normal",
         "partition": "ampere", "reason": "AssocGrpNodeLimit", "exclusive": False},
    ]

    PREEMPTABLE = [
        preemptable("PREEMPT-GPU-LOW",  cpus="16", mem="64GB", gpus="2", priority="50",  partition="ampere", nodes=["gpu1"]),
        preemptable("PREEMPT-GPU-HIGH", cpus="16", mem="64GB", gpus="2", priority="500", partition="ampere", nodes=["gpu2"]),
        preemptable("PREEMPT-CPU-ONLY", cpus="48", mem="30GB", gpus="0", priority="10",  partition="ampere", nodes=["gpu3"]),
    ]

    NODE_MEM = {
        "gpu1": node(free=200.0, alloc=280.0, total=480.0),
        "gpu2": node(free=200.0, alloc=280.0, total=480.0),
        "gpu3": node(free=200.0, alloc=280.0, total=480.0),
    }

    def _run(self):
        limits = account_limits(cpus=128, mem_gb=512.0, gpus=4)
        usage  = account_usage(cpus=32,  mem_gb=128.0,  gpus=4, nodes=2)
        with patch.object(kjp, "get_account_limits", return_value=limits), \
             patch.object(kjp, "get_account_usage",  return_value=usage):
            return kjp.process_account(
                self.ACCOUNT, self.PENDING, self.PREEMPTABLE, self.NODE_MEM
            )

    def test_gpu_job_terminated(self):
        result = self._run()
        terminated_ids = {j["job_id"] for j in result["jobs_to_terminate"]}
        assert "PREEMPT-GPU-LOW" in terminated_ids, \
            "Lowest-priority GPU-holding job must be terminated to free GPUs"

    def test_sufficient_gpu_freed_by_one_kill(self):
        """One GPU job frees 2 GPUs — exactly what the pending job needs. Stop there."""
        result = self._run()
        terminated_ids = {j["job_id"] for j in result["jobs_to_terminate"]}
        assert "PREEMPT-GPU-HIGH" not in terminated_ids, \
            "Second GPU job must not be killed when one kill satisfies the requirement"

    def test_no_terminations_when_no_preemptable_jobs(self):
        limits = account_limits(cpus=128, mem_gb=512.0, gpus=4)
        usage  = account_usage(cpus=32, mem_gb=128.0, gpus=4, nodes=2)
        with patch.object(kjp, "get_account_limits", return_value=limits), \
             patch.object(kjp, "get_account_usage",  return_value=usage):
            result = kjp.process_account(self.ACCOUNT, self.PENDING, [], self.NODE_MEM)
        assert result["jobs_to_terminate"] == []


# ---------------------------------------------------------------------------
# Scenario 3: Partition isolation — preemptable jobs on wrong partition not killed
# ---------------------------------------------------------------------------

class TestPartitionIsolation:
    """Pending job on 'milano' must not cause termination of jobs on 'roma'."""

    ACCOUNT = "fpd:g4sim@milano"

    PENDING = [
        {**pending_job("PEND-MILANO", cpus="48", mem="10GB", gpus="0"),
         "account": ACCOUNT, "user": "user1", "qos": "normal",
         "partition": "milano", "reason": "AssocGrpNodeLimit", "exclusive": False},
    ]

    PREEMPTABLE = [
        preemptable("PREEMPT-MILANO", cpus="48", mem="30GB", priority="50",  partition="milano", nodes=["milan1"]),
        preemptable("PREEMPT-ROMA",   cpus="96", mem="60GB", priority="10",  partition="roma",   nodes=["roma1"]),
    ]

    NODE_MEM = {
        "milan1": node(free=100.0, alloc=380.0, total=480.0),
        "roma1":  node(free=100.0, alloc=380.0, total=480.0),
    }

    def _run(self):
        with patch.object(kjp, "get_account_limits", return_value=account_limits(cpus=240)),\
             patch.object(kjp, "get_account_usage",  return_value=account_usage(cpus=200)):
            return kjp.process_account(
                self.ACCOUNT, self.PENDING, self.PREEMPTABLE, self.NODE_MEM
            )

    def test_only_same_partition_job_terminated(self):
        result = self._run()
        terminated_ids = {j["job_id"] for j in result["jobs_to_terminate"]}
        assert "PREEMPT-MILANO" in terminated_ids
        assert "PREEMPT-ROMA" not in terminated_ids, \
            "Jobs on a different partition must never be terminated for milano pending jobs"


# ---------------------------------------------------------------------------
# Scenario 4: Insufficient resources — no pointless kills
# ---------------------------------------------------------------------------

class TestInsufficientResources:
    """When killing all preemptable jobs still won't satisfy requirements, kill nothing."""

    ACCOUNT = "fpd:g4sim@milano"

    # Pending job needs 400GB on a single node, but no node can provide it.
    PENDING = [
        {**pending_job("PEND-HUGE", cpus="16", mem="400GB", gpus="0"),
         "account": ACCOUNT, "user": "biguser", "qos": "normal",
         "partition": "milano", "reason": "AssocGrpNodeLimit", "exclusive": False},
    ]

    # Preemptable jobs are small — killing all only frees 90GB, far less than 400GB needed.
    PREEMPTABLE = [
        preemptable("PREEMPT-A", cpus="16", mem="30GB", priority="50",  nodes=["node1"]),
        preemptable("PREEMPT-B", cpus="16", mem="30GB", priority="100", nodes=["node1"]),
        preemptable("PREEMPT-C", cpus="16", mem="30GB", priority="150", nodes=["node1"]),
    ]

    # node1: 480GB total, 450GB allocated. Even killing all 3 preemptable jobs (90GB)
    # only frees to 360GB free, but pending needs 400GB on this node.
    # non_terminatable = 450 - 90 = 360. fits check: 360 + 400 = 760 > 480. Reject.
    NODE_MEM = {
        "node1": node(free=30.0, alloc=450.0, total=480.0),
    }

    def _run(self):
        with patch.object(kjp, "get_account_limits", return_value=account_limits(cpus=240, mem_gb=960.0)),\
             patch.object(kjp, "get_account_usage",  return_value=account_usage(cpus=192, mem_gb=800.0)):
            return kjp.process_account(
                self.ACCOUNT, self.PENDING, self.PREEMPTABLE, self.NODE_MEM
            )

    def test_no_terminations_when_resources_insufficient(self):
        result = self._run()
        assert result["jobs_to_terminate"] == [], \
            "Must not kill any jobs when doing so cannot satisfy the pending job's requirements"


# ---------------------------------------------------------------------------
# Scenario 5: Priority ordering — lower numeric priority killed before higher
# ---------------------------------------------------------------------------

class TestPriorityOrdering:
    """With three preemptable jobs of different priorities, the lowest is killed first."""

    ACCOUNT = "fpd:g4sim@milano"

    PENDING = [
        {**pending_job("PEND-1", cpus="48", mem="10GB", gpus="0"),
         "account": ACCOUNT, "user": "user1", "qos": "normal",
         "partition": "milano", "reason": "AssocGrpNodeLimit", "exclusive": False},
    ]

    # One kill (48 CPUs) is enough to satisfy the pending job (48 CPUs needed).
    # Priority 10 is lowest — must be killed first.
    PREEMPTABLE = [
        preemptable("PREEMPT-MED",  cpus="48", mem="30GB", priority="500", nodes=["node1"]),
        preemptable("PREEMPT-HIGH", cpus="48", mem="30GB", priority="999", nodes=["node2"]),
        preemptable("PREEMPT-LOW",  cpus="48", mem="30GB", priority="10",  nodes=["node3"]),
    ]

    NODE_MEM = {
        "node1": node(free=100.0, alloc=380.0, total=480.0),
        "node2": node(free=100.0, alloc=380.0, total=480.0),
        "node3": node(free=100.0, alloc=380.0, total=480.0),
    }

    def _run(self):
        with patch.object(kjp, "get_account_limits", return_value=account_limits(cpus=240)),\
             patch.object(kjp, "get_account_usage",  return_value=account_usage(cpus=200)):
            return kjp.process_account(
                self.ACCOUNT, self.PENDING, self.PREEMPTABLE, self.NODE_MEM
            )

    def test_lowest_priority_terminated(self):
        result = self._run()
        terminated_ids = {j["job_id"] for j in result["jobs_to_terminate"]}
        assert "PREEMPT-LOW" in terminated_ids

    def test_exactly_one_job_terminated_when_one_suffices(self):
        result = self._run()
        assert len(result["jobs_to_terminate"]) == 1, \
            "Must kill only the minimum number of jobs needed"

    def test_medium_and_high_priority_preserved(self):
        result = self._run()
        terminated_ids = {j["job_id"] for j in result["jobs_to_terminate"]}
        assert "PREEMPT-MED"  not in terminated_ids
        assert "PREEMPT-HIGH" not in terminated_ids


# ---------------------------------------------------------------------------
# Scenario 6: Default-repo jobs killed before non-default at same priority
# ---------------------------------------------------------------------------

class TestDefaultRepoTiebreak:
    """At equal priority, jobs from 'default' repo accounts are killed before others."""

    ACCOUNT = "fpd:g4sim@milano"

    PENDING = [
        {**pending_job("PEND-1", cpus="48", mem="10GB", gpus="0"),
         "account": ACCOUNT, "user": "user1", "qos": "normal",
         "partition": "milano", "reason": "AssocGrpNodeLimit", "exclusive": False},
    ]

    PREEMPTABLE = [
        {**preemptable("PREEMPT-NONDEFAULT", cpus="48", mem="30GB", priority="100", nodes=["node1"]),
         "account": "fpd:g4sim@milano"},      # non-default repo
        {**preemptable("PREEMPT-DEFAULT",    cpus="48", mem="30GB", priority="100", nodes=["node2"]),
         "account": "fpd:default@milano"},    # default repo — killed first at same priority
    ]

    NODE_MEM = {
        "node1": node(free=100.0, alloc=380.0, total=480.0),
        "node2": node(free=100.0, alloc=380.0, total=480.0),
    }

    def _run(self):
        with patch.object(kjp, "get_account_limits", return_value=account_limits(cpus=240)),\
             patch.object(kjp, "get_account_usage",  return_value=account_usage(cpus=200)):
            return kjp.process_account(
                self.ACCOUNT, self.PENDING, self.PREEMPTABLE, self.NODE_MEM
            )

    def test_default_repo_job_terminated_over_non_default_at_same_priority(self):
        result = self._run()
        terminated_ids = {j["job_id"] for j in result["jobs_to_terminate"]}
        assert "PREEMPT-DEFAULT" in terminated_ids, \
            "Default-repo job must be killed before non-default at equal priority"
        assert "PREEMPT-NONDEFAULT" not in terminated_ids, \
            "Non-default-repo job must be preserved when default-repo kill is sufficient"


# ---------------------------------------------------------------------------
# Scenario 7: Facility pause — no terminations when facility is paused
# ---------------------------------------------------------------------------

class TestFacilityPause:
    """When a facility is paused (GrpNodes=0 on parent), no jobs should be terminated."""

    ACCOUNT = "fpd:g4sim@milano"

    PENDING = [
        {**pending_job("PEND-1", cpus="48", mem="10GB", gpus="0"),
         "account": ACCOUNT, "user": "user1", "qos": "normal",
         "partition": "milano", "reason": "AssocGrpNodeLimit", "exclusive": False},
    ]

    PREEMPTABLE = [
        preemptable("PREEMPT-A", cpus="48", mem="30GB", priority="50", nodes=["node1"]),
    ]

    NODE_MEM = {"node1": node(free=100.0, alloc=380.0, total=480.0)}

    def test_paused_facility_skipped(self):
        with patch.object(kjp, "is_facility_paused",     return_value=(True, "Facility 'fpd' is paused")),\
             patch.object(kjp, "check_account_capacity", return_value={"has_capacity": True}),\
             patch.object(kjp, "get_account_limits",     return_value=account_limits(cpus=240)),\
             patch.object(kjp, "get_account_usage",      return_value=account_usage(cpus=200)):
            jobs, cache = kjp.filter_pending_jobs_by_account_capacity(
                {self.ACCOUNT: self.PENDING}
            )
        # Paused facility: no accounts pass through to actionable
        assert jobs == {}, \
            "Paused facilities must produce no actionable pending jobs"


# ---------------------------------------------------------------------------
# Scenario 8: Multiple pending jobs — minimum kills to satisfy all
# ---------------------------------------------------------------------------

class TestMultiplePendingJobs:
    """With a job array of 3 tasks (each 32 CPUs), the minimum preemptable kills
    to free 96 CPUs total are selected."""

    ACCOUNT = "fpd:g4sim@milano"

    # Job array: 3 tasks × 32 CPUs = 96 CPUs total required
    PENDING = [
        {**pending_job("PEND_[1-3]", cpus="32", mem="10GB", gpus="0"),
         "account": ACCOUNT, "user": "user1", "qos": "normal",
         "partition": "milano", "reason": "AssocGrpNodeLimit", "exclusive": False},
    ]

    # Two preemptable jobs, each with 48 CPUs. Killing one (48 CPUs) is not enough (need 96).
    # Must kill both (48+48=96).
    PREEMPTABLE = [
        preemptable("PREEMPT-1", cpus="48", mem="20GB", priority="50",  nodes=["node1"]),
        preemptable("PREEMPT-2", cpus="48", mem="20GB", priority="100", nodes=["node2"]),
    ]

    NODE_MEM = {
        "node1": node(free=100.0, alloc=380.0, total=480.0),
        "node2": node(free=100.0, alloc=380.0, total=480.0),
    }

    def _run(self):
        with patch.object(kjp, "get_account_limits", return_value=account_limits(cpus=240)),\
             patch.object(kjp, "get_account_usage",  return_value=account_usage(cpus=200)):
            return kjp.process_account(
                self.ACCOUNT, self.PENDING, self.PREEMPTABLE, self.NODE_MEM
            )

    def test_both_jobs_terminated_to_satisfy_array(self):
        result = self._run()
        terminated_ids = {j["job_id"] for j in result["jobs_to_terminate"]}
        assert terminated_ids == {"PREEMPT-1", "PREEMPT-2"}, \
            "Both preemptable jobs must be killed to free enough CPUs for the array"

    def test_lower_priority_killed_first_in_selection_order(self):
        result = self._run()
        assert result["jobs_to_terminate"][0]["job_id"] == "PREEMPT-1", \
            "Lower priority job must appear first in the termination list"
