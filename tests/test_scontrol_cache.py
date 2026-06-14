"""Tests for the cycle-scoped scontrol job cache (#006).

Verifies that _get_scontrol_jobs, get_jobs_reqtres, get_alloc_tres_batch, and
get_node_job_statistics all share a single scontrol subprocess call per cycle.
"""
import pytest
import slurm.jobs as slurm_jobs
from slurm.jobs import (
    _get_scontrol_jobs, clear_scontrol_cache,
    get_jobs_reqtres, get_alloc_tres_batch,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

SCONTROL_TWO_JOBS = (
    "JobId=100 JobState=RUNNING OverSubscribe=NO "
    "ReqTRES=cpu=48,mem=30G,billing=48 AllocTRES=cpu=48,mem=30G,gres/gpu=2 "
    "UserId=alice(1000) GroupId=alice(1000)\n"
    "JobId=200 JobState=RUNNING OverSubscribe=OK "
    "ReqTRES=cpu=16,mem=8G,billing=16 AllocTRES=cpu=16,mem=8G "
    "UserId=bob(1001) GroupId=bob(1001)\n"
)

SCONTROL_ONE_JOB = (
    "JobId=999 JobState=PENDING OverSubscribe=USER "
    "ReqTRES=cpu=96,mem=60G,gres/gpu=4,billing=96 AllocTRES= "
    "UserId=carol(1002) GroupId=carol(1002)\n"
)


# ---------------------------------------------------------------------------
# _get_scontrol_jobs: basic caching behaviour
# ---------------------------------------------------------------------------

class TestGetScontrolJobs:
    def test_calls_subprocess_once_on_repeated_calls(self, mocker):
        mock_run = mocker.patch("slurm.jobs.run_command", return_value=SCONTROL_TWO_JOBS)
        _get_scontrol_jobs()
        _get_scontrol_jobs()
        assert mock_run.call_count == 1

    def test_returns_dict_keyed_by_job_id(self, mocker):
        mocker.patch("slurm.jobs.run_command", return_value=SCONTROL_TWO_JOBS)
        result = _get_scontrol_jobs()
        assert "100" in result
        assert "200" in result

    def test_parses_fields_correctly(self, mocker):
        mocker.patch("slurm.jobs.run_command", return_value=SCONTROL_ONE_JOB)
        result = _get_scontrol_jobs()
        j = result["999"]
        assert j["JobState"] == "PENDING"
        assert j["OverSubscribe"] == "USER"
        # TRES strings containing = must be stored intact
        assert j["ReqTRES"] == "cpu=96,mem=60G,gres/gpu=4,billing=96"

    def test_empty_output_returns_empty_dict(self, mocker):
        mocker.patch("slurm.jobs.run_command", return_value="")
        result = _get_scontrol_jobs()
        assert result == {}

    def test_empty_output_not_cached_as_hit(self, mocker):
        # {} is falsy so a second call should re-fetch rather than return stale empty
        mock_run = mocker.patch("slurm.jobs.run_command", return_value="")
        _get_scontrol_jobs()
        _get_scontrol_jobs()
        assert mock_run.call_count == 2

    def test_clear_cache_causes_refetch(self, mocker):
        mock_run = mocker.patch("slurm.jobs.run_command", return_value=SCONTROL_TWO_JOBS)
        _get_scontrol_jobs()
        clear_scontrol_cache()
        _get_scontrol_jobs()
        assert mock_run.call_count == 2


# ---------------------------------------------------------------------------
# conftest autouse fixture clears cache between tests
# ---------------------------------------------------------------------------

class TestConftestClearsBetweenTests:
    def test_a_dirty_cache(self):
        slurm_jobs._scontrol_jobs_cache = {"dirty": {"JobId": "dirty"}}
        assert slurm_jobs._scontrol_jobs_cache

    def test_b_cache_is_clean_after_fixture(self):
        # autouse reset_global_state ran between test_a and this test
        assert slurm_jobs._scontrol_jobs_cache == {}


# ---------------------------------------------------------------------------
# get_jobs_reqtres: uses cache
# ---------------------------------------------------------------------------

class TestGetJobsReqtresCache:
    def test_uses_cache_on_repeated_calls(self, mocker):
        mock_run = mocker.patch("slurm.jobs.run_command", return_value=SCONTROL_TWO_JOBS)
        get_jobs_reqtres(["100", "200"])
        get_jobs_reqtres(["100"])
        assert mock_run.call_count == 1

    def test_parses_reqtres_fields(self, mocker):
        mocker.patch("slurm.jobs.run_command", return_value=SCONTROL_TWO_JOBS)
        result = get_jobs_reqtres(["100"])
        assert result["100"]["mem_gb"] == pytest.approx(30.0)
        assert result["100"]["gpus"] == 0        # GPU in AllocTRES not ReqTRES for job 100
        assert result["100"]["exclusive"] is True  # OverSubscribe=NO

    def test_exclusive_flag_oversubscribe_user(self, mocker):
        mocker.patch("slurm.jobs.run_command", return_value=SCONTROL_ONE_JOB)
        result = get_jobs_reqtres(["999"])
        assert result["999"]["exclusive"] is True   # OverSubscribe=USER
        assert result["999"]["gpus"] == 4

    def test_non_exclusive_flag(self, mocker):
        mocker.patch("slurm.jobs.run_command", return_value=SCONTROL_TWO_JOBS)
        result = get_jobs_reqtres(["200"])
        assert result["200"]["exclusive"] is False  # OverSubscribe=OK

    def test_missing_job_returns_defaults(self, mocker):
        mocker.patch("slurm.jobs.run_command", return_value=SCONTROL_TWO_JOBS)
        result = get_jobs_reqtres(["100", "999"])
        assert result["999"] == {"gpus": 0, "mem_gb": 0.0, "exclusive": False}

    def test_empty_job_ids_returns_empty(self, mocker):
        mock_run = mocker.patch("slurm.jobs.run_command")
        result = get_jobs_reqtres([])
        mock_run.assert_not_called()
        assert result == {}


# ---------------------------------------------------------------------------
# get_alloc_tres_batch: uses cache
# ---------------------------------------------------------------------------

class TestGetAllocTresBatchCache:
    def test_uses_cache_after_reqtres_fill(self, mocker):
        mock_run = mocker.patch("slurm.jobs.run_command", return_value=SCONTROL_TWO_JOBS)
        get_jobs_reqtres(["100"])
        get_alloc_tres_batch(["200"])
        # Both should share the single subprocess call
        assert mock_run.call_count == 1

    def test_parses_alloc_tres_gpu(self, mocker):
        mocker.patch("slurm.jobs.run_command", return_value=SCONTROL_TWO_JOBS)
        result = get_alloc_tres_batch(["100"])
        assert result["100"]["gpus"] == 2
        assert result["100"]["mem_gb"] == pytest.approx(30.0)

    def test_no_alloc_tres_returns_zeros(self, mocker):
        mocker.patch("slurm.jobs.run_command", return_value=SCONTROL_ONE_JOB)
        result = get_alloc_tres_batch(["999"])
        assert result["999"] == {"gpus": 0, "mem_gb": 0.0}

    def test_missing_job_returns_defaults(self, mocker):
        mocker.patch("slurm.jobs.run_command", return_value=SCONTROL_TWO_JOBS)
        result = get_alloc_tres_batch(["100", "404"])
        assert result["404"] == {"gpus": 0, "mem_gb": 0.0}


# ---------------------------------------------------------------------------
# Cross-function sharing: reqtres + alloc_tres share one subprocess call
# ---------------------------------------------------------------------------

class TestCrossCallerCacheSharing:
    def test_reqtres_and_alloc_tres_share_single_call(self, mocker):
        mock_run = mocker.patch("slurm.jobs.run_command", return_value=SCONTROL_TWO_JOBS)
        r1 = get_jobs_reqtres(["100"])
        r2 = get_alloc_tres_batch(["200"])
        assert mock_run.call_count == 1
        assert r1["100"]["exclusive"] is True
        assert r2["200"]["gpus"] == 0

    def test_get_node_job_statistics_fills_cache_for_alloc_tres(self, mocker):
        """get_node_job_statistics calls _get_scontrol_jobs; subsequent get_alloc_tres_batch hits cache."""
        from slurm.nodes import get_node_job_statistics

        scontrol_output = (
            "JobId=111 JobState=RUNNING AllocTRES=cpu=4,mem=8G,gres/gpu=2 "
            "OverSubscribe=OK ReqTRES=cpu=4,mem=8G UserId=u1(1)\n"
        )
        # slurm.nodes uses its own run_command binding; slurm.jobs uses its own
        mocker.patch("slurm.nodes.run_command", side_effect=lambda cmd, **kw: (
            "node1|milano|4/0/0/4|480000|480000|gpu:l40s:0|(null)" if "sinfo" in cmd
            else "111|u1|acct|preemptable|node1|100|RUNNING|4|8G|N/A|milano" if "squeue" in cmd
            else ""
        ))
        mock_jobs_run = mocker.patch("slurm.jobs.run_command", return_value=scontrol_output)
        mocker.patch("slurm.nodes.expand_nodelist", side_effect=lambda n: [n])

        get_node_job_statistics({"node1"})
        calls_after_node_stats = mock_jobs_run.call_count

        # get_alloc_tres_batch for the same job — must hit cache (no extra jobs run_command call)
        get_alloc_tres_batch(["111"])
        assert mock_jobs_run.call_count == calls_after_node_stats

    def test_reqtres_fills_cache_for_subsequent_node_stats(self, mocker):
        """get_jobs_reqtres fills cache; later get_node_job_statistics hits it (production order)."""
        from slurm.nodes import get_node_job_statistics

        scontrol_output = (
            "JobId=222 JobState=RUNNING AllocTRES=cpu=4,mem=8G,gres/gpu=1 "
            "OverSubscribe=NO ReqTRES=cpu=4,mem=8G UserId=u1(1)\n"
        )
        mocker.patch("slurm.nodes.run_command", side_effect=lambda cmd, **kw: (
            "node1|milano|4/0/0/4|480000|480000|(null)|(null)" if "sinfo" in cmd
            else "222|u1|acct|preemptable|node1|100|RUNNING|4|8G|N/A|milano" if "squeue" in cmd
            else ""
        ))
        mock_jobs_run = mocker.patch("slurm.jobs.run_command", return_value=scontrol_output)
        mocker.patch("slurm.nodes.expand_nodelist", side_effect=lambda n: [n])

        # Fill cache via get_jobs_reqtres first (mirrors _run_once_inner call order)
        get_jobs_reqtres(["222"])
        calls_after_reqtres = mock_jobs_run.call_count

        # Now get_node_job_statistics — scontrol lookup must be a cache hit (no new jobs call)
        get_node_job_statistics({"node1"})
        assert mock_jobs_run.call_count == calls_after_reqtres
