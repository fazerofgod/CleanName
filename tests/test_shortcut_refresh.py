"""Refresh icon of the shortcuts, and the launch from the analysis cache."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from cleanname.core.config import Settings
from cleanname.ui.main_window import MainWindow
from cleanname.ui.shortcuts_panel import _ShortcutDelegate
from helpers import wait_worker

DUNE = "Dune.2021.2160p.BluRay-GRP"
MATRIX = "The Matrix (1999)"


def _lib(root: Path, name: str) -> Path:
    for rel in (f"{name}/{DUNE}/{DUNE}.mkv", f"{name}/{MATRIX}/{MATRIX}.mkv"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(b"x")
    return root / name


def _window(qtbot, tmp_path: Path, shortcuts: list[Path]) -> MainWindow:
    win = MainWindow(Settings(bookmarks=[str(p) for p in shortcuts]), state_path=tmp_path / "ui.json",
                     shortcut_state_file=tmp_path / "sc.json")
    qtbot.addWidget(win)
    return win


def _icon_center(win: MainWindow, path: str) -> QPoint:
    panel = win.shortcuts
    item = next(panel.list.item(r) for r in range(panel.list.count()) if panel.list.item(r).data(Qt.ItemDataRole.UserRole + 1) == path)
    return _ShortcutDelegate.refresh_rect(panel.list.visualItemRect(item)).center()


def test_refresh_icon_verifies_only_that_shortcut(qtbot, tmp_path: Path, monkeypatch) -> None:
    a, b = _lib(tmp_path, "a"), _lib(tmp_path, "b")
    win = _window(qtbot, tmp_path, [a, b])
    win.show()
    win.shortcuts.select_path(str(a))
    qtbot.waitUntil(lambda: not win.is_busy and str(a) in win.session.loaded_origins)
    calls: list = []
    real = win.worker.verify
    monkeypatch.setattr(win.worker, "verify", lambda bookmarks=None: (calls.append(bookmarks), real(bookmarks)))
    selected = win.shortcuts.selected_source()
    with wait_worker(qtbot, win.worker.verify_finished):
        QTest.mouseClick(win.shortcuts.list.viewport(), Qt.MouseButton.LeftButton, pos=_icon_center(win, str(b)))
    qtbot.waitUntil(lambda: not win.is_busy)
    assert calls == [[str(b)]]
    assert win.shortcuts.selected_source() == selected  # the click did not select the row


def test_launch_lists_the_cache_without_verifying(qtbot, tmp_path: Path, monkeypatch) -> None:
    a = _lib(tmp_path, "a")
    first = _window(qtbot, tmp_path, [a])
    first.shortcuts.select_path(str(a))
    qtbot.waitUntil(lambda: not first.is_busy and str(a) in first.session.loaded_origins)
    first.close()
    from cleanname.core.session import Session

    def boom(self, *args, **kwargs):
        raise AssertionError("verify must not run")

    monkeypatch.setattr(Session, "verify", boom)
    second = _window(qtbot, tmp_path, [a])
    qtbot.waitUntil(lambda: not second.is_busy and str(a) in second.session.loaded_origins)
    assert {i.source.name for i in second.session.items if not i.is_dir} >= {f"{DUNE}.mkv"}
