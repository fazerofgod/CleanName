"""Logging configuration for CleanName."""

from __future__ import annotations

import logging
import platform
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from cleanname.core.config import logs_dir

LOGGER_NAME = "cleanname"
_MARKER = "_cleanname_handler"
_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_ERROR_FORMAT = "%(asctime)s %(levelname)s %(name)s [%(threadName)s]: %(message)s"
ERROR_LOG_NAME = "error.log"


class _QtThreadName(logging.Filter):
    """Python names the threads started by Qt "Dummy-N": show the QThread object name instead."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.threadName and record.threadName.startswith("Dummy-"):
            try:
                from PySide6.QtCore import QThread

                name = QThread.currentThread().objectName()
            except Exception:  # noqa: BLE001 - a log line must never fail
                name = ""
            if name:
                record.threadName = name
        return True


def error_log_path() -> Path:
    """The file that receives every warning, error and crash dump (next to cleanname.log)."""
    return logs_dir() / ERROR_LOG_NAME


def setup_logging(level: int = logging.INFO) -> Path:
    """Configure the "cleanname" logger (idempotent) and return the log file path."""
    log_dir = logs_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "cleanname.log"

    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False

    # Replace our own handlers so a changed CLEANNAME_HOME is honoured and nothing is duplicated.
    for handler in list(logger.handlers):
        if getattr(handler, _MARKER, False):
            logger.removeHandler(handler)
            handler.close()

    formatter = logging.Formatter(_FORMAT)
    file_handler = RotatingFileHandler(
        log_file, maxBytes=1_000_000, backupCount=5, encoding="utf-8"
    )
    stream_handler = logging.StreamHandler(sys.stderr)
    error_handler = RotatingFileHandler(
        log_dir / ERROR_LOG_NAME, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    error_handler.setLevel(logging.WARNING)
    error_handler.addFilter(_QtThreadName())
    error_handler.setFormatter(logging.Formatter(_ERROR_FORMAT))
    for handler in (file_handler, stream_handler):
        handler.setFormatter(formatter)
    for handler in (file_handler, stream_handler, error_handler):
        setattr(handler, _MARKER, True)
        logger.addHandler(handler)
    return log_file


def log_session_start(version: str, qt_version: str = "") -> None:
    """One INFO line in cleanname.log (versions) and a separator line in error.log."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.info("CleanName %s, Python %s, Qt %s", version, platform.python_version(), qt_version or "n/a")
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    for handler in logger.handlers:
        if isinstance(handler, RotatingFileHandler) and handler.level == logging.WARNING:
            handler.acquire()
            try:
                if handler.stream is None:
                    handler.stream = handler._open()
                handler.stream.write(f"=== session start {stamp} v{version} ===\n")
                handler.flush()
            finally:
                handler.release()
