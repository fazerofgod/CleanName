from __future__ import annotations

import logging
from pathlib import Path

from cleanname.logging_setup import LOGGER_NAME, setup_logging


def test_log_file_created_under_home(tmp_path: Path) -> None:
    path = setup_logging()
    logging.getLogger("cleanname.test").info("hello")
    for h in logging.getLogger(LOGGER_NAME).handlers:
        h.flush()
    assert path == tmp_path / "cleanname_home" / "logs" / "cleanname.log"
    assert "hello" in path.read_text()


def test_idempotent() -> None:
    logger = logging.getLogger(LOGGER_NAME)
    baseline = len(logger.handlers)
    setup_logging()
    first = list(logger.handlers)
    setup_logging()
    assert len(first) - baseline == 3  # cleanname.log, stderr, error.log
    assert len(logger.handlers) == len(first)
