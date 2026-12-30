"""Tests of MainWindow (offscreen): in-place PLEX UI, shortcuts, Verify, Apply, Undo, drop, state."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent, QMouseEvent, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QStyleOptionViewItem

from cleanname.app import main
from cleanname.core.config import Settings, app_support_dir, load_settings
from cleanname.core.models import ItemStatus
from cleanname.ui import folder_picker
from cleanname.ui.main_window import MainWindow, run_gui
from cleanname.ui.shortcuts_panel import ShortcutsPanel
from cleanname.ui.table_model import COL_CONTENT, COL_TRANSFORMED, FILE_COLUMNS
from helpers import wait_worker, BB, MATRIX, build_plex_tree, dir_names, file_contents

pytestmark = pytest.mark.usefixtures("tick_all")

EP3 = "Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.mkv"


@pytest.fixture
def dl(tmp_path: Path) -> Path:
    return build_plex_tree(tmp_path)


@pytest.fixture
def window(dl: Path, qtbot) -> MainWindow:
    win = MainWindow(Settings())
    qtbot.addWidget(win)
    return win


def _idle(window: MainWindow, qtbot) -> None:
    qtbot.waitUntil(lambda: not window.is_busy, timeout=30000)
    qtbot.waitUntil(lambda: not window._plan_stale and not window._queued_drops, timeout=30000)  # plan and drops follow the rows


def _load(window: MainWindow, qtbot, dl: Path) -> None:
    with wait_worker(qtbot, window.worker.finished):
        window.add_paths([dl])
    _idle(window, qtbot)


def _drop(window: MainWindow, paths: list[Path]) -> None:
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    event = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime,
                       Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    window.dropEvent(event)


def _index(window: MainWindow, name: str, column: int = 0):
    """Proxy index of the row (at any depth) whose original name is ``name``."""
    def walk(parent):
        for row in range(window.proxy.rowCount(parent)):
            index = window.proxy.index(row, 0, parent)
            yield index
            yield from walk(index)

    found = next(i for i in walk(window.proxy.index(-1, -1))
                 if (window.model.node_item(window.proxy.mapToSource(i)) is not None  # virtual group rows
                     and window.model.node_item(window.proxy.mapToSource(i)).source.name == name))
    return found.sibling(found.row(), column)


def _select(window: MainWindow, name: str) -> None:
    index = _index(window, name)
    window.tree.setCurrentIndex(index)
    window.tree.selectionModel().select(index, window.tree.selectionModel().SelectionFlag.ClearAndSelect
                                        | window.tree.selectionModel().SelectionFlag.Rows)


def _menu_action(window: MainWindow, path: Path, text: str):
    menu = window.shortcuts.context_menu(str(path))
    return next(a for a in menu.actions() if a.text() == text)


def _verify(window: MainWindow, qtbot, paths: list[str] | None = None) -> None:
    with wait_worker(qtbot, window.worker.verify_finished):
        window.verify(paths)
    _idle(window, qtbot)


# -- structure -----------------------------------------------------------------------------------

def test_no_mode_actions_and_no_checkbox_column(window: MainWindow) -> None:
    assert not hasattr(window, "mode_actions") and not hasattr(window, "mode_group")
    assert [b.text() for b in window.segmented.buttons] == ["Files", "Folders", "Sizes", "Actions"]
    texts = {a.text() for menu in window.menuBar().findChildren(type(window.view_menu))
             for a in menu.actions()}
    assert not texts & {"Clean", "Rename", "Organize for Plex"}
    assert "include" not in FILE_COLUMNS and "include" not in window.model.columns()
    assert window.view_actions["files"].shortcut().toString() == "Ctrl+1"
    assert window.view_actions["folders"].shortcut().toString() == "Ctrl+2"
    assert window.view_actions["sizes"].shortcut().toString() == "Ctrl+3"
    assert window.apply_button.text() == "Nothing to apply" and not window.apply_button.isEnabled()
    assert window.act_undo.text() == "Undo Last Apply" and window.act_undo.shortcut().toString() == "Ctrl+Z"
    assert window.act_verify.shortcut().toString() == "Ctrl+R"


def test_empty_state_then_tree(window: MainWindow, qtbot, dl: Path) -> None:
    assert window.central.currentWidget() is window.empty_state
    _load(window, qtbot, dl)
    assert window.central.currentWidget() is window.views
    assert "ready" in window.counts_label.text()


def test_drop_urls_adds_items_and_analyzes(window: MainWindow, qtbot, dl: Path) -> None:
    with wait_worker(qtbot, window.worker.finished):
        _drop(window, [dl])
    _idle(window, qtbot)
    assert window.session.items
    assert all(i.status is not ItemStatus.PENDING for i in window.session.items)
    assert window.session.input_paths == [dl]
    assert window.model.rowCount() == len(window.session.tree())
    assert window.session.pending_count > 0


def test_drop_highlight_follows_drag(window: MainWindow) -> None:
    window.central.set_drop_active(True)
    assert window.central.drop_active()
    window.central.set_drop_active(False)
    assert not window.central.drop_active()


def test_groups_with_something_to_check_are_expanded(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    assert window.tree.isExpanded(_index(window, f"{MATRIX}.mkv"))  # "Gag Reel-other" needs review
    assert not window.tree.isExpanded(_index(window, EP3))
    sample = _index(window, "the.matrix.1999.sample.mkv")
    assert sample.parent().isValid()  # a sample is a child row of its movie


def test_filters_and_search(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    total = window.proxy.rowCount()
    window.search.setText("dune")
    window._apply_search()
    assert window.proxy.rowCount() == 1
    window.search.setText("")
    window._apply_search()
    window.type_combo.setCurrentIndex(2)  # Episodes
    assert 0 < window.proxy.rowCount() < total
    window.type_combo.setCurrentIndex(0)
    window.status_combo.setCurrentIndex(3)  # Needs review
    assert 0 < window.proxy.rowCount() < total


# -- views ---------------------------------------------------------------------------------------

def test_files_folders_toggle_and_rows(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    assert window.views.currentWidget() is window.tree
    window.view_actions["folders"].trigger()
    assert window.views.currentWidget() is window.folder_view and window.segmented.current() == 1
    model = window.folder_model
    texts = {model.data(model.index(r, 0)): model.data(model.index(r, 1)) for r in range(model.rowCount())}
    assert texts[BB] == "Breaking Bad/Breaking Bad - Saison 2"
    assert texts[MATRIX].startswith("The Matrix (1999)")
    virtual = [r for r in range(model.rowCount()) if model.row_at(r).virtual]
    assert virtual and all(model.data(model.index(r, 0)) == "—" for r in virtual)
    window.segmented.buttons[0].click()
    assert window.views.currentWidget() is window.tree and window.view_actions["files"].isChecked()


def test_folder_view_edit_changes_target(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    window.set_view("folders")
    model = window.folder_model
    row = next(r for r in range(model.rowCount()) if model.row_at(r).path.name == BB)
    assert model.setData(model.index(row, 1), "Breaking Bad (2008)/Season 02")
    # the plan is refreshed by the worker after the debounce: wait for it
    qtbot.waitUntil(lambda: any(i.target_path == dl / "Breaking Bad (2008)" / "Season 02"
                                for i in window.session.items), timeout=10000)
    qtbot.waitUntil(lambda: not window.is_busy, timeout=10000)
    assert window.session.pending_count > 0


# -- content type combo --------------------------------------------------------------------------

def test_content_type_delegate_edit_and_paint(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    col = window.model.column_of(COL_CONTENT)
    delegate = window.tree.itemDelegateForColumn(col)
    reel = _index(window, "Gag Reel.mkv", col)
    option = QStyleOptionViewItem()
    editor = delegate.createEditor(window.tree.viewport(), option, reel)
    assert isinstance(editor, QComboBox) and editor.count() == 14
    assert [editor.itemText(i) for i in range(6)] == [
        "Movie", "Episode", "Movie version", "Personal / Home video", "Special", "Trailer"]
    editor.setCurrentIndex(editor.findData("behindthescenes"))
    with wait_worker(qtbot, window.worker.type_applied):
        delegate.setModelData(editor, window.proxy, reel)
    qtbot.waitUntil(lambda: not window.is_busy)
    reel = _index(window, "Gag Reel.mkv", col)  # the tree may have been rebuilt
    item = window.model.node_item(window.proxy.mapToSource(reel))
    assert item.final_name == "Gag Reel-behindthescenes.mkv"
    assert reel.sibling(reel.row(), 1).data() == "Gag Reel-behindthescenes.mkv"
    sub = _index(window, "English.srt", col)
    assert delegate.createEditor(window.tree.viewport(), option, sub) is None
    pixmap = QPixmap(200, 24)
    painter = QPainter(pixmap)
    option.rect = pixmap.rect()
    option.widget = window.tree
    delegate.paint(painter, option, reel)
    delegate.paint(painter, option, sub)
    painter.end()


def test_single_click_opens_the_combo(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    col = window.model.column_of(COL_CONTENT)
    delegate = window.tree.itemDelegateForColumn(col)
    reel = _index(window, "Gag Reel.mkv", col)
    option = QStyleOptionViewItem()
    option.widget = window.tree
    release = QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(5, 5), QPointF(5, 5),
                          Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
                          Qt.KeyboardModifier.NoModifier)
    assert delegate.editorEvent(release, window.proxy, option, reel)  # handled: one click is enough
    qtbot.waitUntil(lambda: window.tree.is_editing(), timeout=3000)
    editor = window.tree.viewport().findChild(QComboBox)
    assert editor is not None and editor.currentText() == "Other"
    editor.setCurrentIndex(editor.findData("trailer"))
    with wait_worker(qtbot, window.worker.type_applied):
        editor.activated.emit(editor.currentIndex())
    qtbot.waitUntil(lambda: not window.tree.is_editing() and not window.is_busy, timeout=3000)
    reel = _index(window, "Gag Reel.mkv", col)
    assert window.model.node_item(window.proxy.mapToSource(reel)).final_name == "Gag Reel-trailer.mkv"


def test_rename_via_transformed_column(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    index = _index(window, EP3, window.model.column_of(COL_TRANSFORMED))
    assert window.proxy.setData(index, "My Episode.mkv")
    item = window.model.node_item(window.proxy.mapToSource(index))
    assert item.target_path.name == "My Episode.mkv"
    assert window.proxy.index(index.row(), 0, index.parent()).data(Qt.ItemDataRole.ToolTipRole)


# -- shortcuts (bookmarks) and Verify ------------------------------------------------------------

def test_add_remove_and_persist_shortcuts(window: MainWindow, qtbot, dl: Path, monkeypatch) -> None:
    monkeypatch.setattr(folder_picker, "pick_folders", lambda parent, start, cb: cb([dl]))
    with wait_worker(qtbot, window.worker.verify_finished):
        window.shortcuts.act_add.trigger()
    _idle(window, qtbot)
    assert window.shortcuts.paths() == [str(dl)]
    assert window.shortcuts.list.item(1).toolTip().startswith(str(dl))
    assert load_settings().bookmarks == [str(dl)]  # persisted through save_settings
    assert window.session.bookmarks == [str(dl)]
    assert window.shortcuts.selected_path() == str(dl)  # the new shortcut is selected
    window.shortcuts.remove_button.click()
    assert window.shortcuts.paths() == [] and load_settings().bookmarks == []


def test_dropping_a_folder_on_the_panel_adds_a_shortcut(window: MainWindow, qtbot, dl: Path) -> None:
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(dl))])
    event = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier)
    with wait_worker(qtbot, window.worker.verify_finished):
        ShortcutsPanel.dropEvent(window.shortcuts, event)
    _idle(window, qtbot)
    assert window.shortcuts.paths() == [str(dl)] and load_settings().bookmarks == [str(dl)]
    assert window.shortcuts.selected_path() == str(dl) and window.session.items
    files_only = QMimeData()
    files_only.setUrls([QUrl.fromLocalFile(str(dl / "Dune.2021.2160p.BluRay-GRP.mkv"))])
    assert not window.shortcuts._dropped_folders(files_only)


def test_verify_keeps_the_whole_content_of_the_shortcuts(window: MainWindow, qtbot, tmp_path: Path, dl: Path) -> None:
    lib = tmp_path / "lib"
    (lib / "The Matrix (1999)").mkdir(parents=True)
    (lib / "The Matrix (1999)" / "The Matrix (1999).mkv").write_bytes(b"ok")
    window.add_shortcuts([dl, lib])
    _verify(window, qtbot)
    compliant = [i for i in window.session.items if lib in i.source.parents]
    assert compliant and all(i.origin == str(lib) and i.status is ItemStatus.UNCHANGED for i in compliant)
    assert any(MATRIX in str(i.source) for i in window.session.items)
    message = window.statusBar().currentMessage()
    assert message.startswith("Refreshed 2 shortcuts · ") and "1 already compliant" in message
    assert window.shortcuts.badge_of(str(dl)) > 0 and window.shortcuts.badge_of(str(lib)) == 0  # verified, nothing to rename: green check
    assert window.shortcuts.selected_source() == ("all", None)  # Verify All from the drops opens All
    qtbot.waitUntil(lambda: window.apply_button.text() == f"Apply {window.session.pending_count} changes")
    assert window.session.pending_count > 0


def test_verify_all_and_context_menu_single(window: MainWindow, qtbot, tmp_path: Path, dl: Path) -> None:
    other = tmp_path / "other"
    (other / "Dune.2021.2160p.BluRay-GRP").mkdir(parents=True)
    (other / "Dune.2021.2160p.BluRay-GRP" / "Dune.2021.2160p.BluRay-GRP.mkv").write_bytes(b"d")
    window.add_shortcuts([dl, other])
    with wait_worker(qtbot, window.worker.verify_finished):
        window.shortcuts.select_path(str(other))  # first selection loads that shortcut by itself
    _idle(window, qtbot)
    assert window.session.loaded_origins == {str(other)}
    assert window.shortcuts.verify_button.text() == "Refresh"
    with wait_worker(qtbot, window.worker.verify_finished):
        window.verify()
    _idle(window, qtbot)
    assert window.statusBar().currentMessage().startswith("Refreshed 2 shortcuts · ")
    assert any(MATRIX in str(i.source) for i in window.session.items)
    assert any(other in i.source.parents for i in window.session.items)
    window.session.clear()
    with wait_worker(qtbot, window.worker.verify_finished):
        _menu_action(window, dl, "Refresh This Shortcut").trigger()
    _idle(window, qtbot)
    assert window.statusBar().currentMessage().startswith("Refreshed 1 shortcut · ")
    assert any(MATRIX in str(i.source) for i in window.session.items)
    assert all(other not in i.source.parents for i in window.session.items)


def test_verify_disabled_without_shortcuts(window: MainWindow) -> None:
    assert not window.act_verify.isEnabled() and not window.shortcuts.verify_button.isEnabled()


# -- Apply and Undo ------------------------------------------------------------------------------

def test_apply_end_to_end_then_undo(window: MainWindow, qtbot, tmp_path: Path, dl: Path, monkeypatch) -> None:
    before_files, before_dirs = file_contents(dl), dir_names(dl)
    dialogs: list[str] = []
    monkeypatch.setattr(window, "_show_problems", lambda *a: dialogs.append(a[2]))
    _load(window, qtbot, dl)
    pending = window.session.pending_count
    assert pending > 0
    qtbot.waitUntil(lambda: window.apply_button.text() == f"Apply {pending} changes")
    assert window.apply_button.isEnabled() and window.act_apply.shortcut().toString() == "Ctrl+Return"

    with wait_worker(qtbot, window.worker.apply_finished):
        window.apply_button.click()
        assert window.is_busy and not window.apply_button.isEnabled()
        assert window.cancel_button.isVisibleTo(window) and window.progress_bar.isVisibleTo(window)
        window.close()  # impossible while renaming
        assert not window._closed
    _idle(window, qtbot)
    assert not dialogs

    assert (dl / "The Matrix (1999)" / "The Matrix (1999).mkv").is_file()
    assert (dl / "The Matrix (1999)" / "The Matrix (1999).en.srt").is_file()
    assert (dl / "The Matrix (1999)" / "Visual Effects-featurette.mkv").is_file()
    assert (dl / "Breaking Bad" / "Breaking Bad - Saison 2" / "Breaking Bad - S02E03.mkv").is_file()
    assert (dl / "Breaking Bad" / "Breaking Bad - Saison 2" / "Breaking Bad - S02E03.fr.srt").is_file()
    assert sorted(file_contents(dl).values()) == sorted(before_files.values())  # contents intact
    message = window.statusBar().currentMessage()
    assert message.startswith("Renamed ") and message.endswith(" items") and window.undo_button.isVisibleTo(window)
    assert window.apply_button.text() == "Nothing to apply" and not window.apply_button.isEnabled()

    monkeypatch.setattr(window, "_ask", lambda title, text, confirm="": asked.append(text) or True)
    asked: list[str] = []
    with wait_worker(qtbot, window.worker.undo_finished):
        window.act_undo.trigger()
    _idle(window, qtbot)
    assert asked and asked[0].startswith("Undo the last Apply (") and asked[0].endswith(" operations)?")
    assert file_contents(dl) == before_files and dir_names(dl) == before_dirs
    assert window.statusBar().currentMessage().startswith("Undid ")
    assert window.session.pending_count > 0  # everything to rename again


def test_undo_declined_or_nothing_to_undo(window: MainWindow, qtbot, tmp_path: Path, dl: Path,
                                          monkeypatch) -> None:
    window.undo_last()
    assert window.statusBar().currentMessage() == "Nothing to undo."
    _load(window, qtbot, dl)
    with wait_worker(qtbot, window.worker.apply_finished):
        window.apply()
    _idle(window, qtbot)
    snapshot = file_contents(dl)
    monkeypatch.setattr(window, "_ask", lambda title, text, confirm="": False)
    window.undo_last()
    assert not window.is_busy and file_contents(dl) == snapshot


def test_apply_reports_skipped_conflicts(window: MainWindow, qtbot, tmp_path: Path, dl: Path,
                                         monkeypatch) -> None:
    _load(window, qtbot, dl)
    blocker = dl / MATRIX / "The Matrix (1999).mkv"
    blocker.write_bytes(b"in the way")
    dialogs: list[tuple] = []
    monkeypatch.setattr(window, "_show_problems", lambda *a: dialogs.append(a))
    with wait_worker(qtbot, window.worker.apply_finished):
        window.apply()
    _idle(window, qtbot)
    assert dialogs and "skipped" in dialogs[0][1] or "failed" in dialogs[0][1]
    assert "The Matrix (1999).mkv" in dialogs[0][2]
    assert b"in the way" in file_contents(dl).values()  # the blocker was not overwritten
    assert window.statusBar().currentMessage().startswith("Renamed ")


def test_apply_disabled_while_analyzing(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    assert window.apply_button.isEnabled()
    with wait_worker(qtbot, window.worker.finished):
        window.reanalyze()
        assert window.is_busy
        assert not window.apply_button.isEnabled() and not window.act_apply.isEnabled()
        window.apply()  # queued while busy
        assert not window._executing
    _idle(window, qtbot)
    assert window.apply_button.isEnabled()


def test_apply_with_nothing_pending_does_nothing(window: MainWindow) -> None:
    window.apply()
    assert not window.is_busy and not window._executing


# -- busy state, list handling and misc ----------------------------------------------------------

def test_actions_disabled_while_analyzing(window: MainWindow, qtbot, dl: Path, tmp_path: Path) -> None:
    window.add_shortcuts([dl])
    with wait_worker(qtbot, window.worker.finished):
        window.add_paths([dl])
        assert window.is_busy
        for action in (window.act_add_files, window.act_add_folder, window.act_reanalyze, window.act_verify,
                       window.act_edit, window.act_remove, window.act_reset, window.act_undo):
            assert not action.isEnabled()
        assert not window.shortcuts.verify_button.isEnabled()
        assert not window.model.flags(window.model.index(0, 0)) & Qt.ItemFlag.ItemIsEditable \
            if window.model.rowCount() else True
        before = len(window.session.items)
        window.add_paths([tmp_path])  # queued while busy
        _drop(window, [tmp_path])
    _idle(window, qtbot)
    assert window.act_add_files.isEnabled() and len(window.session.items) >= before


def test_remove_from_list_does_not_touch_disk(window: MainWindow, qtbot, tmp_path: Path, dl: Path) -> None:
    _load(window, qtbot, dl)
    before = file_contents(dl), dir_names(dl)
    _select(window, f"{MATRIX}.mkv")
    with wait_worker(qtbot, window.worker.edit_finished):
        window.remove_selected()
    qtbot.waitUntil(lambda: not window.is_busy)
    assert all(MATRIX not in str(i.source) for i in window.session.items if not i.is_dir)
    assert (file_contents(dl), dir_names(dl)) == before
    assert all(MATRIX not in str(op.source) for op in window.session.plan.operations)


def test_limit_exceeded_asks_then_rescans(window: MainWindow, qtbot, dl: Path, monkeypatch) -> None:
    window.settings.scan.max_items = 3
    questions: list[str] = []
    monkeypatch.setattr(window, "_ask", lambda title, text, confirm="": questions.append(text) or True)
    with wait_worker(qtbot, window.worker.finished):
        window.add_paths([dl])
    qtbot.waitUntil(lambda: not window.is_busy and len(window.session.items) > 3, timeout=30000)
    assert "more than 3 items" in questions[0]


def test_limit_exceeded_declined_adds_nothing(window: MainWindow, qtbot, dl: Path, monkeypatch) -> None:
    window.settings.scan.max_items = 3
    monkeypatch.setattr(window, "_ask", lambda title, text, confirm="": False)
    with wait_worker(qtbot, window.worker.finished):
        window.add_paths([dl])
    _idle(window, qtbot)
    assert window.session.items == []


def test_reveal_in_finder_uses_open(window: MainWindow, qtbot, dl: Path, monkeypatch) -> None:
    calls: list = []
    monkeypatch.setattr("cleanname.ui.finder.QProcess.startDetached",
                        staticmethod(lambda prog, args=(), *a: calls.append((prog, list(args))) or True))
    _load(window, qtbot, dl)
    _select(window, EP3)
    window.reveal_in_finder()
    assert calls and calls[0][0] == "open" and calls[0][1][0] == "-R" and calls[0][1][1].endswith(EP3)


def test_copy_actions(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    _select(window, EP3)
    window.act_copy_source.trigger()
    assert QApplication.clipboard().text().endswith(EP3)
    window.act_copy_original.trigger()
    assert QApplication.clipboard().text() == EP3
    window.act_copy_new.trigger()
    assert QApplication.clipboard().text() == "Breaking Bad - S02E03.mkv"
    window.act_copy_dest.trigger()
    assert QApplication.clipboard().text().endswith("Breaking Bad - S02E03.mkv")


def test_details_panel_is_read_only(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    window.dock.setVisible(True)
    _select(window, EP3)
    assert window.details.current_item_id() == window.selected_items()[0].id
    assert not window.details.findChildren(QCheckBox)


def test_reset_name(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    _select(window, EP3)
    item = window.selected_items()[0]
    window.model.set_user_name(item, "Mine.mkv")
    assert item.target_path.name == "Mine.mkv"
    with wait_worker(qtbot, window.worker.edit_finished):
        window.reset_names()
    assert item.user_name is None and item.target_path.name == "Breaking Bad - S02E03.mkv"


def test_ui_state_saved_and_restored(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    window.set_view("folders")
    window.close()
    state = json.loads((app_support_dir() / "ui_state.json").read_text())
    assert state["view"] == "folders" and len(state["splitter"]) == 2
    assert "geometry" in state and "columns" in state and "details_visible" in state
    again = MainWindow(Settings())
    qtbot.addWidget(again)
    assert again.views.currentWidget() is again.folder_view and again.segmented.current() == 1
    again.close()


def test_run_gui_importable_and_main_launches_ui(monkeypatch: pytest.MonkeyPatch, capsys, qapp) -> None:
    assert callable(run_gui)
    monkeypatch.setattr(QApplication, "exec", lambda *a, **k: 0)
    assert main([]) == 0
    assert "en cours de développement" not in capsys.readouterr().out


def test_yellow_banner_counts_pending_actions(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    qtbot.waitUntil(lambda: not window._plan_stale, timeout=30000)
    assert window.change_banners.count > 0
    assert window.change_banners.isVisibleTo(window)
    action = next(a for a in window._pending_actions if a.item_ids)
    window._select_items(action.item_ids)
    assert window.tree.selectionModel().selectedRows()

def test_apply_says_how_many_items_the_filters_hide(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    total = window._apply_count()
    window.search.setText("Matrix")
    window._apply_search()
    hidden = window._hidden_count(total)
    assert 0 < hidden < total
    assert window.apply_button.text() == f"Apply ({total}) · {hidden} hidden"
    assert f"{hidden} of them are hidden by the current filters" in window.apply_button.toolTip()
    window.search.setText("")
    window._apply_search()
    assert window.apply_button.text() == f"Apply {total} changes"


def test_no_match_notice_and_clear_filters(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    window.search.setText("zzz-nothing")
    window._apply_search()
    window.status_combo.setCurrentIndex(1)
    assert window.central.currentWidget() is window.notice
    assert window.notice.title_label.text() == "No match"
    window.notice.button.click()
    assert window.central.currentWidget() is window.views
    assert not window.search.text() and window.status_combo.currentIndex() == 0


def test_cancelled_undo_stops_and_can_be_resumed(window: MainWindow, qtbot, dl: Path) -> None:
    before = file_contents(dl)
    _load(window, qtbot, dl)
    with wait_worker(qtbot, window.worker.apply_finished):
        window.apply()
    _idle(window, qtbot)
    history, cancel = window.history, threading.Event()
    batch = window.session.last_apply_batch(history)
    report = window.session.undo_batch(history, batch.id, cancel=cancel, progress=lambda *_: cancel.set())
    assert report.cancelled and report.summary()["done"] == 1
    assert window.session.last_apply_batch(history).id == batch.id  # not marked undone
    resumed = window.session.undo_batch(history, batch.id)
    assert not resumed.cancelled and resumed.summary()["skipped"] == 0
    assert file_contents(dl) == before
    assert window.session.last_apply_batch(history) is None


def test_search_is_debounced(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    total = window.proxy.rowCount()
    window.search.setText("dune")
    assert window.proxy.rowCount() == total
    qtbot.waitUntil(lambda: window.proxy.rowCount() == 1, timeout=3000)


def test_footer_undo_button(window: MainWindow, qtbot, dl: Path, monkeypatch) -> None:
    _load(window, qtbot, dl)
    assert not window.undo_button.isVisibleTo(window)
    with wait_worker(qtbot, window.worker.apply_finished):
        window.apply()
    _idle(window, qtbot)
    assert window.undo_button.isVisibleTo(window)
    monkeypatch.setattr(window, "_ask", lambda title, text, confirm="": True)
    with wait_worker(qtbot, window.worker.undo_finished):
        window.undo_button.click()
    _idle(window, qtbot)
    assert not window.undo_button.isVisibleTo(window)


def test_footer_counters_filter_by_status(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    assert "· 0 " not in window.counts_label.accessibleName()
    window.counts_label.linkActivated.emit("review")
    assert window.status_combo.currentData() == "review"


def test_problems_are_grouped_by_cause(window: MainWindow, qtbot, dl: Path, monkeypatch) -> None:
    _load(window, qtbot, dl)
    (dl / MATRIX / "The Matrix (1999).mkv").write_bytes(b"in the way")
    dialogs: list[tuple] = []
    monkeypatch.setattr(window, "_show_problems", lambda *a: dialogs.append(a))
    with wait_worker(qtbot, window.worker.apply_finished):
        window.apply()
    _idle(window, qtbot)
    _title, text, details, ids = dialogs[0]
    assert "skipped: " in text and str(dl) not in text and str(dl) in details
    window._select_items(ids)
    assert ids and window.tree.selectionModel().selectedRows()


def test_cancelled_reanalysis_keeps_the_manual_name(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    session = window.session
    item = next(i for i in session.items if i.source.name == f"{MATRIX}.mkv")
    session.set_user_name(item.id, "Mine.mkv")
    cancel = threading.Event()
    assert not session.analyze(cancel=cancel, on_item=lambda done: cancel.set() if done is item else None)
    assert item.proposed_name == "Mine.mkv"


def test_apply_tooltip_counts_are_memoised(window: MainWindow, qtbot, dl: Path, monkeypatch) -> None:
    _load(window, qtbot, dl)
    calls: list[int] = []
    real = window.session.count_breakdown
    monkeypatch.setattr(window.session, "count_breakdown", lambda ids: calls.append(1) or real(ids))
    window._tooltip_cache = None
    window._update_actions()
    window._update_actions()
    assert len(calls) == 1
    window.act_uncheck_all.trigger()
    window.act_check_all.trigger()
    _idle(window, qtbot)
    assert len(calls) > 1
