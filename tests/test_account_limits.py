#!/usr/bin/env python3
"""
Test script for get_account_limits function.

Usage:
    python3 test_account_limits.py [account_name]
    
Examples:
    python3 test_account_limits.py ad:default@ampere
    python3 test_account_limits.py atlas:atlas@roma
"""

import sys
from kill_preemptable_jobs import get_account_limits, setup_logger

def test_account_limits(account: str):
    """Test the get_account_limits function with a specific account."""
    print(f"\n{'='*80}")
    print(f"Testing account: {account}")
    print(f"{'='*80}\n")
    
    limits = get_account_limits(account)
    
    if limits is None:
        print(f"❌ No limits found for account: {account}")
        return
    
    print(f"✓ Account limits retrieved successfully!\n")
    
    # Display raw fields
    print("Raw Fields:")
    print(f"  Account:     {limits['account']}")
    print(f"  Cluster:     {limits['cluster']}")
    print(f"  GrpTRES:     {limits['grp_tres']}")
    print(f"  GrpNodes:    {limits['grp_nodes']}")
    print(f"  GrpCPUs:     {limits['grp_cpus']}")
    print(f"  GrpMem:      {limits['grp_mem_mb']} MB")
    print(f"  MaxTRES:     {limits['max_tres']}")
    print(f"  MaxNodes:    {limits['max_nodes']}")
    print(f"  MaxCPUs:     {limits['max_cpus']}")
    
    # Display parsed limits
    print(f"\nParsed Resource Limits:")
    parsed = limits['parsed_limits']
    print(f"  Nodes:       {parsed['nodes']}")
    print(f"  CPUs:        {parsed['cpus']}")
    print(f"  Memory:      {parsed['mem_gb']:.2f} GB")
    print(f"  GPUs:        {parsed['gpus']}")
    
    # Display computed fields
    print(f"\nComputed Fields:")
    print(f"  GrpMemGB:    {limits['grp_mem_gb']:.2f} GB")
    print(f"  GrpGPUs:     {limits['grp_gpus']}")
    print()

def main():
    """Main function to test account limits."""
    setup_logger(verbose=True)
    
    # Test accounts - use command line argument or defaults
    test_accounts = []
    
    if len(sys.argv) > 1:
        test_accounts = sys.argv[1:]
    else:
        # Default test accounts
        test_accounts = [
            "ad:default@ampere",
            "ad:beamphysics@milano",
            "atlas:atlas@ampere",
            "cryoem:ce00@ada",
        ]
    
    print("\n" + "="*80)
    print("SLURM ACCOUNT LIMITS TEST")
    print("="*80)
    
    for account in test_accounts:
        test_account_limits(account)
    
    print("="*80)
    print("Test completed!")
    print("="*80 + "\n")

if __name__ == "__main__":
    main()