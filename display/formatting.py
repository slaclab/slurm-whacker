"""Display formatting helpers: job scope tokens, memory strings."""
from typing import Optional

from helpers import parse_account, parse_memory_to_gb


def convert_memory_to_gb(mem_str: str, num_cores: int = 1) -> str:
    """Convert memory string to formatted GB string (e.g. '30.0GB'). Returns 'N/A' for empty/N/A."""
    if not mem_str or mem_str == "N/A":
        return "N/A"
    value = parse_memory_to_gb(mem_str, num_cores)
    return f"{value:.1f}GB"


def format_job_scope(
    *, account: Optional[str], user: Optional[str],
    partition: Optional[str], qos: Optional[str],
) -> Optional[str]:
    """Format a condensed job scope token: <facility>:<repo>/<user>@<partition>^<qos>."""
    if not account or not user or not partition or not qos:
        return None

    parsed = parse_account(account)
    facility = parsed.get("facility")
    repo = parsed.get("repo")

    if not facility or not repo:
        return None

    return f"{facility}:{repo}/{user}@{partition}^{qos}"


def format_account_user(*, account: Optional[str], user: Optional[str]) -> Optional[str]:
    """Format account/user shorthand: <facility>:<repo>/<user>."""
    if not account or not user:
        return None

    parsed = parse_account(account)
    facility = parsed.get("facility")
    repo = parsed.get("repo")

    if not facility or not repo:
        return None

    return f"{facility}:{repo}/{user}"


def format_partition_qos(*, partition: Optional[str], qos: Optional[str]) -> Optional[str]:
    """Format partition/qos shorthand: <partition>^<qos>."""
    if not partition or not qos:
        return None
    return f"{partition}^{qos}"
