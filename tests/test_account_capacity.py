#!/usr/bin/env python3
"""
Test script for check_account_capacity function.

Usage:
    python3 test_account_capacity.py [account_name]
    
Examples:
    python3 test_account_capacity.py ad:default@ampere
    python3 test_account_capacity.py atlas:atlas@roma
"""

import sys
from kill_preemptable_jobs import (
    check_account_capacity,
    get_account_limits,
    get_account_usage,
    setup_logger
)


def format_resource(value):
    """Format a resource value for display."""
    if value == "unlimited":
        return "unlimited"
    elif isinstance(value, float):
        return f"{value:.1f}"
    else:
        return str(value)


def test_account_capacity(account: str):
    """Test the check_account_capacity function with a specific account."""
    print(f"\n{'='*100}")
    print(f"Testing account capacity: {account}")
    print(f"{'='*100}\n")
    
    # First, get limits and usage separately for display
    limits = get_account_limits(account)
    usage = get_account_usage(account)
    
    if limits is None:
        print(f"❌ No limits found for account: {account}")
        return
    
    print("ACCOUNT LIMITS")
    print("-" * 100)
    print(f"  Account:     {limits['account']}")
    print(f"  Cluster:     {limits['cluster']}")
    print(f"  GrpTRES:     {limits['grp_tres']}")
    print(f"\nResource Limits:")
    parsed = limits['parsed_limits']
    print(f"  Max Nodes:   {parsed['nodes'] if parsed['nodes'] > 0 else 'unlimited'}")
    print(f"  Max CPUs:    {parsed['cpus'] if parsed['cpus'] > 0 else 'unlimited'}")
    print(f"  Max Memory:  {parsed['mem_gb']:.1f} GB" if parsed['mem_gb'] > 0 else "  Max Memory:  unlimited")
    print(f"  Max GPUs:    {parsed['gpus'] if parsed['gpus'] > 0 else 'unlimited'}")
    
    print(f"\n{'='*100}")
    print("CURRENT USAGE")
    print("-" * 100)
    
    if usage is None or usage['total_jobs'] == 0:
        print("  No running jobs in this account")
        print(f"  Used Nodes:  0")
        print(f"  Used CPUs:   0")
        print(f"  Used Memory: 0.0 GB")
        print(f"  Used GPUs:   0")
    else:
        print(f"  Running Jobs: {usage['total_jobs']}")
        print(f"  Used Nodes:   {usage['total_nodes']}")
        print(f"  Used CPUs:    {usage['total_cpus']}")
        print(f"  Used Memory:  {usage['total_mem_gb']:.1f} GB")
        print(f"  Used GPUs:    {usage['total_gpus']}")
    
    print(f"\n{'='*100}")
    print("CAPACITY ANALYSIS")
    print("-" * 100)
    
    # Create mock pending jobs with different resource requirements
    test_scenarios = [
        {
            "name": "Small job (1 CPU, 4GB, 0 GPU)",
            "job": {
                "job_id": "TEST_001",
                "cpus": 1,
                "mem": "4G",
                "gpus": 0,
            }
        },
        {
            "name": "Medium job (24 CPUs, 96GB, 0 GPU)",
            "job": {
                "job_id": "TEST_002",
                "cpus": 24,
                "mem": "96G",
                "gpus": 0,
            }
        },
        {
            "name": "Large job (120 CPUs, 480GB, 0 GPU)",
            "job": {
                "job_id": "TEST_003",
                "cpus": 120,
                "mem": "480G",
                "gpus": 0,
            }
        },
        {
            "name": "GPU job (8 CPUs, 64GB, 1 GPU)",
            "job": {
                "job_id": "TEST_004",
                "cpus": 8,
                "mem": "64G",
                "gpus": 1,
            }
        },
        {
            "name": "Multi-GPU job (16 CPUs, 128GB, 4 GPUs)",
            "job": {
                "job_id": "TEST_005",
                "cpus": 16,
                "mem": "128G",
                "gpus": 4,
            }
        },
    ]
    
    print("\nTesting various job scenarios:\n")
    
    for scenario in test_scenarios:
        name = scenario["name"]
        job = scenario["job"]
        
        capacity = check_account_capacity(account, job)
        
        status = "✓ CAN RUN" if capacity["has_capacity"] else "✗ BLOCKED"
        print(f"{status} - {name}")
        
        if not capacity["has_capacity"]:
            print(f"         Reason: {capacity['reason']}")
            print(f"         Blocking resources: {', '.join(capacity['blocking_resources'])}")
            
            req = capacity["required"]
            avail = capacity["available"]
            
            # Show what's blocking
            for res in capacity["blocking_resources"]:
                if res == "nodes":
                    print(f"           • Nodes: need {req['nodes']}, available {format_resource(avail['nodes'])}")
                elif res == "cpus":
                    print(f"           • CPUs: need {req['cpus']}, available {format_resource(avail['cpus'])}")
                elif res == "memory":
                    print(f"           • Memory: need {req['mem_gb']:.1f}GB, available {format_resource(avail['mem_gb'])}GB")
                elif res == "gpus":
                    print(f"           • GPUs: need {req['gpus']}, available {format_resource(avail['gpus'])}")
        
        print()
    
    # Summary
    print("=" * 100)
    print("AVAILABLE CAPACITY SUMMARY")
    print("-" * 100)
    
    # Use a simple test job to get current availability
    test_job = {"job_id": "TEST", "cpus": 0, "mem": "0G", "gpus": 0}
    capacity = check_account_capacity(account, test_job)
    avail = capacity["available"]
    
    print(f"  Available Nodes:  {format_resource(avail['nodes'])}")
    print(f"  Available CPUs:   {format_resource(avail['cpus'])}")
    print(f"  Available Memory: {format_resource(avail['mem_gb'])} GB")
    print(f"  Available GPUs:   {format_resource(avail['gpus'])}")
    print()


def main():
    """Main function to test account capacity."""
    setup_logger(verbose=False)
    
    # Test accounts - use command line argument or defaults
    test_accounts = []
    
    if len(sys.argv) > 1:
        test_accounts = sys.argv[1:]
    else:
        # Default: show usage
        print("\nNo account specified. Please provide an account name.")
        print("\nUsage:")
        print("  python3 test_account_capacity.py <account_name>")
        print("\nExamples:")
        print("  python3 test_account_capacity.py ad:default@ampere")
        print("  python3 test_account_capacity.py atlas:atlas@roma")
        print("  python3 test_account_capacity.py ad:beamphysics@milano")
        print("\nTo find accounts with limits, try:")
        print("  sacctmgr show assoc format=Account,GrpTRES --parsable2 | grep -v '^.*||$' | head")
        print()
        sys.exit(1)
    
    print("\n" + "="*100)
    print("SLURM ACCOUNT CAPACITY TEST")
    print("="*100)
    
    for account in test_accounts:
        test_account_capacity(account)
    
    print("="*100)
    print("Test completed!")
    print("="*100 + "\n")


if __name__ == "__main__":
    main()