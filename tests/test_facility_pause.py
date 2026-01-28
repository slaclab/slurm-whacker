#!/usr/bin/env python3
"""
Test script for is_facility_paused function.

This script tests the detection of paused facilities by checking if the parent
account <facility>:_regular_@<partition> has GrpNodes=0.

Usage:
    python3 test_facility_pause.py [account_name]
    
Examples:
    python3 test_facility_pause.py fpd:g4sim@milano
    python3 test_facility_pause.py atlas:atlas@roma
    python3 test_facility_pause.py ad:default@ampere
"""

import sys
import os

# Add parent directory to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kill_preemptable_jobs import (
    is_facility_paused,
    get_account_limits,
    parse_account,
    setup_logger
)


def test_facility_pause(account: str):
    """Test the is_facility_paused function with a specific account."""
    print(f"\n{'='*100}")
    print(f"Testing facility pause detection for account: {account}")
    print(f"{'='*100}\n")
    
    # Parse the account to show structure
    parsed = parse_account(account)
    print("Account Structure:")
    print(f"  Full account:  {account}")
    print(f"  Facility:      {parsed['facility']}")
    print(f"  Repo:          {parsed['repo']}")
    print(f"  Cluster:       {parsed['cluster']}")
    print()
    
    # Construct parent account name
    facility = parsed['facility']
    cluster = parsed['cluster']
    if cluster:
        parent_account = f"{facility}:_regular_@{cluster}"
    else:
        parent_account = f"{facility}:_regular_"
    
    print(f"Parent Account: {parent_account}")
    print("-" * 100)
    
    # Get parent account limits
    parent_limits = get_account_limits(parent_account)
    
    if parent_limits is None:
        print(f"❌ Parent account not found: {parent_account}")
        print()
        print("This means either:")
        print("  1. The account format is incorrect")
        print("  2. The parent account doesn't exist in Slurm")
        print("  3. There's no hierarchical account structure")
        return
    
    # Display parent account limits
    print("\nParent Account Limits:")
    print(f"  Account:     {parent_limits['account']}")
    print(f"  Cluster:     {parent_limits['cluster']}")
    print(f"  GrpTRES:     {parent_limits['grp_tres']}")
    print(f"  GrpNodes:    {parent_limits['grp_nodes']}")
    print(f"  GrpCPUs:     {parent_limits['grp_cpus']}")
    print(f"  GrpMem:      {parent_limits['grp_mem_mb']} MB")
    print(f"  GrpGPUs:     {parent_limits['grp_gpus']}")
    print()
    
    # Test is_facility_paused function
    is_paused, reason = is_facility_paused(account)
    
    print("="*100)
    if is_paused:
        print(f"🛑 FACILITY IS PAUSED")
        print(f"   Reason: {reason}")
    else:
        print(f"✅ FACILITY IS ACTIVE")
        print(f"   The facility is not paused and can accept jobs")
    print("="*100)
    print()
    
    # Display interpretation
    grp_nodes = parent_limits['grp_nodes']
    print("Interpretation:")
    if grp_nodes == 0:
        print(f"  ⚠️  GrpNodes = 0 → Facility is PAUSED (queue frozen)")
        print(f"      This indicates the facility has overrun external limits")
        print(f"      No jobs from this facility can run until limits are lifted")
    elif grp_nodes > 0:
        print(f"  ✓  GrpNodes = {grp_nodes} → Facility is ACTIVE")
        print(f"      Jobs can run up to the specified node limit")
    else:
        print(f"  ⚠️  GrpNodes not set → No node restrictions")
    print()


def test_child_account(account: str):
    """Also show the child account limits for comparison."""
    print(f"\n{'='*100}")
    print(f"Child Account Limits (for reference)")
    print(f"{'='*100}\n")
    
    limits = get_account_limits(account)
    
    if limits is None:
        print(f"❌ Account not found: {account}")
        return
    
    print(f"Account:     {limits['account']}")
    print(f"Cluster:     {limits['cluster']}")
    print(f"GrpTRES:     {limits['grp_tres']}")
    print(f"GrpNodes:    {limits['grp_nodes']}")
    print(f"GrpCPUs:     {limits['grp_cpus']}")
    print(f"GrpMem:      {limits['grp_mem_mb']} MB")
    print(f"GrpGPUs:     {limits['grp_gpus']}")
    print()


def main():
    """Main function to test facility pause detection."""
    setup_logger(verbose=False)
    
    # Test accounts - use command line argument or defaults
    test_accounts = []
    
    if len(sys.argv) > 1:
        test_accounts = sys.argv[1:]
    else:
        # Default: show usage
        print("\nFacility Pause Detection Test")
        print("="*100)
        print("\nThis script tests whether a facility is paused by checking if the parent")
        print("account <facility>:_regular_@<partition> has GrpNodes=0.")
        print("\nUsage:")
        print("  python3 test_facility_pause.py <account_name>")
        print("\nExamples:")
        print("  python3 test_facility_pause.py fpd:g4sim@milano")
        print("  python3 test_facility_pause.py atlas:atlas@roma")
        print("  python3 test_facility_pause.py ad:default@ampere")
        print("\nTo manually check parent accounts:")
        print("  sacctmgr show assoc account=fpd:_regular_@milano format=Account,GrpNodes --parsable2")
        print("\nTo pause a facility:")
        print("  sacctmgr modify account fpd:_regular_@milano set GrpNodes=0")
        print("\nTo unpause a facility:")
        print("  sacctmgr modify account fpd:_regular_@milano set GrpNodes=-1")
        print()
        sys.exit(1)
    
    # Test each account
    for account in test_accounts:
        test_facility_pause(account)
        test_child_account(account)
        print("\n" + "="*100 + "\n")


if __name__ == "__main__":
    main()