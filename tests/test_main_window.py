"""Tests of MainWindow (offscreen): drop, analysis, modes, removal, busy state, UI state."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPointF, QUrl, Qt
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QApplication

from cleanname.app import main
from cleanname.core.config import app_support_dir
from cleanname.core.models import ItemStatus, Mode
from cleanname.ui.main_window import MainWindow, run_gui
from cleanname.ui.table_model import COL_DESTINATION
from helpers import REALISTIC_TREE, make_tree, realistic_settings, snapshot_tree

EP3 = "Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.mkv"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    make_tree(tmp_path, REALISTIC_TREE)
    return tmp_path


@pytest.fixture
def window(tree: Path, qtbot) -> MainWindow:
    win = MainWindow(realistic_settings(tree))
    qtbot.addWidget(win)
    return win


def _idle(window: MainWindow, qtbot) -> None:
    """Wait until the window has processed the end of the running task."""
    qtbot.waitUntil(lambda: not window.is_busy, timeout=30000)


def _load(window: MainWindow, qtbot, tree: Path) -> None:
    with qtbot.waitSignal(window.worker.finished, timeout=30000):
        window.add_paths([tree / "downloads"])
    _idle(window, qtbot)


def _drop(window: MainWindow, paths: list[Path]) -> None:
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    event = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime,
                       Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    window.dropEvent(event)


def _select(window: MainWindow, name: str) -> None:
    for row in range(window.proxy.rowCount()):
        if window.proxy.index(row, 0).data(Qt.ItemDataRole.UserRole + 1).source.name == name:
            window.table.selectRow(row)
            return
    raise AssertionError(name)


def test_empty_state_then_table(window: MainWindow, qtbot, tree: Path) -> None:
    assert window.central.currentWidget() is window.empty_state
    _load(window, qtbot, tree)
    assert window.central.currentWidget() is window.table
    assert "ready" in window.counts_label.text()


def test_drop_urls_adds_items_and_analyzes(window: MainWindow, qtbot, tree: Path) -> None:
    with qtbot.waitSignal(window.worker.finished, timeout=30000):
        _drop(window, [tree / "downloads"])
    _idle(window, qtbot)
    assert window.session.items and window.model.rowCount() == len(window.session.primary_items())
    assert all(i.status is not ItemStatus.PENDING for i in window.session.items)
    assert window.session.input_paths == [tree / "downloads"]


def test_drop_highlight_follows_drag(window: MainWindow) -> None:
    window.central.set_drop_active(True)
    assert window.central.drop_active()
    window.central.set_drop_active(False)
    assert not window.central.drop_active()


def test_mode_change_recomputes_proposals(window: MainWindow, qtbot, tree: Path) -> None:
    _load(window, qtbot, tree)
    ep = next(i for i in window.session.items if i.source.name == EP3)
    assert ep.target_path is None and window.model.column_of(COL_DESTINATION) == -1
    with qtbot.waitSignal(window.worker.finished, timeout=30000):
        window.mode_actions[Mode.ORGANIZE].trigger()
    _idle(window, qtbot)
    assert window.session.mode is Mode.ORGANIZE
    assert ep.target_path is not None and "Breaking Bad" in str(ep.target_path)
    assert window.model.column_of(COL_DESTINATION) != -1
    assert window.segmented.current() == 2


def test_segmented_selection_switches_mode(window: MainWindow, qtbot, tree: Path) -> None:
    _load(window, qtbot, tree)
    with qtbot.waitSignal(window.worker.finished, timeout=30000):
        window.segmented.buttons[1].click()
    _idle(window, qtbot)
    assert window.session.mode is Mode.RENAME


def test_remove_from_list_does_not_touch_disk(window: MainWindow, qtbot, tree: Path) -> None:
    _load(window, qtbot, tree)
    before = snapshot_tree(tree)
    count = len(window.session.items)
    _select(window, EP3)
    window.remove_selected()
    assert len(window.session.items) == count - 3  # video + two sidecars
    assert all(i.source.name != EP3 for i in window.session.items)
    assert snapshot_tree(tree) == before


def test_toggle_and_reset_name(window: MainWindow, qtbot, tree: Path) -> None:
    _load(window, qtbot, tree)
    _select(window, EP3)
    item = window.selected_items()[0]
    window.toggle_included()
    assert not item.included
    window.toggle_included()
    assert item.included
    window.model.set_user_name(item, "Mine.mkv")
    window.reset_names()
    assert item.user_name is None


def test_actions_disabled_while_analyzing(window: MainWindow, qtbot, tree: Path) -> None:
    with qtbot.waitSignal(window.worker.finished, timeout=30000):
        window.add_paths([tree / "downloads"])
        assert window.is_busy
        for action in (window.act_add_files, window.act_add_folder, window.act_reanalyze,
                       window.act_edit, window.act_remove, window.act_toggle, window.act_reset,
                       *window.mode_actions.values()):
            assert not action.isEnabled()
        assert not window.segmented.isEnabled()
        assert not window.model.flags(window.model.index(0, 0)) & Qt.ItemFlag.ItemIsUserCheckable \
            if window.model.rowCount() else True
        before = len(window.session.items)
        window.add_paths([tree / "library"])  # ignored while busy
        _drop(window, [tree / "library"])
    _idle(window, qtbot)
    assert not window.is_busy and window.act_add_files.isEnabled()
    assert len(window.session.items) >= before


def test_limit_exceeded_asks_then_rescans(window: MainWindow, qtbot, tree: Path, monkeypatch) -> None:
    window.settings.scan.max_items = 3
    questions: list[str] = []
    monkeypatch.setattr(window, "_ask", lambda title, text: questions.append(text) or True)
    with qtbot.waitSignal(window.worker.finished, timeout=30000):
        window.add_paths([tree / "downloads"])
    qtbot.waitUntil(lambda: not window.is_busy and len(window.session.items) > 3, timeout=30000)
    assert "more than 3 items" in questions[0]


def test_limit_exceeded_declined_adds_nothing(window: MainWindow, qtbot, tree: Path, monkeypatch) -> None:
    window.settings.scan.max_items = 3
    monkeypatch.setattr(window, "_ask", lambda title, text: False)
    with qtbot.waitSignal(window.worker.finished, timeout=30000):
        window.add_paths([tree / "downloads"])
    _idle(window, qtbot)
    assert window.session.items == []


def test_library_root_warning_declined(window: MainWindow, qtbot, tree: Path, monkeypatch) -> None:
    monkeypatch.setattr(window, "_ask", lambda title, text: False)
    with qtbot.waitSignal(window.worker.finished, timeout=30000):
        window.add_paths([tree / "library"])
    _idle(window, qtbot)
    assert window.session.items == []


def test_cancel_rolls_back_addition(window: MainWindow, qtbot, tree: Path) -> None:
    with qtbot.waitSignal(window.worker.finished, timeout=30000):
        window.add_paths([tree / "downloads"])
        window.worker.cancel()
    _idle(window, qtbot)
    # either fully cancelled (nothing added) or finished before the cancel took effect
    assert window.session.items == [] or all(i.status is not ItemStatus.PENDING for i in window.session.items)


def test_reveal_in_finder_uses_open(window: MainWindow, qtbot, tree: Path, monkeypatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr("cleanname.ui.main_window.subprocess.run",
                        lambda cmd, **kw: calls.append(cmd))
    _load(window, qtbot, tree)
    _select(window, EP3)
    window.reveal_in_finder()
    assert calls and calls[0][:2] == ["open", "-R"] and calls[0][2].endswith(EP3)


def test_copy_actions(window: MainWindow, qtbot, tree: Path) -> None:
    _load(window, qtbot, tree)
    _select(window, EP3)
    window.act_copy_source.trigger()
    assert QApplication.clipboard().text().endswith(EP3)
    window.act_copy_original.trigger()
    assert QApplication.clipboard().text() == EP3


def test_details_panel_shows_selected_item(window: MainWindow, qtbot, tree: Path) -> None:
    _load(window, qtbot, tree)
    window.dock.setVisible(True)
    _select(window, EP3)
    assert window.details.current_item_id() == window.selected_items()[0].id
    sidecar = window.session.linked(window.selected_items()[0])[0]
    window._on_linked_toggled(sidecar.id, False)
    assert not sidecar.included


def test_ui_state_saved_on_close(window: MainWindow, qtbot, tree: Path) -> None:
    _load(window, qtbot, tree)
    window.set_mode(Mode.RENAME)
    qtbot.waitUntil(lambda: not window.is_busy, timeout=30000)
    window.close()
    state_file = app_support_dir() / "ui_state.json"
    state = json.loads(state_file.read_text())
    assert state["mode"] == "rename" and "geometry" in state and "columns" in state
    assert "details_visible" in state


def test_restores_last_mode(tree: Path, qtbot) -> None:
    (app_support_dir()).mkdir(parents=True, exist_ok=True)
    (app_support_dir() / "ui_state.json").write_text(json.dumps({"mode": "organize"}))
    win = MainWindow(realistic_settings(tree))
    qtbot.addWidget(win)
    assert win.session.mode is Mode.ORGANIZE and win.segmented.current() == 2


def test_run_gui_importable_and_main_launches_ui(monkeypatch: pytest.MonkeyPatch, capsys, qapp) -> None:
    assert callable(run_gui)
    monkeypatch.setattr(QApplication, "exec", lambda *a, **k: 0)
    assert main([]) == 0
    assert "en cours de développement" not in capsys.readouterr().out
