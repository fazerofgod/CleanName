from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import logging  # noqa: E402
from collections.abc import Iterator  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path) -> Iterator[Path]:
    """Point CLEANNAME_HOME at a temporary folder for the whole test.

    Set through ``os.environ`` rather than the ``monkeypatch`` fixture on purpose: several tests call
    ``monkeypatch.undo()`` to restore what they patched, which would also undo a ``setenv`` made here
    and let the rest of the test (and the worker threads it started) write into the REAL home.
    """
    home = tmp_path / "cleanname_home"
    previous = os.environ.get("CLEANNAME_HOME")
    os.environ["CLEANNAME_HOME"] = str(home)
    try:
        yield home
    finally:
        if previous is None:
            os.environ.pop("CLEANNAME_HOME", None)
        else:
            os.environ["CLEANNAME_HOME"] = previous


@pytest.fixture(autouse=True)
def _no_second_opinion(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the shared parser deterministic: the optional neurelease cross-check is tested explicitly."""
    monkeypatch.setattr("cleanname.core.parsing._make_second_opinion", lambda: None)


@pytest.fixture(autouse=True)
def _restore_app_logger() -> Iterator[None]:
    """Save/restore handlers, level and propagate of the "cleanname" logger for every test."""
    logger = logging.getLogger("cleanname")
    saved_handlers = list(logger.handlers)
    saved_level = logger.level
    saved_propagate = logger.propagate
    yield
    for h in list(logger.handlers):
        logger.removeHandler(h)
        if h not in saved_handlers:
            h.close()
    for h in saved_handlers:
        logger.addHandler(h)
    logger.setLevel(saved_level)
    logger.propagate = saved_propagate


@pytest.fixture(autouse=True)
def qt_thread_warnings() -> Iterator[list[str]]:
    """Capture Qt messages; fail the test on any thread-affinity warning (e.g. killTimer from another thread)."""
    from PySide6.QtCore import qInstallMessageHandler

    messages: list[str] = []

    def handler(_mode, _context, message: str) -> None:
        messages.append(message)

    previous = qInstallMessageHandler(handler)
    try:
        yield messages
    finally:
        qInstallMessageHandler(previous)
    bad = [m for m in messages if "another thread" in m or "killTimer" in m or "startTimer" in m]
    assert not bad, f"Qt thread-affinity warnings: {bad}"


@pytest.fixture(autouse=True)
def _synchronous_volume_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shortcut availability is checked inline (no background thread) unless a test opts out."""
    from cleanname.ui.workers import VolumeMonitor

    monkeypatch.setattr(VolumeMonitor, "synchronous", True)
    monkeypatch.setattr(VolumeMonitor, "WATCH_DIR", None)  # tests never watch /Volumes


@pytest.fixture(autouse=True)
def _parse_memo_isolated(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Empty in-memory parse cache before each test and no process pool (the pool test opts in)."""
    from cleanname.core.parsing import memo

    memo.reset()
    monkeypatch.setattr(memo, "PARALLEL_ENABLED", False)
    yield
    memo.shutdown_pool()
    memo.reset()


@pytest.fixture
def tick_all(monkeypatch: pytest.MonkeyPatch) -> None:
    """The user ticks every file the first time it is listed (nothing is checked by default)."""
    from dataclasses import replace

    from cleanname.core.session import Session
    from cleanname.core.user_edits import SavedEdit

    def ticking(real):
        def load(self, items) -> None:
            items = list(items)
            seen = self.__dict__.setdefault("_ticked", set())
            for item in items:
                if not item.is_dir and item.source not in seen:
                    seen.add(item.source)
                    saved = self.edits_store.get(item.source) or SavedEdit()
                    self.edits_store.edits[str(item.source)] = replace(saved, checked=True)
            real(self, items)
        return load

    for name in ("_load_edits", "_restore_edits"):
        monkeypatch.setattr(Session, name, ticking(getattr(Session, name)))
