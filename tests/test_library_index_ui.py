"""IndexWorker and MainWindow.reindex_shortcuts: own thread, UI never busy, clean shutdown."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QThread

from cleanname.core.config import Settings
from cleanname.core.library_index import LibraryIndex
from cleanname.ui.main_window import MainWindow
from cleanname.ui.workers import IndexWorker, WorkerThread
from helpers import make_tree, wait_worker


@pytest.fixture
def shortcuts(tmp_path: Path) -> list[Path]:
    roots = []
    for name in ("one", "two"):
        root = tmp_path / name
        make_tree(root, [f"{name}/a.mkv", f"{name}/sub/b.mkv"])
        roots.append(root)
    return roots


def test_index_worker_runs_on_its_own_thread(qtbot, tmp_path: Path, shortcuts: list[Path]) -> None:
    index = LibraryIndex(tmp_path / "i.sqlite")
    worker = IndexWorker(index)
    runner = WorkerThread(worker, None, "test-index")
    results, ends = [], []
    worker.shortcut_indexed.connect(results.append)
    worker.finished.connect(ends.append)
    try:
        with wait_worker(qtbot, worker.finished):
            worker.index([str(s) for s in shortcuts])
        assert [r.shortcut for r in results] == [str(s) for s in shortcuts]
        assert all(r.complete and r.diff.baseline for r in results) and ends == [False]
        assert worker.thread() is runner.thread and runner.thread is not QThread.currentThread()
    finally:
        runner.stop()
        index.close()
    assert not runner.thread.isRunning()


def test_window_reindex_does_not_set_busy(qtbot, shortcuts: list[Path]) -> None:
    window = MainWindow(Settings())
    qtbot.addWidget(window)
    window.session.set_bookmarks(shortcuts)
    seen: list[bool] = []
    window._index_worker.progress.connect(lambda *_a: seen.append(window.is_busy))
    got: list = []
    window.reindex_finished.connect(got.append)
    with wait_worker(qtbot, window.reindex_finished):
        window.reindex_shortcuts()
        assert not window.is_busy
    qtbot.waitUntil(lambda: bool(got), timeout=10000)
    assert [r.complete for r in got[0]] == [True, True] and not window.is_busy
    assert not any(seen)
    # a second pass finds nothing new; the window stays usable
    got.clear()
    with wait_worker(qtbot, window.reindex_finished):
        window.reindex_shortcuts([str(shortcuts[0])])
    qtbot.waitUntil(lambda: bool(got), timeout=10000)
    assert got[0][0].diff.empty and not got[0][0].diff.baseline


def test_window_reindex_with_no_shortcut_and_clean_shutdown(qtbot) -> None:
    window = MainWindow(Settings())
    qtbot.addWidget(window)
    got: list = []
    window.reindex_finished.connect(got.append)
    window.reindex_shortcuts()
    assert got == [[]]
    window.shutdown()
    window.shutdown()  # idempotent
    assert not window._index_runner.thread.isRunning()
