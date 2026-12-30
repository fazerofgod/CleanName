"""Verify / cache / add finish before the plan check; the window checks the plan in the background."""

from __future__ import annotations

from pathlib import Path

from cleanname.core.config import Settings
from cleanname.core.session import Session
from cleanname.ui.main_window import MainWindow
from helpers import wait_worker
import pytest

pytestmark = pytest.mark.usefixtures("tick_all")

DUNE = "Dune.2021.2160p.BluRay-GRP"


def _lib(root: Path, name: str) -> Path:
    folder = root / name / DUNE
    folder.mkdir(parents=True)
    (folder / f"{DUNE}.mkv").write_bytes(b"x")
    return root / name


def _window(qtbot, tmp_path: Path, shortcuts: list[Path], name: str = "ui") -> MainWindow:
    win = MainWindow(Settings(bookmarks=[str(p) for p in shortcuts]), state_path=tmp_path / f"{name}.json",
                     shortcut_state_file=tmp_path / f"{name}_sc.json")
    qtbot.addWidget(win)
    return win


def _record_plan_checks(win: MainWindow, monkeypatch) -> tuple[list[int], list[int]]:
    """(plan checks so far at each ``finished``, plan checks started in all)."""
    calls: list[int] = []
    at_finished: list[int] = []
    real = Session.refresh_plan

    def recording(self, **kwargs):
        calls.append(1)
        return real(self, **kwargs)

    monkeypatch.setattr(Session, "refresh_plan", recording)
    win.worker.finished.connect(lambda _c: at_finished.append(len(calls)))  # direct: worker thread
    return at_finished, calls


def _plan_then_apply_enabled(win: MainWindow, qtbot, calls: list[int], *, button: bool = True) -> None:
    qtbot.waitUntil(lambda: not win._plan_stale and bool(calls), timeout=30000)
    assert win.session.pending_count > 0
    if button:  # (the button counts the source on screen only)
        assert win.apply_button.isEnabled()


def test_verify_finishes_before_the_plan_check(qtbot, tmp_path: Path, monkeypatch) -> None:
    lib = _lib(tmp_path, "lib")
    win = _window(qtbot, tmp_path, [lib])
    at_finished, calls = _record_plan_checks(win, monkeypatch)
    with wait_worker(qtbot, win.worker.verify_finished):
        win.shortcuts.select_path(str(lib))
    qtbot.waitUntil(lambda: bool(at_finished))
    assert at_finished[0] == 0  # `finished` came before any plan check
    _plan_then_apply_enabled(win, qtbot, calls)


def test_cache_load_finishes_before_the_plan_check(qtbot, tmp_path: Path, monkeypatch) -> None:
    lib = _lib(tmp_path, "lib")
    first = _window(qtbot, tmp_path, [lib], "first")
    first.shortcuts.select_path(str(lib))
    qtbot.waitUntil(lambda: not first.is_busy and str(lib) in first.session.loaded_origins)
    first.close()

    second = _window(qtbot, tmp_path, [], "second")  # no shortcut: nothing is loaded at launch
    at_finished, calls = _record_plan_checks(second, monkeypatch)
    second.worker.load_cache([str(lib)])
    qtbot.waitUntil(lambda: bool(at_finished) and str(lib) in second.session.loaded_origins)
    assert at_finished[0] == 0
    _plan_then_apply_enabled(second, qtbot, calls, button=False)  # the drops are on screen, not the shortcut


def test_add_finishes_before_the_plan_check(qtbot, tmp_path: Path, monkeypatch) -> None:
    dropped = _lib(tmp_path, "dropped")
    win = _window(qtbot, tmp_path, [])
    at_finished, calls = _record_plan_checks(win, monkeypatch)
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([dropped])
    assert at_finished[0] == 0
    _plan_then_apply_enabled(win, qtbot, calls)


def test_progress_throttle_never_drops_the_end_of_a_phase() -> None:
    from cleanname.ui.workers import AnalysisWorker

    worker = AnalysisWorker(Session(Settings()))
    seen: list[tuple[int, int, str]] = []
    worker.progress.connect(lambda d, t, p: seen.append((d, t, p)))  # direct: same thread
    worker._emit_progress(5, 10, "Analyzing")
    worker._emit_progress(7, 10, "Analyzing")  # throttled
    worker._emit_progress(10, 10, "Analyzing")  # complete: always sent
    assert seen[0] == (5, 10, "Analyzing") and seen[-1] == (10, 10, "Analyzing")
    assert (7, 10, "Analyzing") not in seen
