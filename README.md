# Slurm Whacker

A Python tool to manage preemptable Slurm jobs that are blocking pending jobs due to `AssocGrpNodeLimit` constraints.

## Overview

This script identifies pending jobs blocked by `AssocGrpNodeLimit` and finds preemptable jobs running on nodes used by the same accounts. It then kills the lowest-priority preemptable jobs to free up resources.

This script is an interim fix whilst we work on a more permanent solution with SchedMD whereby `AssocGrpNodeLimit` blocked jobs do not appear to preempt jobs even though they should.

**Slurm Account Name Format**: Accounts are expected in format `<facility>:<repo>` or `<facility>:<repo>@<cluster>` (e.g., `fpd:g4sim@milano`).

## Features

- 🔍 Identifies pending jobs blocked by `AssocGrpNodeLimit`
- 🎯 Finds preemptable jobs on nodes where the pending job's facility already have running jobs
- 📊 Kills lowest priority first, then prefers 'default' repos
- 🔒 Dry-run mode for safe testing

## Requirements

- Python 3.9+
- Slurm workload manager (with `squeue`, `scontrol`, and `scancel` commands)
- Access permissions to query and cancel Slurm jobs

## Setup

### Quick Start

Use the provided Makefile to set up everything automatically:

```bash
# Create virtual environment and install dependencies
make

# Or explicitly:
make dev
```

## Usage

### Using Make (Recommended)

```bash
# Dry-run mode (safe - shows what would be done)
# Default: facility matching
make dry-run

# Dry-run with verbose logging
make dry-run-verbose

# Actually kill jobs (facility matching - default)
make run

# Run with verbose logging
make run-verbose

# Show all available commands
make help
```

### Direct Python Usage

```bash
# Activate virtual environment first
source venv/bin/activate

# Show help
python kill_preemptable_jobs.py --help

# Dry-run mode (default: facility matching)
python kill_preemptable_jobs.py --dry-run

# Dry-run with verbose logging (default: facility matching)
python kill_preemptable_jobs.py --dry-run --verbose

# Actually kill jobs (default: facility matching)
python kill_preemptable_jobs.py

# Kill jobs with verbose logging (default: facility matching)
python kill_preemptable_jobs.py --verbose
```

## Command Line Options

- `--dry-run`: Show what would be done without actually killing jobs
- `--verbose` / `-v`: Enable verbose debug logging

## How It Works

1. **Query Pending Jobs**: Finds all pending non-preemptable jobs with `AssocGrpNodeLimit` reason
2. **Identify Accounts**: Extracts the accounts associated with these blocked jobs
3. **Extract Facilities**: Determines which facilities are affected
4. **Find Occupied Nodes**: Locates all nodes currently used by these facilities
5. **Locate Preemptable Jobs**: Finds all running preemptable jobs on those nodes
6. **Sort by Priority**: Orders jobs by priority (lowest first), then prefers 'default' repos
7. **Kill Jobs**: Cancels preemptable jobs starting with the lowest priority

## Makefile Targets

### Setup
- `make` or `make venv` - Create virtual environment and install dependencies
- `make install` - Install/update dependencies in existing venv

### Dry-run (Safe Testing)
- `make dry-run` - Run in dry-run mode with facility matching (default)
- `make dry-run-verbose` - Run in dry-run mode with debug logging (facility)
- `make dry-run-full-account` - Run in dry-run mode with full account matching
- `make dry-run-full-account-verbose` - Run in dry-run mode with full account matching & verbose

### Execute (Will Kill Jobs)
- `make run` - Run with facility matching and kill jobs (default)
- `make run-verbose` - Run with facility matching & verbose logging
- `make run-full-account` - Run with full account matching and kill jobs (narrower scope)
- `make run-full-account-verbose` - Run with full account matching & verbose logging

### Maintenance
- `make clean` - Remove virtual environment and cache files
- `make help` - Show help message

## Development

### Project Structure

```
slurm-whacker/
├── kill_preemptable_jobs.py  # Main script
├── requirements.txt           # Python dependencies
├── Makefile                   # Build automation
├── README.md                  # This file
├── CHANGELOG.md               # Version history
├── QUICK_REFERENCE.md         # Quick usage guide
└── TESTING.md                 # Testing guide
```

### Dependencies

- **click** (>=8.0.4,<8.1.0) - Command line interface framework
- **loguru** (>=0.7.0) - Beautiful logging with colors
- **python-hostlist** (>=1.21) - Slurm hostlist parsing for performance optimization

### Cleaning Up

```bash
# Remove virtual environment and cache files
make clean
```

## Safety Notes

- ⚠️ **Always use `--dry-run` first** to see what will be affected
- 🏢 **Facility matching is the default** - this affects all repos in the facility
- Only preemptable jobs (QoS "preemptable") will be targeted
- Jobs are killed in priority order (lowest priority first), with 'default' repos preferred
- 'default' repos are killed before other repos at the same priority level
- Failed cancellations are logged but don't stop the process

## License

This tool is provided as-is for managing Slurm workloads.

## Contributing

Feel free to submit issues or pull requests for improvements.
