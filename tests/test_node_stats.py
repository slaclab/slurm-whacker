#!/usr/bin/env python3
"""
Test script for node statistics functions.

This script demonstrates how to use get_node_job_statistics() and 
display_node_job_statistics() to show per-node resource usage including
free/available CPUs, memory, and GPUs.

Usage:
    python3 test_node_stats.py [node1,node2,...]
    
    If no nodes specified, will query all nodes from sinfo.
"""

import sys
from kill_preemptable_jobs import (
    get_node_job_statistics,
    display_node_job_statistics,
    run_command,
    setup_logger,
)


def get_all_nodes():
    """Get all node names from sinfo."""
    cmd = ["sinfo", "-N", "-h", "-o", "%N"]
    output = run_command(cmd)
    if not output:
        return set()
    
    nodes = set()
    for line in output.split("\n"):
        node = line.strip()
        if node:
            nodes.add(node)
    return nodes


def main():
    # Setup logging
    setup_logger(verbose=True)
    
    # Get nodes to analyze
    if len(sys.argv) > 1:
        # Use nodes from command line
        nodes = set(sys.argv[1].split(","))
        print(f"Analyzing specified nodes: {', '.join(sorted(nodes))}")
    else:
        # Get all nodes
        nodes = get_all_nodes()
        print(f"Analyzing all nodes ({len(nodes)} total)")
    
    if not nodes:
        print("No nodes found to analyze")
        return 1
    
    # Get statistics
    print("\nCollecting node statistics...")
    node_stats = get_node_job_statistics(nodes)
    
    if not node_stats:
        print("No statistics collected")
        return 1
    
    # Display statistics
    display_node_job_statistics(node_stats)
    
    return 0


if __name__ == "__main__":
    sys.exit(main())