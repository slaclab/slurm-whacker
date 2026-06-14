"""Pure parsing utilities — no I/O, no display, no Slurm dependencies."""
import re
from typing import Dict, Optional, Set


def parse_memory_to_gb(mem_str: str, num_cores: int = 1) -> float:
    """Return memory in GB as a float. Returns 0.0 on unparseable input.

    Handles G/GB, M/MB, K/KB, bare number (assume MB), N/A.
    Multiplies by num_cores — use when squeue %m returns per-core memory.
    """
    if not mem_str or mem_str == "N/A":
        return 0.0
    s = mem_str.strip().upper()
    try:
        if s.endswith("GB"):
            return float(s[:-2]) * num_cores
        if s.endswith("G"):
            return float(s[:-1]) * num_cores
        if s.endswith("MB"):
            return float(s[:-2]) * num_cores / 1024.0
        if s.endswith("M"):
            return float(s[:-1]) * num_cores / 1024.0
        if s.endswith("KB"):
            return float(s[:-2]) * num_cores / 1024.0 / 1024.0
        if s.endswith("K"):
            return float(s[:-1]) * num_cores / 1024.0 / 1024.0
        return float(s) * num_cores / 1024.0  # bare number → assume MB
    except (ValueError, IndexError):
        return 0.0


def parse_gpu_count_from_tres(tres_str: str) -> int:
    """Return GPU count from a TRES string. Returns 0 if none found.

    Handles two formats:
    - Pattern A (colon-delimited, tres_per_node / gres):
        "gres/gpu:N", "gres/gpu:type:N", "gpu:type:N", "gpu:N"
        Strips parenthetical suffixes: "gpu:type:10(IDX:0-9)" → 10
    - Pattern B (equals-delimited, TRES key=value):
        "cpu=2,mem=16G,gres/gpu=1" — skips "gres/gpu:type=N" entries
    Accepts comma-separated items in either format.
    """
    if not tres_str or tres_str == "N/A":
        return 0
    for item in tres_str.split(","):
        item = item.strip()
        item_lower = item.lower()
        # Pattern B: equals-delimited key=value TRES (e.g. "gres/gpu=1")
        # Skip "gres/gpu:type=N" entries (colon before the equals)
        if "=" in item and "gpu" in item_lower:
            key, _, val = item.partition("=")
            if "gpu" in key.lower() and ":" not in key:
                try:
                    return int(val.split("(")[0])
                except (ValueError, IndexError):
                    continue
        # Pattern A: colon-delimited (tres_per_node / gres / gres_used)
        # Strip parenthetical before splitting — "(IDX:0-9)" contains a colon
        # e.g. "gpu:l40s:10(IDX:0-9)" → "gpu:l40s:10"
        if "gpu" in item_lower and ":" in item:
            clean = item.split("(")[0]
            parts = clean.split(":")
            try:
                return int(parts[-1])
            except (ValueError, IndexError):
                continue
    return 0


def parse_account(account: str) -> Dict[str, Optional[str]]:
    """Parse Slurm account in format <facility>:<repo> or <facility>:<repo>@<cluster>."""
    if "@" in account:
        account_part, cluster = account.split("@", 1)
    else:
        account_part = account
        cluster = None

    if ":" in account_part:
        facility, repo = account_part.split(":", 1)
    else:
        facility = account_part
        repo = None

    return {"facility": facility, "repo": repo, "cluster": cluster, "full": account}


def parse_job_array_count(job_id: str) -> int:
    """Return the number of jobs represented by a job ID (handles array notation)."""
    match = re.search(r'_\[([^\]]+)\]$', job_id)
    if not match:
        return 1

    array_spec = match.group(1)
    total_jobs = 0

    for part in array_spec.split(','):
        part = part.strip()
        if not part:
            continue
        range_match = re.match(r'(\d+)-(\d+)(?::(\d+))?', part)
        if range_match:
            start = int(range_match.group(1))
            end = int(range_match.group(2))
            step = int(range_match.group(3)) if range_match.group(3) else 1
            if step > 0 and end >= start:
                total_jobs += (end - start) // step + 1
        elif part.isdigit():
            total_jobs += 1

    return max(total_jobs, 1)


def account_matches_filter(account: str, filter_accounts: Set[str]) -> bool:
    """Check if account's facility matches any facility in filter_accounts.

    Excludes <facility>:default@<partition> accounts — they don't count
    against AssocGrpNodeLimit.
    """
    parsed_account = parse_account(account)

    if parsed_account["repo"] and parsed_account["repo"].lower() == "default":
        return False

    account_facility = parsed_account["facility"]

    for filter_account in filter_accounts:
        parsed_filter = parse_account(filter_account)
        if account_facility == parsed_filter["facility"]:
            return True
    return False
