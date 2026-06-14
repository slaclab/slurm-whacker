"""Slurm command execution: run_command, kill_job, SlurmCommandError."""
import subprocess
from typing import List

from loguru import logger

from logging_utils import trace_log


class SlurmCommandError(Exception):
    """Raised when a Slurm CLI command fails or times out."""


def run_command(cmd: List[str], timeout: int = 30) -> str:
    """Execute a shell command and return its output."""
    try:
        trace_log(f"Running command: {' '.join(cmd)}")
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            check=True,
            timeout=timeout,
        )
        return result.stdout.strip()
    except subprocess.TimeoutExpired:
        raise SlurmCommandError(f"{cmd[0]} timed out after {timeout}s")
    except subprocess.CalledProcessError as e:
        raise SlurmCommandError(e.stderr.strip() if e.stderr else str(e))
    except FileNotFoundError:
        raise SlurmCommandError(f"{cmd[0]} not found — is Slurm installed and in PATH?")


def kill_job(job_id: str) -> bool:
    """Kill a Slurm job. Returns True on success, False on failure."""
    cmd = ["scancel", job_id]
    try:
        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        return True
    except subprocess.CalledProcessError as e:
        stderr_msg = e.stderr.decode() if e.stderr else "Unknown error"
        logger.error(f"Failed to cancel job {job_id}: {stderr_msg}")
        return False
