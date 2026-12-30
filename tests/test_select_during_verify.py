"""Rows stay selectable while a verification streams its rows, and the selection survives the final swap."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from test_progressive import _build, _slow_scandir, _window


def _click_first_item_row(win, qtbot):
    """Click a visible row that is an item (not a folder group) with the mouse; return its item id."""
    win.resize(win.width(), 1300)  # every row on screen
    qtbot.wait(50)
    index = win.proxy.index(0, 0)
    while index.isValid():
        node = win.proxy.mapToSource(index).internalPointer()
        rect = win.tree.visualRect(index)
        if node is not None and node.group is None and node.item is not None and win.tree.viewport().rect().contains(rect.center()):
            qtbot.mouseClick(win.tree.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
            return node.item.id
        index = win.tree.indexBelow(index)
    return None


def _selected_ids(win) -> list[str]:
    return [i.id for i in win.selected_items()]


def test_rows_can_be_selected_during_and_after_a_verify(qtbot, tmp_path: Path, monkeypatch) -> None:
    lib = _build(tmp_path)
    _slow_scandir(monkeypatch, lib)
    win = _window(qtbot, tmp_path, lib)
    win.shortcuts.select_path(str(lib))
    qtbot.waitUntil(lambda: win.is_busy and win.model.node_count > 5, timeout=30000)
    assert win._streaming or win.is_busy
    clicked = _click_first_item_row(win, qtbot)
    assert clicked is not None
    assert win.tree.selectionModel().selectedRows(), "mouse click during the verify selected nothing"
    # streamed updates keep going: the selection must stay
    qtbot.wait(700)
    assert win.tree.selectionModel().selectedRows(), "selection lost while rows streamed"
    # keyboard
    before = win.tree.currentIndex()
    QTest.keyClick(win.tree, Qt.Key.Key_Down)
    assert win.tree.currentIndex() != before or not before.isValid()
    assert win.tree.selectionModel().selectedRows()
    qtbot.waitUntil(lambda: not win.is_busy, timeout=60000)
    qtbot.waitUntil(lambda: not win._plan_stale, timeout=30000)
    qtbot.wait(300)
    assert win.tree.selectionModel().selectedRows(), "selection lost at the end of the verify"
    clicked = _click_first_item_row(win, qtbot)
    qtbot.wait(300)
    assert _selected_ids(win) == [clicked]
    QTest.keyClick(win.tree, Qt.Key.Key_Down)
    assert win.tree.selectionModel().selectedRows()


def _selected_id_set(win) -> set[str]:
    return {i.id for i in win.selected_items()}


def test_selection_survives_a_second_verify_of_a_listed_shortcut(qtbot, tmp_path: Path, monkeypatch) -> None:
    lib = _build(tmp_path)
    win = _window(qtbot, tmp_path, lib)
    win.shortcuts.select_path(str(lib))
    qtbot.waitUntil(lambda: not win.is_busy and str(lib) in win.session.loaded_origins, timeout=60000)
    qtbot.waitUntil(lambda: not win._plan_stale, timeout=30000)
    qtbot.wait(300)
    clicked = _click_first_item_row(win, qtbot)
    assert clicked is not None and _selected_id_set(win) == {clicked}
    _slow_scandir(monkeypatch, lib)
    win.verify()
    qtbot.waitUntil(lambda: win.is_busy, timeout=5000)
    qtbot.wait(600)
    assert _selected_id_set(win) == {clicked}, "selection lost while the second verify streams"
    other = _click_first_item_row(win, qtbot)  # the first visible item row, maybe the same one
    assert other is not None and win.tree.selectionModel().selectedRows()
    qtbot.waitUntil(lambda: not win.is_busy, timeout=60000)
    qtbot.wait(300)
    assert _selected_id_set(win) == {other}, "selection lost at the end of the second verify"
