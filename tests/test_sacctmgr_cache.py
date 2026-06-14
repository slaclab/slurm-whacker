"""Tests for the cycle-scoped sacctmgr limits cache (#009).

Verifies that get_account_limits fires exactly one sacctmgr subprocess per
cycle regardless of how many accounts and facilities are queried.
"""
import pytest
import slurm.accounts as slurm_accounts
from slurm.accounts import get_account_limits, clear_sacctmgr_cache


# ---------------------------------------------------------------------------
# Fixture data — minimal sacctmgr --parsable2 output
# ---------------------------------------------------------------------------

# Header + two accounts, one with GrpTRES limits, one empty
SACCTMGR_TWO_ACCOUNTS = (
    "Account|Cluster|GrpTRES|GrpNodes|GrpCPUs|GrpMem|MaxTRES|MaxNodes|MaxCPUs\n"
    "fpd:g4sim@milano|milano|cpu=240,mem=960G|||||||\n"
    "atlas:data@roma|roma||||||||\n"
)

# Includes a _regular_ parent for facility pause detection
SACCTMGR_WITH_PARENT = (
    "Account|Cluster|GrpTRES|GrpNodes|GrpCPUs|GrpMem|MaxTRES|MaxNodes|MaxCPUs\n"
    "fpd:g4sim@milano|milano|cpu=240,mem=960G|||||||\n"
    "fpd:_regular_@milano|milano||0|||||\n"
)


# ---------------------------------------------------------------------------
# Basic cache behaviour
# ---------------------------------------------------------------------------

class TestSacctmgrCacheBasic:
    def test_single_subprocess_call_for_multiple_accounts(self, mocker):
        mock_run = mocker.patch("slurm.accounts.run_command", return_value=SACCTMGR_TWO_ACCOUNTS)
        get_account_limits("fpd:g4sim@milano")
        get_account_limits("atlas:data@roma")
        assert mock_run.call_count == 1

    def test_second_call_is_cache_hit(self, mocker):
        mock_run = mocker.patch("slurm.accounts.run_command", return_value=SACCTMGR_TWO_ACCOUNTS)
        get_account_limits("fpd:g4sim@milano")
        get_account_limits("fpd:g4sim@milano")
        assert mock_run.call_count == 1

    def test_clear_cache_causes_refetch(self, mocker):
        mock_run = mocker.patch("slurm.accounts.run_command", return_value=SACCTMGR_TWO_ACCOUNTS)
        get_account_limits("fpd:g4sim@milano")
        clear_sacctmgr_cache()
        get_account_limits("fpd:g4sim@milano")
        assert mock_run.call_count == 2

    def test_missing_account_returns_none(self, mocker):
        mocker.patch("slurm.accounts.run_command", return_value=SACCTMGR_TWO_ACCOUNTS)
        result = get_account_limits("does:not@exist")
        assert result is None

    def test_missing_account_does_not_retrigger_batch(self, mocker):
        mock_run = mocker.patch("slurm.accounts.run_command", return_value=SACCTMGR_TWO_ACCOUNTS)
        get_account_limits("does:not@exist")
        get_account_limits("does:not@exist")  # should hit None sentinel, not re-fetch
        assert mock_run.call_count == 1

    def test_empty_sacctmgr_output_falls_back(self, mocker):
        # When batch returns nothing, cache stays empty and None is returned
        mocker.patch("slurm.accounts.run_command", return_value="")
        result = get_account_limits("fpd:g4sim@milano")
        assert result is None


# ---------------------------------------------------------------------------
# Correctness: parsed fields match single-account behaviour
# ---------------------------------------------------------------------------

class TestSacctmgrCacheCorrectness:
    def test_parses_grp_tres_cpus(self, mocker):
        mocker.patch("slurm.accounts.run_command", return_value=SACCTMGR_TWO_ACCOUNTS)
        result = get_account_limits("fpd:g4sim@milano")
        assert result is not None
        assert result["parsed_limits"]["cpus"] == 240

    def test_parses_grp_tres_mem(self, mocker):
        mocker.patch("slurm.accounts.run_command", return_value=SACCTMGR_TWO_ACCOUNTS)
        result = get_account_limits("fpd:g4sim@milano")
        assert result["parsed_limits"]["mem_gb"] == pytest.approx(960.0)

    def test_account_with_no_limits_returns_none(self, mocker):
        mocker.patch("slurm.accounts.run_command", return_value=SACCTMGR_TWO_ACCOUNTS)
        result = get_account_limits("atlas:data@roma")
        assert result is None

    def test_grp_nodes_none_when_not_configured(self, mocker):
        mocker.patch("slurm.accounts.run_command", return_value=SACCTMGR_TWO_ACCOUNTS)
        result = get_account_limits("fpd:g4sim@milano")
        assert result["grp_nodes"] is None  # not configured → not paused

    def test_grp_nodes_zero_for_explicit_pause(self, mocker):
        mocker.patch("slurm.accounts.run_command", return_value=SACCTMGR_WITH_PARENT)
        result = get_account_limits("fpd:_regular_@milano")
        assert result is not None
        assert result["grp_nodes"] == 0  # explicit 0 → facility paused


# ---------------------------------------------------------------------------
# Facility pause detection uses same cache
# ---------------------------------------------------------------------------

class TestSacctmgrCacheFacilityPause:
    def test_is_facility_paused_uses_cache(self, mocker):
        from slurm.accounts import is_facility_paused
        mock_run = mocker.patch("slurm.accounts.run_command", return_value=SACCTMGR_WITH_PARENT)
        # child account triggers batch fetch; parent _regular_ lookup hits cache
        get_account_limits("fpd:g4sim@milano")
        paused, reason = is_facility_paused("fpd:g4sim@milano")
        # Both calls should share the single batch fetch
        assert mock_run.call_count == 1
        assert paused is True

    def test_facility_not_paused_when_grp_nodes_none(self, mocker):
        from slurm.accounts import is_facility_paused
        mocker.patch("slurm.accounts.run_command", return_value=SACCTMGR_TWO_ACCOUNTS)
        paused, reason = is_facility_paused("fpd:g4sim@milano")
        # _regular_ parent not in fixture → not paused
        assert paused is False


# ---------------------------------------------------------------------------
# conftest autouse fixture clears cache between tests
# ---------------------------------------------------------------------------

class TestConftestClearsBetweenTests:
    def test_a_dirty_cache(self):
        slurm_accounts._sacctmgr_limits_cache["dirty"] = {"test": True}
        assert slurm_accounts._sacctmgr_limits_cache

    def test_b_cache_clean_after_fixture(self):
        assert slurm_accounts._sacctmgr_limits_cache == {}
