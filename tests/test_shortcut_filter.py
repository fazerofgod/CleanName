"""Shortcut selection filters Files/Folders; adding a folder scans it (offscreen)."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent

from cleanname.core.config import Settings
from cleanname.ui import folder_picker
from cleanname.ui.main_window import MainWindow
from cleanname.ui.shortcuts_panel import ShortcutsPanel
from helpers import wait_idle, wait_worker

pytestmark = pytest.mark.usefixtures("tick_all")


@pytest.fixture
def two(tmp_path: Path) -> tuple[Path, Path]:
    a, b = tmp_path / "a", tmp_path / "b"
    rel = a / "The.Matrix.1999.1080p.BluRay.x264-GROUP"
    (rel / "Subs").mkdir(parents=True)
    (rel / "The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv").write_bytes(b"d")
    (rel / "Subs" / "English.srt").write_bytes(b"s")
    (b / "Show.S01E01.1080p.WEB-DL-GRP.mkv").parent.mkdir(parents=True)
    (b / "Show.S01E01.1080p.WEB-DL-GRP.mkv").write_bytes(b"s")
    return a, b


@pytest.fixture
def win(qtbot, tmp_path: Path, two) -> MainWindow:
    window = MainWindow(Settings(), state_path=tmp_path / "ui.json")
    qtbot.addWidget(window)
    window.add_shortcuts(list(two))
    with wait_worker(qtbot, window.worker.verify_finished):
        window.verify()
    wait_idle(qtbot, window)
    return window


def _click(window: MainWindow, path: Path | None) -> None:
    window.shortcuts.select_path(None if path is None else str(path))


def _files(window: MainWindow) -> set[str]:
    names = set()

    def walk(parent):
        for row in range(window.proxy.rowCount(parent)):
            index = window.proxy.index(row, 0, parent)
            item = window.model.node_item(window.proxy.mapToSource(index))
            if item is not None:  # virtual show/season rows are not files
                names.add(item.source.name)
            walk(index)

    walk(window.proxy.index(-1, -1))
    return names


def test_click_filters_files_and_folders_and_all_restores(win: MainWindow, two, qtbot) -> None:
    a, b = two
    everything = _files(win)
    win.set_view("folders")  # the folders list is only built (and filtered) while shown
    folders_all = win.folder_proxy.rowCount()
    win.set_view("files")
    assert win.shortcuts.selected_path() is None and win.shortcuts.list.item(0).text() == "All shortcuts"
    _click(win, a)
    names = _files(win)
    assert "The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv" in names
    assert not any(n.startswith("Show") for n in names)
    qtbot.waitUntil(lambda: win.counts_label.text().startswith("Showing a · "))  # refreshed once per turn
    win.set_view("folders")  # the hidden list is filtered when it is shown
    assert win.folder_proxy.rowCount() < folders_all or folders_all == 0
    win.set_view("files")
    here = win.session.pending_by_origin[str(a)]
    assert win.apply_button.text() == f"Apply {here} change{'s' if here != 1 else ''}"  # Apply follows the source
    assert win.session.pending_count > here
    _click(win, b)
    assert "Show.S01E01.1080p.WEB-DL-GRP.mkv" in _files(win)
    assert not any(n.startswith("The.Matrix") for n in _files(win))
    _click(win, None)
    assert _files(win) == everything
    win.set_view("folders")
    assert win.folder_proxy.rowCount() == folders_all
    win.set_view("files")
    qtbot.waitUntil(lambda: not win.counts_label.text().startswith("Showing"))
    assert not win.counts_label.text().startswith("Showing")
    assert win.apply_button.text() == f"Apply {win.session.pending_count} changes"


def test_child_under_shortcut_keeps_its_parent(win: MainWindow, two) -> None:
    a, _b = two
    rel = a / "The.Matrix.1999.1080p.BluRay.x264-GROUP"
    mkv, srt = rel / f"{rel.name}.mkv", rel / "Subs" / "English.srt"
    assert {mkv.name, srt.name} <= _files(win)  # the subtitle is a row of its own Subs folder
    win.proxy.set_path_filter(a / "nothing")
    assert _files(win) == set()
    win.proxy.set_path_filter(srt)  # the subtitle is a row of its Subs folder, not of the video's
    assert _files(win) == {srt.name}


def test_selection_kept_after_refresh_and_persisted(win: MainWindow, two, qtbot, tmp_path: Path) -> None:
    a, _b = two
    _click(win, a)
    win._refresh_shortcuts()
    assert win.shortcuts.selected_path() == str(a) and win._source == ("shortcut", str(a))
    win.close()
    state = (tmp_path / "ui.json").read_text()
    assert str(a) in state
    again = MainWindow(Settings(bookmarks=[str(a)]), state_path=tmp_path / "ui.json")
    qtbot.addWidget(again)
    # the saved shortcut is selected again at launch
    assert again.shortcuts.selected_source() == ("shortcut", str(a))
    again.shortcuts.select_path(str(a))
    again.remove_shortcuts([str(a)])
    # the only shortcut is gone: nothing highlighted nor focused, the central area shows the empty state
    assert again.shortcuts.list.currentRow() == -1 and again.shortcuts.drop_list.currentRow() == -1
    assert again.central.currentWidget() is again.empty_state


def test_double_click_no_longer_verifies(win: MainWindow, two) -> None:
    win.session.clear()
    win.shortcuts.list.itemDoubleClicked.emit(win.shortcuts.list.item(1))
    assert not win.is_busy and not win.session.items


def test_remove_disabled_on_all(win: MainWindow, two) -> None:
    assert not win.shortcuts.remove_button.isEnabled()
    _click(win, two[0])
    assert win.shortcuts.remove_button.isEnabled()


def test_context_menu_actions(win: MainWindow, two, qtbot, monkeypatch) -> None:
    a, _b = two
    menu = win.shortcuts.context_menu(str(a))
    assert [x.text() for x in menu.actions() if x.text()] == [
        "Refresh This Shortcut", "Reveal in Finder", "Clean This Folder…", "Remove Shortcut"]
    calls: list[list[str]] = []
    monkeypatch.setattr("cleanname.ui.finder.QProcess.startDetached",
                        staticmethod(lambda prog, args=(), *a: calls.append([prog, *args]) or True))
    menu.actions()[1].trigger()
    assert calls == [["open", "-R", str(a)]]
    win.session.clear()
    with wait_worker(qtbot, win.worker.verify_finished):
        menu.actions()[0].trigger()
    wait_idle(qtbot, win)
    assert win.session.items
    opened: list = []
    monkeypatch.setattr(MainWindow, "clean_directory", lambda self, roots=None: opened.append(roots))
    menu.actions()[2].trigger()
    assert opened == [[a]]
    menu.actions()[4].trigger()
    assert win.shortcuts.paths() == [str(two[1])]


def test_clean_this_folder_checks_only_that_root(win: MainWindow, two, qtbot) -> None:
    dialog = win.clean_directory([two[0]])
    try:
        assert [str(p) for p in dialog.checked_roots()] == [str(two[0])]
    finally:
        dialog.reject()


def test_plus_scans_indexes_and_selects(qtbot, tmp_path: Path, two, monkeypatch) -> None:
    window = MainWindow(Settings(), state_path=tmp_path / "ui.json")
    qtbot.addWidget(window)
    a, _b = two
    indexed: list = []
    monkeypatch.setattr(window, "reindex_shortcuts", lambda paths=None: indexed.append(paths))
    monkeypatch.setattr(folder_picker, "pick_folders", lambda parent, start, cb: cb([a]))
    with wait_worker(qtbot, window.worker.verify_finished):
        window.shortcuts.act_add.trigger()
    wait_idle(qtbot, window)
    assert indexed == [[str(a)]] and window.shortcuts.selected_path() == str(a)
    assert window.session.items and window.shortcuts.badge_of(str(a)) > 0


def test_drop_on_panel_scans_indexes_and_selects(qtbot, tmp_path: Path, two, monkeypatch) -> None:
    window = MainWindow(Settings(), state_path=tmp_path / "ui.json")
    qtbot.addWidget(window)
    _a, b = two
    indexed: list = []
    monkeypatch.setattr(window, "reindex_shortcuts", lambda paths=None: indexed.append(paths))
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(tmp_path / "a")), QUrl.fromLocalFile(str(b))])
    event = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier)
    with wait_worker(qtbot, window.worker.verify_finished):
        ShortcutsPanel.dropEvent(window.shortcuts, event)
    wait_idle(qtbot, window)
    assert indexed == [[str(tmp_path / "a"), str(b)]]
    assert window.shortcuts.selected_path() == str(tmp_path / "a")
    assert window.statusBar().currentMessage().startswith("Refreshed 2 shortcuts")


def test_verify_is_queued_while_busy(win: MainWindow, two, qtbot, tmp_path: Path) -> None:
    extra = tmp_path / "c"
    (extra / "Heat.1995.1080p.BluRay-GRP").mkdir(parents=True)
    (extra / "Heat.1995.1080p.BluRay-GRP" / "Heat.1995.1080p.BluRay-GRP.mkv").write_bytes(b"h")
    win.add_paths([two[0]])
    assert win.is_busy
    win.add_and_scan_shortcuts([extra])
    assert win._queued_verify == [str(extra)]
    with wait_worker(qtbot, win.worker.verify_finished):
        pass
    qtbot.waitUntil(lambda: not win.is_busy and not win._queued_verify, timeout=30000)
    assert win.shortcuts.badge_of(str(extra)) > 0


# -- focus after removing a shortcut -----------------------------------------------------------
def _panel(qtbot, paths: list[str]) -> ShortcutsPanel:
    panel = ShortcutsPanel()
    qtbot.addWidget(panel)
    panel.set_bookmarks(paths)
    return panel


def test_removing_a_middle_shortcut_selects_the_one_above(qtbot) -> None:
    panel = _panel(qtbot, ["/x/a", "/x/b", "/x/c"])
    panel.select_path("/x/b")
    seen: list = []
    panel.shortcut_selected.connect(seen.append)
    panel.set_bookmarks(["/x/a", "/x/c"])
    assert panel.selected_source() == ("shortcut", "/x/a") and seen == [("shortcut", "/x/a")]


def test_removing_the_first_shortcut_selects_the_next(qtbot) -> None:
    panel = _panel(qtbot, ["/x/a", "/x/b", "/x/c"])
    panel.select_path("/x/a")
    panel.set_bookmarks(["/x/b", "/x/c"])
    assert panel.selected_source() == ("shortcut", "/x/b")


def test_removing_the_only_shortcut_selects_and_focuses_nothing(qtbot, monkeypatch) -> None:
    panel = _panel(qtbot, ["/x/a"])
    panel.select_path("/x/a")
    calls: list[bool] = []
    monkeypatch.setattr(panel.list, "setFocus", lambda *a: calls.append(True))
    panel.set_bookmarks([])
    assert panel.list.currentRow() == -1 and panel.drop_list.currentRow() == -1 and not calls


def test_removing_skips_neighbours_that_left_too(qtbot) -> None:
    panel = _panel(qtbot, ["/x/a", "/x/b", "/x/c"])
    panel.select_path("/x/c")
    panel.set_bookmarks(["/x/a"])  # b and c both gone: the nearest remaining one above
    assert panel.selected_source() == ("shortcut", "/x/a")


def test_removal_gives_the_focus_to_the_list(qtbot, monkeypatch) -> None:
    panel = _panel(qtbot, ["/x/a", "/x/b"])
    panel.select_path("/x/b")
    calls: list[bool] = []
    monkeypatch.setattr(panel.list, "setFocus", lambda *a: calls.append(True))  # offscreen focus is unreliable
    panel.set_bookmarks(["/x/a"])
    assert calls


def test_a_plain_refresh_keeps_the_selection_and_the_focus_alone(qtbot, monkeypatch) -> None:
    panel = _panel(qtbot, ["/x/a", "/x/b"])
    panel.select_path("/x/b")
    calls: list[bool] = []
    monkeypatch.setattr(panel.list, "setFocus", lambda *a: calls.append(True))
    panel.set_bookmarks(["/x/a", "/x/b"])
    assert panel.selected_source() == ("shortcut", "/x/b") and not calls


def test_window_lists_the_neighbour_after_a_removal(win: MainWindow, two) -> None:
    a, b = two
    _click(win, b)
    win.remove_shortcuts([str(b)])
    assert win._source == ("shortcut", str(a))
    assert "The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv" in _files(win)
    assert not any(n.startswith("Show.S01") for n in _files(win))
