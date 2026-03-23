from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

from loguru import logger


def setup_logger(
    log_level: Optional[str] = None,
    log_file: Optional[str] = None,
    enable_file: bool = True,
) -> None:
    """
    Configure global logging for the application.

    Priority for log level:
      1) function argument `log_level`
      2) env var `LOG_LEVEL`
      3) default "INFO"

    File logging:
      - enabled when `enable_file=True`
      - file path from `log_file` or env `LOG_FILE` or default `./logs/app.log`
    """
    level = (log_level or os.getenv("LOG_LEVEL", "INFO")).upper()

    # Remove default handler first to avoid duplicate logs on re-init.
    logger.remove()

    # Console sink
    logger.add(
        sys.stdout,
        level=level,
        colorize=True,
        backtrace=False,
        diagnose=False,
        enqueue=True,
        format=(
            "<green>{time:YYYY-MM-DD HH:mm:ss}</green> | "
            "<level>{level: <8}</level> | "
            "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "
            "<level>{message}</level>"
        ),
    )

    if enable_file:
        file_path = log_file or os.getenv("LOG_FILE", "./logs/app.log")
        file_path_obj = Path(file_path)
        file_path_obj.parent.mkdir(parents=True, exist_ok=True)

        logger.add(
            str(file_path_obj),
            level=level,
            rotation="10 MB",
            retention="14 days",
            compression="zip",
            enqueue=True,
            backtrace=False,
            diagnose=False,
            encoding="utf-8",
            format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {name}:{function}:{line} - {message}",
        )


def get_logger():
    """
    Return configured logger instance.
    """
    return logger
