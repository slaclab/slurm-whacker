"""Tests for all pure helper/utility functions in kill_preemptable_jobs."""
import pytest
import kill_preemptable_jobs as kjp


# ---------------------------------------------------------------------------
# parse_account
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("input_str,expected", [
    (
        "fpd:g4sim@milano",
        {"facility": "fpd", "repo": "g4sim", "cluster": "milano", "full": "fpd:g4sim@milano"},
    ),
    (
        "fpd:g4sim",
        {"facility": "fpd", "repo": "g4sim", "cluster": None, "full": "fpd:g4sim"},
    ),
    (
        "fpd",
        {"facility": "fpd", "repo": None, "cluster": None, "full": "fpd"},
    ),
    (
        "shared:default@roma",
        {"facility": "shared", "repo": "default", "cluster": "roma", "full": "shared:default@roma"},
    ),
    (
        "atlas:data@cluster1",
        {"facility": "atlas", "repo": "data", "cluster": "cluster1", "full": "atlas:data@cluster1"},
    ),
])
def test_parse_account(input_str, expected):
    assert kjp.parse_account(input_str) == expected


# ---------------------------------------------------------------------------
# parse_job_array_count
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("job_id,expected", [
    ("12345",           1),    # regular job — no array
    ("12345_1",         1),    # already-expanded single array task
    ("12345_[1-10]",    10),   # simple range
    ("12345_[1-10:2]",  5),    # range with step: 1,3,5,7,9
    ("12345_[1,3,5]",   3),    # explicit list
    ("12345_[1-5,10,15-20]", 12),  # combo: 5 + 1 + 6
    ("12345_[0-99]",    100),  # large range
])
def test_parse_job_array_count(job_id, expected):
    assert kjp.parse_job_array_count(job_id) == expected


# ---------------------------------------------------------------------------
# parse_tres_value
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("tres_str,is_memory,expected", [
    ("48",      False, 48.0),    # CPU count as integer string
    ("4.5",     False, 4.5),     # CPU count as float string
    ("0",       False, 0.0),     # zero
    ("30GB",    True,  30.0),    # memory without decimal
    ("30.0GB",  True,  30.0),    # memory with decimal (actual squeue format)
    ("150.5GB", True,  150.5),   # fractional GB
    ("N/A",     False, 0.0),     # N/A sentinel
    ("",        False, 0.0),     # empty string
])
def test_parse_tres_value(tres_str, is_memory, expected):
    assert kjp.parse_tres_value(tres_str, is_memory=is_memory) == expected


# ---------------------------------------------------------------------------
# convert_memory_to_gb
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mem_str,num_cores,expected", [
    ("30G",    1,  "30.0GB"),
    ("9000M",  1,  "8.8GB"),    # 9000/1024 ≈ 8.789...
    ("16G",    4,  "64.0GB"),   # per-core squeue format: 16G * 4 cores
    ("16384",  1,  "16.0GB"),   # bare number treated as MB
    ("N/A",    1,  "N/A"),
    ("",       1,  "N/A"),
    ("1048576K", 1, "1.0GB"),     # KB input: 1048576 / 1024 / 1024 = 1.0GB
    ("garbage",  1, "0.0GB"),     # unparseable → 0.0GB (not original string)
])
def test_convert_memory_to_gb(mem_str, num_cores, expected):
    result = kjp.convert_memory_to_gb(mem_str, num_cores)
    # Compare numeric part for approximate values, exact for strings
    if expected == "N/A":
        assert result == "N/A"
    else:
        result_val = float(result.replace("GB", ""))
        expected_val = float(expected.replace("GB", ""))
        assert abs(result_val - expected_val) < 0.1


# ---------------------------------------------------------------------------
# sort_jobs_by_priority
# ---------------------------------------------------------------------------

def test_sort_jobs_by_priority_basic_ordering():
    jobs = [
        {"job_id": "3", "priority": "5", "account": "fpd:g4sim@m"},
        {"job_id": "1", "priority": "1", "account": "fpd:g4sim@m"},
        {"job_id": "2", "priority": "3", "account": "fpd:g4sim@m"},
    ]
    result = kjp.sort_jobs_by_priority(jobs)
    assert [j["job_id"] for j in result] == ["1", "2", "3"]


def test_sort_jobs_by_priority_tiebreak_default_repo_first():
    # Equal priority: 'default' repo comes before non-default
    jobs = [
        {"job_id": "A", "priority": "2", "account": "fpd:g4sim@m"},
        {"job_id": "B", "priority": "2", "account": "fpd:default@m"},
    ]
    result = kjp.sort_jobs_by_priority(jobs)
    assert [j["job_id"] for j in result] == ["B", "A"]


def test_sort_jobs_by_priority_missing_priority_sorts_last():
    jobs = [
        {"job_id": "A", "account": "fpd:g4sim@m"},               # no priority key
        {"job_id": "B", "priority": "2", "account": "fpd:g4sim@m"},
        {"job_id": "C", "priority": "invalid", "account": "fpd:g4sim@m"},  # non-numeric
    ]
    result = kjp.sort_jobs_by_priority(jobs)
    assert result[0]["job_id"] == "B"
    # A and C both get float("inf"), original order preserved
    assert {j["job_id"] for j in result[1:]} == {"A", "C"}


def test_sort_jobs_by_priority_empty_list():
    assert kjp.sort_jobs_by_priority([]) == []


# ---------------------------------------------------------------------------
# group_jobs_by_partition
# ---------------------------------------------------------------------------

def test_group_jobs_by_partition_single():
    jobs = [
        {"job_id": "1", "partition": "milano"},
        {"job_id": "2", "partition": "milano"},
    ]
    result = kjp.group_jobs_by_partition(jobs)
    assert list(result.keys()) == ["milano"]
    assert len(result["milano"]) == 2


def test_group_jobs_by_partition_multiple():
    jobs = [
        {"job_id": "1", "partition": "milano"},
        {"job_id": "2", "partition": "roma"},
        {"job_id": "3", "partition": "milano"},
    ]
    result = kjp.group_jobs_by_partition(jobs)
    assert set(result.keys()) == {"milano", "roma"}
    assert len(result["milano"]) == 2
    assert len(result["roma"]) == 1


def test_group_jobs_by_partition_empty():
    assert kjp.group_jobs_by_partition([]) == {}


# ---------------------------------------------------------------------------
# account_matches_filter
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("account,filter_set,expected", [
    ("fpd:g4sim@milano",   {"fpd:other@milano"},   True),   # same facility matches
    ("fpd:g4sim@milano",   {"atlas:sim@milano"},   False),  # different facility
    ("fpd:default@milano", {"fpd:g4sim@milano"},   False),  # default repo always excluded
    ("fpd:g4sim@milano",   set(),                  False),  # empty filter set
])
def test_account_matches_filter(account, filter_set, expected):
    assert kjp.account_matches_filter(account, filter_set) == expected


# ---------------------------------------------------------------------------
# get_facility_from_account
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("account,expected", [
    ("fpd:g4sim@milano", "fpd"),
    ("standalone",       "standalone"),
])
def test_get_facility_from_account(account, expected):
    assert kjp.get_facility_from_account(account) == expected


# ---------------------------------------------------------------------------
# format_job_scope
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kwargs,expected", [
    (
        {"account": "fpd:g4sim@milano", "user": "ytl", "partition": "milano", "qos": "normal"},
        "fpd:g4sim/ytl@milano^normal",
    ),
    (
        {"account": None, "user": "ytl", "partition": "milano", "qos": "normal"},
        None,
    ),
    (
        {"account": "fpd:g4sim@milano", "user": None, "partition": "milano", "qos": "normal"},
        None,
    ),
    (
        # account with no repo returns None (repo is required for scope)
        {"account": "standalone", "user": "ytl", "partition": "milano", "qos": "normal"},
        None,
    ),
])
def test_format_job_scope(kwargs, expected):
    assert kjp.format_job_scope(**kwargs) == expected


# ---------------------------------------------------------------------------
# format_account_user
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kwargs,expected", [
    ({"account": "fpd:g4sim@milano", "user": "ytl"}, "fpd:g4sim/ytl"),
    ({"account": None, "user": "ytl"},                None),
    ({"account": "fpd:g4sim@milano", "user": None},   None),
])
def test_format_account_user(kwargs, expected):
    assert kjp.format_account_user(**kwargs) == expected


# ---------------------------------------------------------------------------
# format_partition_qos
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kwargs,expected", [
    ({"partition": "milano", "qos": "normal"}, "milano^normal"),
    ({"partition": None,     "qos": "normal"}, None),
    ({"partition": "milano", "qos": None},     None),
])
def test_format_partition_qos(kwargs, expected):
    assert kjp.format_partition_qos(**kwargs) == expected


# ---------------------------------------------------------------------------
# parse_memory_to_gb
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mem_str,num_cores,expected", [
    ("16G",       1, 16.0),
    ("16GB",      1, 16.0),   # two-char suffix
    ("16384M",    1, 16.0),
    ("16384MB",   1, 16.0),   # two-char suffix
    ("16777216K", 1, 16.0),
    ("16777216KB",1, 16.0),   # two-char suffix
    ("16384",     1, 16.0),   # bare number → assume MB
    ("N/A",       1, 0.0),
    ("",          1, 0.0),
    ("16G",       4, 64.0),   # per-core squeue format
    ("4096M",     4, 16.0),   # per-core MB
    ("garbage",   1, 0.0),
    ("937.50G",   1, 937.5),  # float suffix (scontrol ReqTRES format)
])
def test_parse_memory_to_gb(mem_str, num_cores, expected):
    assert kjp.parse_memory_to_gb(mem_str, num_cores) == pytest.approx(expected, abs=0.01)


# ---------------------------------------------------------------------------
# parse_gpu_count_from_tres
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("tres_str,expected", [
    # Pattern A — colon-delimited (tres_per_node / gres fields)
    ("gres/gpu:1",               1),   # 2-part, last segment
    ("gres/gpu:a100:2",          2),   # 3-part, last segment
    ("gpu:a100:2",               2),
    ("gpu:2",                    2),
    ("gpu:l40s:10(IDX:0-9)",    10),   # parenthetical in count
    ("cpu:4,gres/gpu:3",         3),   # comma-separated, finds gpu item
    # Pattern B — equals-delimited (TRES key=value strings)
    ("cpu=4,gres/gpu=2,mem=16G", 2),
    ("cpu=4,gres/gpu=2,gres/gpu:a100=1", 2),  # skip entries with colon before =
    ("cpu=4,mem=16G",            0),   # no GPU
    # Both patterns
    ("N/A",                      0),
    ("",                         0),
])
def test_parse_gpu_count_from_tres(tres_str, expected):
    assert kjp.parse_gpu_count_from_tres(tres_str) == expected


# ---------------------------------------------------------------------------
# parse_account precomputation in sort_jobs_by_priority (#010)
# ---------------------------------------------------------------------------

from unittest.mock import patch as _patch
from helpers import parse_account as _real_parse_account


def test_sort_jobs_by_priority_parse_account_called_once_per_unique_account():
    """parse_account should be called exactly once per unique account string."""
    jobs = [
        {"job_id": "1", "priority": "3", "account": "fac:repo1@c"},
        {"job_id": "2", "priority": "1", "account": "fac:repo1@c"},  # duplicate
        {"job_id": "3", "priority": "2", "account": "fac:repo1@c"},  # duplicate
        {"job_id": "4", "priority": "5", "account": "fac:repo2@c"},
        {"job_id": "5", "priority": "4", "account": "fac:repo2@c"},  # duplicate
    ]
    with _patch("analysis.resources.parse_account", wraps=_real_parse_account) as mock_pa:
        result = kjp.sort_jobs_by_priority(jobs)
    # 5 jobs but only 2 unique account strings
    assert mock_pa.call_count == 2
    # sort order still correct
    assert [j["priority"] for j in result] == ["1", "2", "3", "4", "5"]


def test_sort_jobs_by_priority_all_same_account_parsed_once():
    """With N jobs sharing one account, parse_account called exactly once."""
    jobs = [
        {"job_id": str(i), "priority": str(i), "account": "fac:repo@c"}
        for i in [5, 1, 3]
    ]
    with _patch("analysis.resources.parse_account", wraps=_real_parse_account) as mock_pa:
        result = kjp.sort_jobs_by_priority(jobs)
    assert mock_pa.call_count == 1
    assert [j["priority"] for j in result] == ["1", "3", "5"]


def test_sort_jobs_by_priority_missing_account_key_no_error():
    """Jobs without 'account' key fall back to '' safely — no KeyError."""
    jobs = [
        {"job_id": "1", "priority": "2"},
        {"job_id": "2", "priority": "1"},
    ]
    result = kjp.sort_jobs_by_priority(jobs)
    assert [j["priority"] for j in result] == ["1", "2"]
