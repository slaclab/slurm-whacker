#!/usr/bin/env python3
"""
Test script for pending jobs summary function.

This script demonstrates how to use display_pending_jobs_summary() to show
aggregated statistics of pending jobs by facility including total CPUs, memory,
and GPUs requested.

Usage:
    python3 test_pending_summary.py
"""

import sys
from kill_preemptable_jobs import (
    get_pending_jobs_with_assocgrpnodelimit,
    display_pending_jobs_table,
    display_pending_jobs_summary,
    setup_logger,
)


def main():
    # Setup logging
    setup_logger(verbose=True)
    
    print("Fetching pending jobs with AssocGrpNodeLimit...")
    
    # Get pending jobs
    pending_jobs = get_pending_jobs_with_assocgrpnodelimit()
    
    if not pending_jobs:
        print("No pending jobs with AssocGrpNodeLimit found.")
        return 0
    
    print(f"\nFound {len(pending_jobs)} pending jobs\n")
    
    # Display the detailed table
    print("=" * 80)
    print("DETAILED PENDING JOBS TABLE")
    print("=" * 80)
    display_pending_jobs_table(pending_jobs)
    
    # Display the summary
    display_pending_jobs_summary(pending_jobs)
    
    return 0


if __name__ == "__main__":
    sys.exit(main())