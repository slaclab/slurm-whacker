"""
Tests for high-risk functions with no prior coverage:
  - check_account_capacity
  - is_facility_paused
  - get_nodes_with_only_preemptable_jobs
  - process_exclusive_pending_jobs
  - execute_account_terminations
  - kill_job
"""
import subprocess
import pytest
import kill_preemptable_jobs as kjp


# ---------------------------------------------------------------------------
# Helpers shared across test classes
# ---------------------------------------------------------------------------

def make_limits(cpus=240, mem_gb=960.0, gpus=0, nodes=0):
    return {
        "parsed_limits": {"nodes": nodes, "cpus": cpus, "mem_gb": mem_gb, "gpus": gpus},
        "grp_nodes": nodes,
        "grp_mem_gb": mem_gb,
        "grp_gpus": gpus,
    }


def make_usage(cpus=192, mem_gb=768.0, gpus=0, nodes=4):
    return {
        "total_cpus": cpus,
        "total_mem_gb": mem_gb,
        "total_gpus": gpus,
        "total_nodes": nodes,
    }


def make_pending(job_id="100", cpus="48", mem="30GB", gpus="0"):
    return {"job_id": job_id, "cpus": cpus, "mem": mem, "gpus": gpus}


def make_preemptable_job(job_id="200", priority="100", nodes=None):
    return {
        "job_id": job_id,
        "user": "u1",
        "account": "shared:default@milano",
        "qos": "preemptable",
        "nodelist": nodes[0] if nodes else "node1",
        "priority": priority,
        "state": "RUNNING",
        "nodes": nodes or ["node1"],
        "cpus": "4",
        "mem": "8.0GB",
        "gpus": "0",
        "partition": "milano",
    }


def make_account_result(account="fpd:g4sim@milano", jobs_to_terminate=None, intent=None):
    return {
        "account": account,
        "jobs_to_terminate": jobs_to_terminate or [],
        "jobs_to_terminate_intent": intent or {},
    }


# ---------------------------------------------------------------------------
# check_account_capacity
# ---------------------------------------------------------------------------

class TestCheckAccountCapacity:
    def test_has_capacity_when_within_limits(self, mocker):
        mocker.patch("slurm.accounts.get_account_limits", return_value=make_limits(cpus=240))
        mocker.patch("slurm.accounts.get_account_usage", return_value=make_usage(cpus=192))
        result = kjp.check_account_capacity("fpd:g4sim@milano", make_pending(cpus="48"))
        assert result["has_capacity"] is True
        assert result["blocking_resources"] == []

    def test_no_capacity_when_cpu_limit_exceeded(self, mocker):
        mocker.patch("slurm.accounts.get_account_limits", return_value=make_limits(cpus=240))
        # 200 used + 48 requested = 248 > 240
        mocker.patch("slurm.accounts.get_account_usage", return_value=make_usage(cpus=200))
        result = kjp.check_account_capacity("fpd:g4sim@milano", make_pending(cpus="48"))
        assert result["has_capacity"] is False
        assert "cpus" in result["blocking_resources"]

    def test_no_capacity_when_gpu_limit_exceeded(self, mocker):
        mocker.patch("slurm.accounts.get_account_limits", return_value=make_limits(gpus=8))
        # 6 used + 4 requested = 10 > 8
        mocker.patch("slurm.accounts.get_account_usage", return_value=make_usage(gpus=6))
        result = kjp.check_account_capacity("fpd:g4sim@ampere", make_pending(gpus="4"))
        assert result["has_capacity"] is False
        assert "gpus" in result["blocking_resources"]

    def test_no_capacity_when_mem_limit_exceeded(self, mocker):
        mocker.patch("slurm.accounts.get_account_limits", return_value=make_limits(mem_gb=960.0))
        # 900 used + 100 requested = 1000 > 960
        mocker.patch("slurm.accounts.get_account_usage", return_value=make_usage(mem_gb=900.0))
        result = kjp.check_account_capacity("fpd:g4sim@milano", make_pending(mem="100GB"))
        assert result["has_capacity"] is False
        assert "memory" in result["blocking_resources"]

    def test_has_capacity_when_no_limits_found(self, mocker):
        mocker.patch("slurm.accounts.get_account_limits", return_value=None)
        result = kjp.check_account_capacity("fpd:g4sim@milano", make_pending())
        assert result["has_capacity"] is True
        assert result["limits"] is None

    def test_has_capacity_when_no_running_jobs(self, mocker):
        mocker.patch("slurm.accounts.get_account_limits", return_value=make_limits(cpus=240))
        mocker.patch("slurm.accounts.get_account_usage", return_value=None)
        result = kjp.check_account_capacity("fpd:g4sim@milano", make_pending(cpus="48"))
        assert result["has_capacity"] is True

    def test_multiple_blocking_resources(self, mocker):
        mocker.patch("slurm.accounts.get_account_limits",
                     return_value=make_limits(cpus=240, mem_gb=960.0, gpus=8))
        mocker.patch("slurm.accounts.get_account_usage",
                     return_value=make_usage(cpus=200, mem_gb=900.0, gpus=6))
        # 48 cpus + 200 over limit; 100GB + 900 over; 4 gpus + 6 over
        result = kjp.check_account_capacity(
            "fpd:g4sim@ampere",
            make_pending(cpus="48", mem="100GB", gpus="4"),
        )
        assert result["has_capacity"] is False
        assert set(result["blocking_resources"]) == {"cpus", "memory", "gpus"}


# ---------------------------------------------------------------------------
# is_facility_paused
# ---------------------------------------------------------------------------

class TestIsFacilityPaused:
    def test_paused_when_grp_nodes_explicitly_zero(self, mocker):
        limits = make_limits()
        limits["grp_nodes"] = 0  # explicit zero → facility paused
        mocker.patch("slurm.accounts.get_account_limits", return_value=limits)
        paused, reason = kjp.is_facility_paused("fpd:g4sim@milano")
        assert paused is True
        assert reason is not None
        assert "fpd" in reason

    def test_not_paused_when_grp_nodes_nonzero(self, mocker):
        limits = make_limits()
        limits["grp_nodes"] = 100
        mocker.patch("slurm.accounts.get_account_limits", return_value=limits)
        paused, reason = kjp.is_facility_paused("fpd:g4sim@milano")
        assert paused is False
        assert reason is None

    def test_not_paused_when_grp_nodes_not_configured(self, mocker):
        # None means sacctmgr returned an empty field (not configured) — must NOT be
        # treated as paused. Previously a bug: empty field → 0 → falsely paused.
        limits = make_limits()
        limits["grp_nodes"] = None
        mocker.patch("slurm.accounts.get_account_limits", return_value=limits)
        paused, reason = kjp.is_facility_paused("fpd:g4sim@milano")
        assert paused is False
        assert reason is None

    def test_not_paused_when_parent_account_missing(self, mocker):
        mocker.patch("slurm.accounts.get_account_limits", return_value=None)
        paused, reason = kjp.is_facility_paused("fpd:g4sim@milano")
        assert paused is False
        assert reason is None


# ---------------------------------------------------------------------------
# get_nodes_with_only_preemptable_jobs
# ---------------------------------------------------------------------------

class TestGetNodesWithOnlyPreemptableJobs:
    def _squeue_line(self, job_id, qos, nodelist, cpus="4", mem="8G", tres_per_node="N/A", partition="milano"):
        return f"{job_id}|u1|acct|{qos}|{nodelist}|100|RUNNING|{cpus}|{mem}|{tres_per_node}|{partition}"

    def test_returns_node_with_only_preemptable_jobs(self, mocker):
        output = self._squeue_line("200", "preemptable", "node1")
        mocker.patch("slurm.jobs.run_command", return_value=output)
        mocker.patch("slurm.jobs.expand_nodelist", side_effect=lambda n: [n])
        result = kjp.get_nodes_with_only_preemptable_jobs("milano")
        assert "node1" in result
        assert result["node1"][0]["job_id"] == "200"

    def test_excludes_node_with_non_preemptable_job(self, mocker):
        lines = "\n".join([
            self._squeue_line("200", "preemptable", "node1"),
            self._squeue_line("201", "normal", "node1"),
        ])
        mocker.patch("slurm.jobs.run_command", return_value=lines)
        mocker.patch("slurm.jobs.expand_nodelist", side_effect=lambda n: [n])
        result = kjp.get_nodes_with_only_preemptable_jobs("milano")
        assert "node1" not in result

    def test_returns_empty_when_no_output(self, mocker):
        mocker.patch("slurm.jobs.run_command", return_value="")
        result = kjp.get_nodes_with_only_preemptable_jobs("milano")
        assert result == {}

    def test_two_nodes_one_clean(self, mocker):
        lines = "\n".join([
            self._squeue_line("200", "preemptable", "node1"),
            self._squeue_line("201", "preemptable", "node2"),
            self._squeue_line("202", "normal", "node2"),
        ])
        mocker.patch("slurm.jobs.run_command", return_value=lines)
        mocker.patch("slurm.jobs.expand_nodelist", side_effect=lambda n: [n])
        result = kjp.get_nodes_with_only_preemptable_jobs("milano")
        assert "node1" in result
        assert "node2" not in result


# ---------------------------------------------------------------------------
# process_exclusive_pending_jobs
# ---------------------------------------------------------------------------

class TestProcessExclusivePendingJobs:
    def test_returns_empty_for_empty_input(self):
        jobs, intent = kjp.process_exclusive_pending_jobs({}, {})
        assert jobs == {}
        assert intent == {}

    def test_selects_node_and_returns_jobs_to_terminate(self, mocker):
        preemptable = [make_preemptable_job("200", nodes=["node1"]),
                       make_preemptable_job("201", nodes=["node1"])]
        mocker.patch(
            "kill_preemptable_jobs.get_nodes_with_only_preemptable_jobs",
            return_value={"node1": preemptable},
        )
        pending = {"fpd:g4sim@milano": [{"job_id": "999", "partition": "milano"}]}
        jobs, intent = kjp.process_exclusive_pending_jobs(pending, {})
        assert "fpd:g4sim@milano" in jobs
        assert len(jobs["fpd:g4sim@milano"]) == 2
        # intent should map each killed job back to the pending job
        assert "200" in intent and intent["200"][0]["job_id"] == "999"

    def test_no_terminations_when_no_preemptable_nodes(self, mocker):
        mocker.patch(
            "kill_preemptable_jobs.get_nodes_with_only_preemptable_jobs",
            return_value={},
        )
        pending = {"fpd:g4sim@milano": [{"job_id": "999", "partition": "milano"}]}
        jobs, intent = kjp.process_exclusive_pending_jobs(pending, {})
        assert jobs == {} or all(len(v) == 0 for v in jobs.values())

    def test_prefers_node_with_fewer_jobs(self, mocker):
        # node1 has 1 job, node2 has 2 — should pick node1
        node1_jobs = [make_preemptable_job("200", nodes=["node1"])]
        node2_jobs = [make_preemptable_job("201", nodes=["node2"]),
                      make_preemptable_job("202", nodes=["node2"])]
        mocker.patch(
            "kill_preemptable_jobs.get_nodes_with_only_preemptable_jobs",
            return_value={"node1": node1_jobs, "node2": node2_jobs},
        )
        pending = {"fpd:g4sim@milano": [{"job_id": "999", "partition": "milano"}]}
        jobs, _ = kjp.process_exclusive_pending_jobs(pending, {})
        terminated_ids = {j["job_id"] for j in jobs.get("fpd:g4sim@milano", [])}
        assert "200" in terminated_ids
        assert "201" not in terminated_ids
        assert "202" not in terminated_ids

    def test_deduplicates_jobs_across_multiple_pending(self, mocker):
        preemptable = [make_preemptable_job("200", nodes=["node1"])]
        mocker.patch(
            "kill_preemptable_jobs.get_nodes_with_only_preemptable_jobs",
            return_value={"node1": preemptable},
        )
        # Two pending exclusive jobs in the same account, same partition
        pending = {"fpd:g4sim@milano": [
            {"job_id": "999", "partition": "milano"},
            {"job_id": "998", "partition": "milano"},
        ]}
        jobs, _ = kjp.process_exclusive_pending_jobs(pending, {})
        # job 200 should appear only once
        job_ids = [j["job_id"] for j in jobs.get("fpd:g4sim@milano", [])]
        assert job_ids.count("200") == 1


# ---------------------------------------------------------------------------
# execute_account_terminations
# ---------------------------------------------------------------------------

class TestExecuteAccountTerminations:
    def _job(self, job_id="200"):
        return {
            "job_id": job_id,
            "user": "u1",
            "account": "fpd:g4sim@milano",
            "qos": "preemptable",
            "priority": "100",
            "cpus": 4,
            "mem": "8.0GB",
            "gpus": 0,
            "nodes": ["node1"],
            "nodelist": "node1",
            "partition": "milano",
        }

    def test_dry_run_does_not_call_kill_job(self, mocker):
        mock_kill = mocker.patch("kill_preemptable_jobs.kill_job", return_value=True)
        results = [make_account_result(jobs_to_terminate=[self._job()])]
        kjp.execute_account_terminations(results, dry_run=True)
        mock_kill.assert_not_called()

    def test_live_run_calls_kill_job(self, mocker):
        mock_kill = mocker.patch("kill_preemptable_jobs.kill_job", return_value=True)
        results = [make_account_result(jobs_to_terminate=[self._job()])]
        kjp.execute_account_terminations(results, dry_run=False)
        mock_kill.assert_called_once_with("200")

    def test_deduplicates_jobs_across_accounts(self, mocker):
        mock_kill = mocker.patch("kill_preemptable_jobs.kill_job", return_value=True)
        # Same job_id appears in two account results
        results = [
            make_account_result("acc1@m", jobs_to_terminate=[self._job("200")]),
            make_account_result("acc2@m", jobs_to_terminate=[self._job("200")]),
        ]
        kjp.execute_account_terminations(results, dry_run=False)
        # Should only kill once despite appearing in two results
        mock_kill.assert_called_once_with("200")

    def test_respects_max_jobs_limit(self, mocker):
        mock_kill = mocker.patch("kill_preemptable_jobs.kill_job", return_value=True)
        jobs = [self._job(str(i)) for i in range(10)]
        results = [make_account_result(jobs_to_terminate=jobs)]
        kjp.execute_account_terminations(results, dry_run=False, max_jobs_to_terminate=3)
        assert mock_kill.call_count == 3

    def test_no_jobs_does_nothing(self, mocker):
        mock_kill = mocker.patch("kill_preemptable_jobs.kill_job", return_value=True)
        results = [make_account_result(jobs_to_terminate=[])]
        kjp.execute_account_terminations(results, dry_run=False)
        mock_kill.assert_not_called()


# ---------------------------------------------------------------------------
# kill_job
# ---------------------------------------------------------------------------

class TestKillJob:
    def test_returns_true_on_success(self, mocker):
        mocker.patch("slurm.commands.subprocess.run")
        assert kjp.kill_job("12345") is True

    def test_returns_false_on_called_process_error(self, mocker):
        mocker.patch(
            "slurm.commands.subprocess.run",
            side_effect=subprocess.CalledProcessError(1, ["scancel"], stderr=b"permission denied"),
        )
        assert kjp.kill_job("12345") is False

    def test_calls_scancel_with_job_id(self, mocker):
        mock_run = mocker.patch("slurm.commands.subprocess.run")
        kjp.kill_job("99999")
        args = mock_run.call_args[0][0]
        assert "scancel" in args
        assert "99999" in args
