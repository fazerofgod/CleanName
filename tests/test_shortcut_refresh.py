"""Refresh of one shortcut, and the launch from the analysis cache."""

from __future__ import annotations

from pathlib import Path

from cleanname.core.config import Settings
from cleanname.ui.main_window import MainWindow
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


def test_context_menu_refreshes_only_that_shortcut(qtbot, tmp_path: Path, monkeypatch) -> None:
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
        win.shortcuts.context_menu(str(b)).actions()[0].trigger()
    qtbot.waitUntil(lambda: not win.is_busy)
    assert calls == [[str(b)]]
    assert win.shortcuts.selected_source() == selected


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
