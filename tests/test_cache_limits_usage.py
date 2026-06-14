"""Tests for the limits/usage cache threading (#007).

Verifies that get_account_limits and get_account_usage are each called at
most once per account per cycle when capacity_cache is threaded through
filter_pending_jobs_by_account_capacity → process_accounts → process_account.
"""
from unittest.mock import patch, MagicMock
import pytest
import kill_preemptable_jobs as kjp
from tests.conftest import node, pending_job


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_limits(cpus=240, mem_gb=960.0, gpus=0):
    return {
        "parsed_limits": {"nodes": 0, "cpus": cpus, "mem_gb": mem_gb, "gpus": gpus},
        "grp_nodes": None, "grp_mem_gb": mem_gb, "grp_gpus": gpus,
    }


def make_usage(cpus=100, mem_gb=400.0, gpus=0, nodes=2):
    return {
        "total_cpus": cpus, "total_mem_gb": mem_gb,
        "total_gpus": gpus, "total_nodes": nodes,
        "jobs": [], "nodes": [],
    }


def full_pending_job(job_id="100", account="fpd:g4sim@milano", user="alice",
                     cpus="48", mem="30GB", gpus="0", partition="milano"):
    """Pending job dict with all fields required by filter_pending_jobs_by_account_capacity."""
    return {
        "job_id": job_id, "user": user, "account": account, "state": "PENDING",
        "reason": "AssocGrpNodeLimit", "qos": "normal", "partition": partition,
        "cpus": cpus, "mem": mem, "gpus": gpus, "exclusive": False,
    }


def make_cap(has_capacity=True, limits=None, usage=None, blocking=None):
    """Build a check_account_capacity result dict."""
    return {
        "has_capacity": has_capacity,
        "limits": limits,
        "usage": usage,
        "available": {"nodes": "unlimited", "cpus": 48, "mem_gb": 100.0, "gpus": "unlimited"},
        "required": {"nodes": 1, "cpus": 48, "mem_gb": 30.0, "gpus": 0},
        "blocking_resources": blocking or [],
        "reason": "ok" if has_capacity else "at limit",
    }


def make_preemptable(job_id="500", account="shared:default@milano", partition="milano"):
    return {
        "job_id": job_id, "user": "u1", "account": account, "qos": "preemptable",
        "nodelist": "node1", "priority": "1", "state": "RUNNING",
        "nodes": ["node1"], "cpus": "48", "mem": "30.0GB", "gpus": "0",
        "partition": partition,
    }


# ---------------------------------------------------------------------------
# TC-1 / TC-2: filter returns tuple; cache has limits and usage
# ---------------------------------------------------------------------------

class TestFilterReturnsTuple:
    JOB = full_pending_job()

    def test_returns_two_tuple(self):
        limits = make_limits()
        usage = make_usage()
        cap = make_cap(limits=limits, usage=usage)
        with patch("kill_preemptable_jobs.is_facility_paused", return_value=(False, None)), \
             patch("kill_preemptable_jobs.check_account_capacity", return_value=cap):
            result = kjp.filter_pending_jobs_by_account_capacity(
                {"fpd:g4sim@milano": [self.JOB]}
            )
        assert isinstance(result, tuple) and len(result) == 2
        jobs, cache = result
        assert isinstance(jobs, dict)
        assert isinstance(cache, dict)

    def test_cache_contains_limits_and_usage(self):
        limits = make_limits()
        usage = make_usage()
        cap = make_cap(limits=limits, usage=usage)
        with patch("kill_preemptable_jobs.is_facility_paused", return_value=(False, None)), \
             patch("kill_preemptable_jobs.check_account_capacity", return_value=cap):
            _, cache = kjp.filter_pending_jobs_by_account_capacity(
                {"fpd:g4sim@milano": [self.JOB]}
            )
        assert cache["fpd:g4sim@milano"]["limits"] is limits
        assert cache["fpd:g4sim@milano"]["usage"] is usage

    def test_paused_account_not_in_cache(self):
        with patch("kill_preemptable_jobs.is_facility_paused", return_value=(True, "paused")):
            _, cache = kjp.filter_pending_jobs_by_account_capacity(
                {"fpd:g4sim@milano": [full_pending_job()]}
            )
        assert "fpd:g4sim@milano" not in cache

    def test_at_limit_account_not_in_jobs_but_in_cache(self):
        limits = make_limits(cpus=100)
        usage = make_usage(cpus=100)
        cap = make_cap(has_capacity=False, limits=limits, usage=usage, blocking=["cpus"])
        with patch("kill_preemptable_jobs.is_facility_paused", return_value=(False, None)), \
             patch("kill_preemptable_jobs.check_account_capacity", return_value=cap):
            jobs, cache = kjp.filter_pending_jobs_by_account_capacity(
                {"fpd:g4sim@milano": [self.JOB]}
            )
        assert "fpd:g4sim@milano" not in jobs
        assert "fpd:g4sim@milano" in cache


# ---------------------------------------------------------------------------
# TC-3: each called exactly once per account when cache is threaded through
# ---------------------------------------------------------------------------

class TestCacheLimitsUsage:
    def test_limits_and_usage_each_called_once_across_filter_and_process(self):
        """Core regression guard: the full pipeline must not double-fetch per account."""
        limits_a = make_limits(cpus=240)
        usage_a = make_usage(cpus=100)
        limits_b = make_limits(cpus=200)
        usage_b = make_usage(cpus=50)

        mock_limits = MagicMock(side_effect=lambda acct: limits_a if "acct_a" in acct else limits_b)
        mock_usage = MagicMock(side_effect=lambda acct: usage_a if "acct_a" in acct else usage_b)

        preemptable = [make_preemptable("500")]
        node_mem = {"node1": node()}

        pending = {
            "acct_a@m": [full_pending_job("10", account="acct_a@m", cpus="48", mem="30GB")],
            "acct_b@m": [full_pending_job("20", account="acct_b@m", cpus="16", mem="8GB")],
        }

        # patch at slurm.accounts — check_account_capacity calls them there
        with patch("slurm.accounts.get_account_limits", mock_limits), \
             patch("slurm.accounts.get_account_usage", mock_usage), \
             patch("kill_preemptable_jobs.is_facility_paused", return_value=(False, None)):
            jobs, cache = kjp.filter_pending_jobs_by_account_capacity(pending)
            kjp.process_accounts(jobs, preemptable, node_mem, capacity_cache=cache)

        # Each of the 2 accounts: exactly 1 limits call and 1 usage call total
        assert mock_limits.call_count == 2
        assert mock_usage.call_count == 2


# ---------------------------------------------------------------------------
# TC-4/5: process_account uses cached limits/usage
# ---------------------------------------------------------------------------

class TestProcessAccountCacheUsage:
    ACCOUNT = "fpd:g4sim@milano"
    PENDING = [pending_job("100", cpus="48", mem="30GB")]
    NODE_MEM = {"node1": node()}

    def test_uses_cached_limits_without_fetching(self):
        limits = make_limits(cpus=240)
        usage = make_usage(cpus=100)
        mock_limits = MagicMock()
        mock_usage = MagicMock(return_value=usage)

        with patch("kill_preemptable_jobs.get_account_limits", mock_limits), \
             patch("kill_preemptable_jobs.get_account_usage", mock_usage):
            result = kjp.process_account(
                self.ACCOUNT, self.PENDING, [], self.NODE_MEM,
                limits=limits, usage=usage,
            )

        mock_limits.assert_not_called()
        assert result["limits"] is limits

    def test_uses_cached_usage_without_fetching(self):
        limits = make_limits(cpus=240)
        usage = make_usage(cpus=100)
        mock_usage = MagicMock()

        with patch("kill_preemptable_jobs.get_account_limits", return_value=limits), \
             patch("kill_preemptable_jobs.get_account_usage", mock_usage):
            result = kjp.process_account(
                self.ACCOUNT, self.PENDING, [], self.NODE_MEM,
                limits=limits, usage=usage,
            )

        mock_usage.assert_not_called()
        assert result["usage"] is usage

    def test_falls_back_to_fetch_when_limits_none(self):
        limits = make_limits(cpus=240)
        usage = make_usage(cpus=100)
        mock_limits = MagicMock(return_value=limits)

        with patch("kill_preemptable_jobs.get_account_limits", mock_limits), \
             patch("kill_preemptable_jobs.get_account_usage", return_value=usage):
            kjp.process_account(
                self.ACCOUNT, self.PENDING, [], self.NODE_MEM,
                limits=None, usage=usage,
            )

        mock_limits.assert_called_once()

    def test_falls_back_to_fetch_when_usage_none(self):
        limits = make_limits(cpus=240)
        usage = make_usage(cpus=100)
        mock_usage = MagicMock(return_value=usage)

        with patch("kill_preemptable_jobs.get_account_limits", return_value=limits), \
             patch("kill_preemptable_jobs.get_account_usage", mock_usage):
            kjp.process_account(
                self.ACCOUNT, self.PENDING, [], self.NODE_MEM,
                limits=limits, usage=None,
            )

        mock_usage.assert_called_once()


# ---------------------------------------------------------------------------
# TC-8/9: process_accounts passes cache correctly
# ---------------------------------------------------------------------------

class TestProcessAccountsCacheThreading:
    def test_passes_none_when_no_cache(self):
        mock_pa = MagicMock(return_value={"account": "a", "pending_count": 0,
                                           "preemptable_count": 0, "jobs_to_terminate": [],
                                           "jobs_to_terminate_intent": {}, "sorted_jobs": [],
                                           "analysis": {}, "limits": None, "usage": None,
                                           "at_limit": False, "limit_type": None})
        with patch("kill_preemptable_jobs.process_account", mock_pa), \
             patch("kill_preemptable_jobs.display_resource_analysis"):
            kjp.process_accounts({"a@m": [pending_job()]}, [], {})

        _, kwargs = mock_pa.call_args
        assert kwargs.get("limits") is None
        assert kwargs.get("usage") is None

    def test_passes_cached_limits_and_usage(self):
        limits = make_limits()
        usage = make_usage()
        cache = {"a@m": {"limits": limits, "usage": usage, "has_capacity": True}}

        mock_pa = MagicMock(return_value={"account": "a@m", "pending_count": 0,
                                           "preemptable_count": 0, "jobs_to_terminate": [],
                                           "jobs_to_terminate_intent": {}, "sorted_jobs": [],
                                           "analysis": {}, "limits": limits, "usage": usage,
                                           "at_limit": False, "limit_type": None})
        with patch("kill_preemptable_jobs.process_account", mock_pa), \
             patch("kill_preemptable_jobs.display_resource_analysis"):
            kjp.process_accounts({"a@m": [pending_job()]}, [], {}, capacity_cache=cache)

        _, kwargs = mock_pa.call_args
        assert kwargs.get("limits") is limits
        assert kwargs.get("usage") is usage

    def test_missing_cache_key_uses_none(self):
        """Account in pending but missing from capacity_cache falls back gracefully."""
        cache = {}  # empty — account not in cache
        mock_pa = MagicMock(return_value={"account": "a@m", "pending_count": 0,
                                           "preemptable_count": 0, "jobs_to_terminate": [],
                                           "jobs_to_terminate_intent": {}, "sorted_jobs": [],
                                           "analysis": {}, "limits": None, "usage": None,
                                           "at_limit": False, "limit_type": None})
        with patch("kill_preemptable_jobs.process_account", mock_pa), \
             patch("kill_preemptable_jobs.display_resource_analysis"):
            kjp.process_accounts({"a@m": [pending_job()]}, [], {}, capacity_cache=cache)

        _, kwargs = mock_pa.call_args
        assert kwargs.get("limits") is None
        assert kwargs.get("usage") is None
