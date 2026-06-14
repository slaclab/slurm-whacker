"""Tests for get_account_usage_batch (#008).

These tests are written BEFORE the implementation — they are RED now and will
turn GREEN when get_account_usage_batch is added to slurm/accounts.py.

They also serve as the definitive specification of correctness:
- What the batch function must produce
- That it matches per-account get_account_usage output exactly
- That account string format (facility:repo@cluster) is preserved faithfully
"""
import pytest
from unittest.mock import patch, MagicMock
import slurm.accounts as slurm_accounts
from slurm.accounts import get_account_usage


# ---------------------------------------------------------------------------
# Squeue fixture data
# ---------------------------------------------------------------------------

# Two accounts, two jobs each.
# Account A: fpd:g4sim@milano — 2 jobs, node1+node2, various resources
# Account B: atlas:data@roma  — 2 jobs, node3 only
# Critically: account strings include the @cluster suffix (the SDF format)
SQUEUE_TWO_ACCOUNTS = (
    "100|alice|fpd:g4sim@milano|preemptable|node1|50|RUNNING|48|30G|N/A|milano\n"
    "101|bob  |fpd:g4sim@milano|preemptable|node2|40|RUNNING|16|8G |N/A|milano\n"
    "200|carol|atlas:data@roma |normal     |node3|30|RUNNING|32|16G|N/A|roma  \n"
    "201|dave |atlas:data@roma |normal     |node3|20|RUNNING|8 |4G |N/A|roma  \n"
)

# Single account, jobs on multiple nodes to test total_nodes
SQUEUE_SINGLE_ACCOUNT_MULTI_NODE = (
    "300|u1|fpd:g4sim@milano|normal|node1|10|RUNNING|48|30G|N/A|milano\n"
    "301|u2|fpd:g4sim@milano|normal|node2|10|RUNNING|48|30G|N/A|milano\n"
    "302|u3|fpd:g4sim@milano|normal|node3|10|RUNNING|48|30G|N/A|milano\n"
)


# ---------------------------------------------------------------------------
# Helper: call get_account_usage with mocked squeue
# ---------------------------------------------------------------------------

def _per_account_usage(account: str, squeue_output: str) -> dict:
    """Call the real get_account_usage with a mocked squeue return value."""
    # Filter squeue_output to only lines belonging to this account
    # (simulates --account=X server-side filtering)
    filtered = "\n".join(
        line for line in squeue_output.strip().split("\n")
        if line.strip() and line.strip().split("|")[2].strip() == account
    )
    with patch("slurm.accounts.run_command", return_value=filtered), \
         patch("slurm.accounts.get_alloc_tres_batch", return_value={}), \
         patch("slurm.accounts.expand_nodelist", side_effect=lambda n: [n]):
        return get_account_usage(account)


# ---------------------------------------------------------------------------
# Tests for get_account_usage (existing function) — establish the baseline
# ---------------------------------------------------------------------------

class TestGetAccountUsageBaseline:
    """These test the EXISTING get_account_usage function.
    They establish the ground truth that get_account_usage_batch must match.
    All should be GREEN now.
    """

    def test_parses_total_cpus(self):
        result = _per_account_usage("fpd:g4sim@milano", SQUEUE_TWO_ACCOUNTS)
        assert result["total_cpus"] == 64  # 48 + 16

    def test_parses_total_jobs(self):
        result = _per_account_usage("fpd:g4sim@milano", SQUEUE_TWO_ACCOUNTS)
        assert result["total_jobs"] == 2

    def test_parses_total_nodes(self):
        result = _per_account_usage("fpd:g4sim@milano", SQUEUE_TWO_ACCOUNTS)
        assert result["total_nodes"] == 2  # node1, node2 — not node3

    def test_parses_total_mem_gb(self):
        result = _per_account_usage("fpd:g4sim@milano", SQUEUE_TWO_ACCOUNTS)
        # 30G * 48 cores + 8G * 16 cores (squeue %m is per-core)
        assert result["total_mem_gb"] == pytest.approx(30.0 * 48 + 8.0 * 16, abs=0.1)

    def test_account_b_independent(self):
        result = _per_account_usage("atlas:data@roma", SQUEUE_TWO_ACCOUNTS)
        assert result["total_cpus"] == 40  # 32 + 8
        assert result["total_nodes"] == 1  # only node3

    def test_no_running_jobs_returns_none(self):
        result = _per_account_usage("does:not@exist", SQUEUE_TWO_ACCOUNTS)
        assert result is None

    def test_nodes_list_contains_only_own_nodes(self):
        result = _per_account_usage("fpd:g4sim@milano", SQUEUE_TWO_ACCOUNTS)
        assert set(result["nodes"]) == {"node1", "node2"}
        assert "node3" not in result["nodes"]

    def test_account_string_with_cluster_suffix_preserved(self):
        """The account key in result must match the full facility:repo@cluster format."""
        result = _per_account_usage("fpd:g4sim@milano", SQUEUE_TWO_ACCOUNTS)
        assert result["account"] == "fpd:g4sim@milano"


# ---------------------------------------------------------------------------
# Tests for get_account_usage_batch — RED until #008 is implemented
# ---------------------------------------------------------------------------

class TestGetAccountUsageBatch:
    """These will be RED until get_account_usage_batch is added.
    They specify exactly what the batch function must produce.
    """

    def _batch(self, accounts, squeue_output):
        with patch("slurm.accounts.run_command", return_value=squeue_output), \
             patch("slurm.accounts.get_alloc_tres_batch", return_value={}), \
             patch("slurm.accounts.expand_nodelist", side_effect=lambda n: [n]):
            return slurm_accounts.get_account_usage_batch(accounts)

    def test_single_squeue_call(self):
        mock_run = MagicMock(return_value=SQUEUE_TWO_ACCOUNTS)
        with patch("slurm.accounts.run_command", mock_run), \
             patch("slurm.accounts.get_alloc_tres_batch", return_value={}), \
             patch("slurm.accounts.expand_nodelist", side_effect=lambda n: [n]):
            slurm_accounts.get_account_usage_batch(
                {"fpd:g4sim@milano", "atlas:data@roma"}
            )
        assert mock_run.call_count == 1
        cmd = mock_run.call_args[0][0]
        assert not any("--account=" in arg for arg in cmd)

    def test_all_requested_accounts_are_keys(self):
        result = self._batch(
            {"fpd:g4sim@milano", "atlas:data@roma", "missing:acct@x"},
            SQUEUE_TWO_ACCOUNTS,
        )
        assert "fpd:g4sim@milano" in result
        assert "atlas:data@roma" in result
        assert "missing:acct@x" in result

    def test_absent_account_maps_to_none(self):
        result = self._batch({"missing:acct@x"}, SQUEUE_TWO_ACCOUNTS)
        assert result["missing:acct@x"] is None

    def test_empty_output_all_none(self):
        result = self._batch({"fpd:g4sim@milano", "atlas:data@roma"}, "")
        assert result["fpd:g4sim@milano"] is None
        assert result["atlas:data@roma"] is None

    def test_account_string_with_cluster_suffix_used_as_key(self):
        """squeue %a returns full 'facility:repo@cluster' — must be the dict key."""
        result = self._batch({"fpd:g4sim@milano"}, SQUEUE_TWO_ACCOUNTS)
        # Key must be the full string, not truncated
        assert "fpd:g4sim@milano" in result
        assert result["fpd:g4sim@milano"] is not None

    def test_alloc_tres_batch_called_once_for_all_accounts(self):
        mock_tres = MagicMock(return_value={})
        with patch("slurm.accounts.run_command", return_value=SQUEUE_TWO_ACCOUNTS), \
             patch("slurm.accounts.get_alloc_tres_batch", mock_tres), \
             patch("slurm.accounts.expand_nodelist", side_effect=lambda n: [n]):
            slurm_accounts.get_account_usage_batch(
                {"fpd:g4sim@milano", "atlas:data@roma"}
            )
        # Exactly one call covering all 4 jobs across both accounts
        assert mock_tres.call_count == 1
        called_ids = set(mock_tres.call_args[0][0])
        assert called_ids == {"100", "101", "200", "201"}


# ---------------------------------------------------------------------------
# Numerical correctness: batch must match per-account exactly
# ---------------------------------------------------------------------------

class TestBatchMatchesPerAccount:
    """The definitive correctness guard.
    For every account, batch result must equal per-account result field for field.
    RED until #008 is implemented.
    """

    def _both(self, accounts, squeue_output):
        """Returns (batch_result, {acct: per_account_result})."""
        with patch("slurm.accounts.run_command", return_value=squeue_output), \
             patch("slurm.accounts.get_alloc_tres_batch", return_value={}), \
             patch("slurm.accounts.expand_nodelist", side_effect=lambda n: [n]):
            batch = slurm_accounts.get_account_usage_batch(set(accounts))

        per_account = {
            acct: _per_account_usage(acct, squeue_output)
            for acct in accounts
        }
        return batch, per_account

    @pytest.mark.parametrize("account", ["fpd:g4sim@milano", "atlas:data@roma"])
    def test_total_cpus_matches(self, account):
        batch, per = self._both(
            ["fpd:g4sim@milano", "atlas:data@roma"], SQUEUE_TWO_ACCOUNTS
        )
        assert batch[account]["total_cpus"] == per[account]["total_cpus"]

    @pytest.mark.parametrize("account", ["fpd:g4sim@milano", "atlas:data@roma"])
    def test_total_mem_gb_matches(self, account):
        batch, per = self._both(
            ["fpd:g4sim@milano", "atlas:data@roma"], SQUEUE_TWO_ACCOUNTS
        )
        assert batch[account]["total_mem_gb"] == pytest.approx(
            per[account]["total_mem_gb"], abs=0.01
        )

    @pytest.mark.parametrize("account", ["fpd:g4sim@milano", "atlas:data@roma"])
    def test_total_nodes_matches(self, account):
        """Per-account node tracking must be independent — not a shared set."""
        batch, per = self._both(
            ["fpd:g4sim@milano", "atlas:data@roma"], SQUEUE_TWO_ACCOUNTS
        )
        assert batch[account]["total_nodes"] == per[account]["total_nodes"]

    @pytest.mark.parametrize("account", ["fpd:g4sim@milano", "atlas:data@roma"])
    def test_total_jobs_matches(self, account):
        batch, per = self._both(
            ["fpd:g4sim@milano", "atlas:data@roma"], SQUEUE_TWO_ACCOUNTS
        )
        assert batch[account]["total_jobs"] == per[account]["total_jobs"]

    def test_nodes_set_is_account_scoped(self):
        """fpd account nodes must not include atlas nodes and vice versa."""
        batch, _ = self._both(
            ["fpd:g4sim@milano", "atlas:data@roma"], SQUEUE_TWO_ACCOUNTS
        )
        fpd_nodes = set(batch["fpd:g4sim@milano"]["nodes"])
        atlas_nodes = set(batch["atlas:data@roma"]["nodes"])
        assert fpd_nodes == {"node1", "node2"}
        assert atlas_nodes == {"node3"}
        assert fpd_nodes.isdisjoint(atlas_nodes)

    def test_three_node_account_total_nodes(self):
        """Account with jobs on 3 distinct nodes → total_nodes=3 in both paths."""
        batch, per = self._both(
            ["fpd:g4sim@milano"], SQUEUE_SINGLE_ACCOUNT_MULTI_NODE
        )
        assert batch["fpd:g4sim@milano"]["total_nodes"] == 3
        assert per["fpd:g4sim@milano"]["total_nodes"] == 3
