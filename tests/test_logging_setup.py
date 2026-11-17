from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from cleanname.logging_setup import LOGGER_NAME, setup_logging


@pytest.fixture(autouse=True)
def _clean_logger() -> Iterator[None]:
    yield
    logger = logging.getLogger(LOGGER_NAME)
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()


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
    assert len(first) - baseline == 2
    assert len(logger.handlers) == len(first)
