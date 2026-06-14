"""Shared logging utilities: VERBOSITY global, log helpers, setup_logger."""
import sys
from loguru import logger

VERBOSITY = 0


def is_verbose() -> bool:
    """Return True when verbosity >= 1 (tables and summaries visible)."""
    return VERBOSITY >= 1


def is_debug() -> bool:
    """Return True when verbosity >= 2 (detailed analysis logs visible)."""
    return VERBOSITY >= 2


def is_trace() -> bool:
    """Return True when verbosity >= 3 (command execution logs visible)."""
    return VERBOSITY >= 3


def verbose_log(message: str) -> None:
    """Log at DEBUG level for high-level verbose output (-v). Visible at verbosity >= 1."""
    if VERBOSITY >= 1:
        logger.debug(message)


def debug_log(message: str) -> None:
    """Log at DEBUG level for detailed analysis output (-vv). Visible at verbosity >= 2."""
    if VERBOSITY >= 2:
        logger.debug(message)


def trace_log(message: str) -> None:
    """Log at TRACE level for command-execution details (-vvv). Visible at verbosity >= 3."""
    if VERBOSITY >= 3:
        logger.trace(message)


def setup_logger(verbosity: int = 0):
    """Configure loguru logger based on verbosity level."""
    global VERBOSITY
    VERBOSITY = verbosity

    logger.remove()

    if verbosity >= 3:
        log_level = "TRACE"
    elif verbosity >= 1:
        log_level = "DEBUG"
    else:
        log_level = "INFO"

    is_interactive = sys.stderr.isatty()

    if is_interactive:
        logger.level("TRACE", color="<dim><white>")
        logger.level("DEBUG", color="<dim><cyan>")
        logger.level("INFO", color="<white>")
        logger.level("WARNING", color="<yellow>")
        logger.level("ERROR", color="<red>")
        logger.level("CRITICAL", color="<bold><red>")
        log_format = (
            "<cyan>{time:YYYY-MM-DDTHH:mm:ssZ}</cyan> | "
            "<level>{level: <8}</level> | "
            "<level>{message}</level>"
        )
    else:
        log_format = "{time:YYYY-MM-DDTHH:mm:ssZ} | {level: <8} | {message}"

    logger.add(sys.stderr, format=log_format, level=log_level, colorize=is_interactive)
