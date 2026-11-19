"""Launch check: quiet index walk, non-modal banner, Review & Rename, Dismiss."""

from __future__ import annotations

from pathlib import Path

import pytest

from cleanname.core.config import Settings
from cleanname.core.startup_findings import collect_findings
from cleanname.core.library_index import IndexDiff, IndexResult
from cleanname.ui.main_window import NOTHING_NEW_TEXT, MainWindow
from cleanname.ui.new_items_dialog import NewItemsDialog
from helpers import make_tree


@pytest.fixture
def libs(tmp_path: Path) -> tuple[Path, Path]:
    films, series = tmp_path / "Films", tmp_path / "Series"
    make_tree(films, ["Old.Movie.1999.1080p-GRP/Old.Movie.1999.1080p-GRP.mkv"])
    make_tree(series, ["Show.S01.720p-GRP/Show.S01E01.720p-GRP.mkv"])
    return films, series


def _window(qtbot, tmp_path: Path, shortcuts: list[Path], name: str = "ui") -> MainWindow:
    win = MainWindow(Settings(bookmarks=[str(p) for p in shortcuts]), state_path=tmp_path / f"{name}.json")
    qtbot.addWidget(win)
    return win


def _launch(win: MainWindow, qtbot) -> None:
    assert win.run_startup_verify()
    qtbot.waitUntil(lambda: not win._startup_check, timeout=30000)


def _relaunch(qtbot, tmp_path: Path, shortcuts: list[Path], n: int) -> MainWindow:
    win = _window(qtbot, tmp_path, shortcuts, f"ui{n}")
    _launch(win, qtbot)
    return win


def _add_news(films: Path) -> None:
    make_tree(films, ["New.Film.2024.1080p-GRP/New.Film.2024.1080p-GRP.mkv",
                      "New.Film.2024.1080p-GRP/New.Film.2024.1080p-GRP.srt",
                      "New.Film.2024.1080p-GRP/extra.nfo", "Lone.Movie.2023.720p-GRP.mkv", "notes.txt"])


def test_first_launch_is_a_silent_baseline(qtbot, tmp_path: Path, libs) -> None:
    win = _window(qtbot, tmp_path, list(libs))
    _launch(win, qtbot)
    assert not win.banner.isVisibleTo(win) and not win.is_busy
    assert win.statusBar().currentMessage() == "Shortcuts checked: index created"


def test_setting_off_or_no_shortcut_does_nothing(qtbot, tmp_path: Path, libs) -> None:
    win = _window(qtbot, tmp_path, [])
    assert win.run_startup_verify() is False
    win2 = _window(qtbot, tmp_path, list(libs), "off")
    win2.settings.verify_shortcuts_on_startup = False
    assert win2.run_startup_verify() is False


def test_second_launch_announces_top_level_news_only(qtbot, tmp_path: Path, libs) -> None:
    _relaunch(qtbot, tmp_path, list(libs), 1)
    _add_news(libs[0])
    win = _relaunch(qtbot, tmp_path, list(libs), 2)
    assert win.banner.isVisibleTo(win)
    assert win.banner.label.text() == "1 new folder · 1 new file in Films"
    assert win._scan_dialog is None and not win.is_busy


def test_ui_stays_free_while_indexing(qtbot, tmp_path: Path, libs) -> None:
    win = _window(qtbot, tmp_path, list(libs))
    assert win.run_startup_verify()
    assert not win.is_busy  # no lock: Add / Apply / drops stay possible
    qtbot.waitUntil(lambda: not win._startup_check, timeout=30000)


def test_review_loads_the_new_items_then_shows_all_shortcuts(qtbot, tmp_path: Path, libs) -> None:
    _relaunch(qtbot, tmp_path, list(libs), 1)
    _add_news(libs[0])
    win = _relaunch(qtbot, tmp_path, list(libs), 2)
    from helpers import wait_worker
    with wait_worker(qtbot, win.worker.finished):
        win.shortcuts.select_path(str(libs[1]))  # loads that shortcut by itself
    qtbot.waitUntil(lambda: not win.is_busy, timeout=30000)
    if win._scan_dialog is not None:
        win._scan_dialog.accept()
    with wait_worker(qtbot, win.worker.finished):
        win.banner.review_button.click()
    qtbot.waitUntil(lambda: not win.is_busy, timeout=30000)
    if win._scan_dialog is not None:
        win._scan_dialog.accept()
    names = {i.source.name for i in win.session.items}
    assert any(n.startswith("New.Film") for n in names) and "Lone.Movie.2023.720p-GRP.mkv" in names
    assert not any(n.startswith("Old.Movie") for n in names)  # Films was not loaded: only its news were
    news = [i for i in win.session.items if i.source.name.startswith(("New.Film", "Lone.Movie"))]
    assert news and all(i.origin == str(libs[0]) for i in news)  # they belong to their shortcut, not to the drops
    assert not win.banner.isVisibleTo(win) and win.shortcuts.selected_path() is None
    assert "to rename" in win.statusBar().currentMessage()


def test_dismiss_hides_and_is_not_announced_again(qtbot, tmp_path: Path, libs) -> None:
    _relaunch(qtbot, tmp_path, list(libs), 1)
    _add_news(libs[0])
    win = _relaunch(qtbot, tmp_path, list(libs), 2)
    win.banner.dismiss_button.click()
    assert not win.banner.isVisibleTo(win)
    again = _relaunch(qtbot, tmp_path, list(libs), 3)
    assert not again.banner.isVisibleTo(again)
    assert again.statusBar().currentMessage() == NOTHING_NEW_TEXT


def test_details_lists_the_new_paths(qtbot, tmp_path: Path, libs, monkeypatch) -> None:
    _relaunch(qtbot, tmp_path, list(libs), 1)
    _add_news(libs[0])
    win = _relaunch(qtbot, tmp_path, list(libs), 2)
    seen: list[str] = []
    monkeypatch.setattr(NewItemsDialog, "exec", lambda self: seen.append(self.report.toPlainText()) or 0)
    win.banner.details_button.click()
    assert "New.Film.2024.1080p-GRP/" in seen[0] and "Lone.Movie.2023.720p-GRP.mkv" in seen[0]


def test_missing_shortcut_is_skipped_without_crash(qtbot, tmp_path: Path, libs) -> None:
    gone = tmp_path / "Gone"
    gone.mkdir()
    _relaunch(qtbot, tmp_path, [*libs, gone], 1)
    gone.rmdir()
    win = _relaunch(qtbot, tmp_path, [*libs, gone], 2)
    msg = win.statusBar().currentMessage()
    assert msg.startswith(NOTHING_NEW_TEXT) and "Gone" in msg and not win.banner.isVisibleTo(win)


def test_collect_findings_ignores_nested_and_non_media() -> None:
    diff = IndexDiff(new_dirs=["a", "a/b", "c"], new_files=["a/x.mkv", "a/b/y.srt", "z.mkv", "z.txt", "c/d.mkv"])
    found = collect_findings([IndexResult("/s", diff=diff)], ["mkv"] + ["srt"])
    assert [p.as_posix() for p in found.folders] == ["/s/a", "/s/c"]
    assert [p.as_posix() for p in found.files] == ["/s/z.mkv"]
