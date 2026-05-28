"""
src/utils/logging.py
=====================
Centralised logging setup using loguru.
- Structured JSON logs for CI/CD / ingestion
- Pretty console output for interactive runs
- Per-run log files in logs/runs/
- Resource-scoped context binding
"""

import sys
from pathlib import Path
from typing import Optional

from loguru import logger


def configure_logging(
    log_level: str = "INFO",
    log_dir: str = "logs",
    run_id: Optional[str] = None,
    json_logs: bool = False,
) -> None:
    """
    Configure loguru for the migration run.

    Args:
        log_level: Minimum log level (DEBUG / INFO / WARNING / ERROR).
        log_dir:   Directory where log files are written.
        run_id:    Migration run identifier injected into every log record.
        json_logs: Emit JSON lines (useful for log aggregators like Loki/ELK).
    """
    logger.remove()  # Remove default handler

    # ── Console ──────────────────────────────────────────────────────────────
    fmt_console = (
        "<green>{time:YYYY-MM-DD HH:mm:ss}</green> | "
        "<level>{level: <8}</level> | "
        "<cyan>{extra[run_id]}</cyan> | "
        "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> | "
        "<level>{message}</level>"
    )
    logger.add(
        sys.stderr,
        level=log_level,
        format=fmt_console,
        colorize=True,
    )

    # ── File (plain text) ────────────────────────────────────────────────────
    log_path = Path(log_dir) / "runs"
    log_path.mkdir(parents=True, exist_ok=True)
    run_tag = run_id or "default"

    if json_logs:
        logger.add(
            log_path / f"{run_tag}.jsonl",
            level=log_level,
            serialize=True,  # loguru's built-in JSON serialisation
            rotation="100 MB",
            retention="30 days",
        )
    else:
        logger.add(
            log_path / f"{run_tag}.log",
            level=log_level,
            rotation="100 MB",
            retention="30 days",
            backtrace=True,
            diagnose=True,
        )

    # Bind run_id to every record
    logger.configure(extra={"run_id": run_id or "N/A"})


def get_logger(name: str):
    """
    Return a logger bound to a component name.

    Usage::

        from src.utils.logging import get_logger
        log = get_logger(__name__)
        log.info("Starting cluster migration")
    """
    return logger.bind(component=name)
