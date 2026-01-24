#!/usr/bin/env python3
"""
Test script for get_account_usage function.

Usage:
    python3 test_account_usage.py [account_name]
    
Examples:
    python3 test_account_usage.py ad:default@ampere
    python3 test_account_usage.py atlas:atlas@roma
    python3 test_account_usage.py kipac:kipac@ada
"""

import sys
from kill_preemptable_jobs import get_account_usage, setup_logger


def format_bytes(bytes_val):
    """Format bytes as human-readable string."""
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if bytes_val < 1024.0:
            return f"{bytes_val:.2f} {unit}"
        bytes_val /= 1024.0
    return f"{bytes_val:.2f} PB"


def test_account_usage(account: str):
    """Test the get_account_usage function with a specific account."""
    print(f"\n{'='*80}")
    print(f"Testing account usage: {account}")
    print(f"{'='*80}\n")
    
    usage = get_account_usage(account)
    
    if usage is None:
        print(f"❌ No running jobs found for account: {account}")
        return
    
    print(f"✓ Account usage retrieved successfully!\n")
    
    # Display summary
    print("="*80)
    print("SUMMARY")
    print("="*80)
    print(f"  Account:       {usage['account']}")
    print(f"  Total Jobs:    {usage['total_jobs']}")
    print(f"  Total CPUs:    {usage['total_cpus']}")
    print(f"  Total Memory:  {usage['total_mem_gb']:.2f} GB")
    print(f"  Total GPUs:    {usage['total_gpus']}")
    print(f"  Total Nodes:   {usage['total_nodes']}")
    
    if usage['nodes']:
        nodes_str = ', '.join(usage['nodes'][:5])
        if len(usage['nodes']) > 5:
            nodes_str += f", ... ({len(usage['nodes'])-5} more)"
        print(f"  Nodes:         {nodes_str}")
    
    # Display per-job details
    print(f"\n{'='*80}")
    print("JOB DETAILS")
    print("="*80)
    print(f"{'Job ID':<12} {'User':<12} {'QoS':<15} {'CPUs':>6} {'Memory':>10} {'GPUs':>5} {'Nodes':>6}")
    print("-"*80)
    
    for job in usage['jobs']:
        print(
            f"{job['job_id']:<12} "
            f"{job['user']:<12} "
            f"{job['qos']:<15} "
            f"{job['cpus']:>6} "
            f"{job['mem_gb']:>9.1f}G "
            f"{job['gpus']:>5} "
            f"{job['node_count']:>6}"
        )
    
    # Display resource breakdown by QoS
    print(f"\n{'='*80}")
    print("RESOURCE BREAKDOWN BY QoS")
    print("="*80)
    
    qos_stats = {}
    for job in usage['jobs']:
        qos = job['qos']
        if qos not in qos_stats:
            qos_stats[qos] = {
                'jobs': 0,
                'cpus': 0,
                'mem_gb': 0.0,
                'gpus': 0,
            }
        qos_stats[qos]['jobs'] += 1
        qos_stats[qos]['cpus'] += job['cpus']
        qos_stats[qos]['mem_gb'] += job['mem_gb']
        qos_stats[qos]['gpus'] += job['gpus']
    
    print(f"{'QoS':<15} {'Jobs':>6} {'CPUs':>8} {'Memory':>12} {'GPUs':>6}")
    print("-"*80)
    for qos, stats in sorted(qos_stats.items()):
        print(
            f"{qos:<15} "
            f"{stats['jobs']:>6} "
            f"{stats['cpus']:>8} "
            f"{stats['mem_gb']:>11.1f}G "
            f"{stats['gpus']:>6}"
        )
    
    # Display resource breakdown by user
    print(f"\n{'='*80}")
    print("RESOURCE BREAKDOWN BY USER")
    print("="*80)
    
    user_stats = {}
    for job in usage['jobs']:
        user = job['user']
        if user not in user_stats:
            user_stats[user] = {
                'jobs': 0,
                'cpus': 0,
                'mem_gb': 0.0,
                'gpus': 0,
            }
        user_stats[user]['jobs'] += 1
        user_stats[user]['cpus'] += job['cpus']
        user_stats[user]['mem_gb'] += job['mem_gb']
        user_stats[user]['gpus'] += job['gpus']
    
    print(f"{'User':<15} {'Jobs':>6} {'CPUs':>8} {'Memory':>12} {'GPUs':>6}")
    print("-"*80)
    for user, stats in sorted(user_stats.items(), key=lambda x: x[1]['cpus'], reverse=True):
        print(
            f"{user:<15} "
            f"{stats['jobs']:>6} "
            f"{stats['cpus']:>8} "
            f"{stats['mem_gb']:>11.1f}G "
            f"{stats['gpus']:>6}"
        )
    
    print()


def main():
    """Main function to test account usage."""
    setup_logger(verbose=False)
    
    # Test accounts - use command line argument or defaults
    test_accounts = []
    
    if len(sys.argv) > 1:
        test_accounts = sys.argv[1:]
    else:
        # Default test accounts - find some accounts with running jobs
        print("\nNo account specified. Please provide an account name.")
        print("\nUsage:")
        print("  python3 test_account_usage.py <account_name>")
        print("\nExamples:")
        print("  python3 test_account_usage.py ad:default@ampere")
        print("  python3 test_account_usage.py atlas:atlas@roma")
        print("  python3 test_account_usage.py kipac:kipac@ada")
        print("\nTo find accounts with running jobs, try:")
        print("  squeue --states=RUNNING --format='%a' --noheader | sort -u")
        print()
        sys.exit(1)
    
    print("\n" + "="*80)
    print("SLURM ACCOUNT USAGE TEST")
    print("="*80)
    
    for account in test_accounts:
        test_account_usage(account)
    
    print("="*80)
    print("Test completed!")
    print("="*80 + "\n")


if __name__ == "__main__":
    main()