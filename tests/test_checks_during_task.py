"""Check boxes stay usable while a task runs: toggles are queued, shown at once, given to the session at the end."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QItemSelectionModel, Qt

from test_progressive import _build, _slow_scandir, _window
import pytest

pytestmark = pytest.mark.usefixtures("tick_all")

CHECK = Qt.ItemDataRole.CheckStateRole


def _checkable_indexes(win, limit: int = 2) -> list:
    """Source-model indexes of video rows that show a check box (while the verify streams)."""
    found = []
    for node in list(win.model._by_id.values()):
        if node.group is not None or node.item.source.suffix != ".mkv":
            continue
        index = win.model.createIndex(node.row, 0, node)
        if win.model.flags(index) & Qt.ItemFlag.ItemIsUserCheckable:
            found.append(index)
        if len(found) == limit:
            break
    return found


def _start(qtbot, tmp_path: Path, monkeypatch, count: int = 2):
    """A library already analysed, then a slow re-verify: its rows keep their check boxes while it runs."""
    lib = _build(tmp_path)
    win = _window(qtbot, tmp_path, lib)
    win.shortcuts.select_path(str(lib))
    qtbot.waitUntil(lambda: not win.is_busy and win.session.items and not win._plan_stale, timeout=60000)
    win._full_count = win._apply_count()  # what Apply would run with everything checked
    _slow_scandir(monkeypatch, lib, delay=0.05)
    win.verify()
    qtbot.waitUntil(lambda: win.is_busy and len(_checkable_indexes(win, count)) == count, timeout=30000)
    return lib, win, _checkable_indexes(win, count)


def _finish(qtbot, win) -> None:
    qtbot.waitUntil(lambda: not win.is_busy, timeout=60000)
    qtbot.waitUntil(lambda: not win._plan_stale, timeout=30000)


def test_toggle_is_shown_at_once_and_applied_at_the_end(qtbot, tmp_path: Path, monkeypatch) -> None:
    _, win, (first, second) = _start(qtbot, tmp_path, monkeypatch)
    checked = set(win.session.user_edits.checked)
    path_a, path_b = first.internalPointer().item.source, second.internalPointer().item.source
    assert win.model.data(first, CHECK) == Qt.CheckState.Checked
    assert win.model.setData(first, Qt.CheckState.Unchecked, CHECK)
    assert win.model.data(first, CHECK) == Qt.CheckState.Unchecked
    # Space on a selected row
    win.tree.selectionModel().clearSelection()
    proxy_index = win.proxy.mapFromSource(second)
    win.tree.selectionModel().select(proxy_index, QItemSelectionModel.SelectionFlag.ClearAndSelect
                                     | QItemSelectionModel.SelectionFlag.Rows)
    win.toggle_selected_checks()
    assert win.model.data(second, CHECK) == Qt.CheckState.Unchecked
    assert checked <= win.session.user_edits.checked  # the session is untouched while busy
    _finish(qtbot, win)
    by_path = {i.source: i for i in win.session.items}
    assert not win.session.is_checked(by_path[path_a])
    assert not win.session.is_checked(by_path[path_b])
    assert not win._check_overlay and not win._check_queue
    other = next(i for i in win.session.items if i.source.suffix == ".mkv" and i.source not in (path_a, path_b))
    assert win.session.is_checked(other)


def test_apply_count_reflects_the_queued_toggles(qtbot, tmp_path: Path, monkeypatch) -> None:
    _, win, (first, _) = _start(qtbot, tmp_path, monkeypatch)
    assert win._full_count
    win.model.setData(first, Qt.CheckState.Unchecked, CHECK)
    _finish(qtbot, win)
    assert win._apply_count() < win._full_count


def test_uncheck_all_during_the_task(qtbot, tmp_path: Path, monkeypatch) -> None:
    _, win, (first, _) = _start(qtbot, tmp_path, monkeypatch)
    win.set_source_checked(False)
    assert win.model.data(first, CHECK) == Qt.CheckState.Unchecked
    assert win.session.user_edits.checked  # the session is untouched while busy
    _finish(qtbot, win)
    ok = win._item_filter()
    assert all(not win.session.is_checked(i) for i in win.session.items
               if ok(i) and win.session.is_checkable(i))
    assert win._apply_count() == 0


def test_apply_during_verify_runs_only_the_checked_file(qtbot, tmp_path: Path, monkeypatch) -> None:
    lib, win, (first, second) = _start(qtbot, tmp_path, monkeypatch)
    skipped = first.internalPointer().item.source
    kept = second.internalPointer().item.source
    win.model.setData(first, Qt.CheckState.Unchecked, CHECK)
    # everything else unchecked too, so that the outcome is easy to read
    for index in _checkable_indexes(win, 1000):
        if index.internalPointer().item.source != kept:
            win.model.setData(index, Qt.CheckState.Unchecked, CHECK)
    assert win._verify_running()
    win.apply()  # cancels the verify, then runs once it has finished (queued toggles first)
    assert win._apply_after_preempt
    qtbot.waitUntil(lambda: not win.is_busy and not win._apply_after_preempt and not win._executing,
                    timeout=60000)
    qtbot.waitUntil(lambda: not win.is_busy and not win._plan_stale, timeout=60000)
    assert skipped.exists(), "the unchecked file was renamed"
    assert not kept.exists(), "the checked file was not renamed"


def test_toggles_are_refused_while_applying(qtbot, tmp_path: Path, monkeypatch) -> None:
    _, win, (first, _) = _start(qtbot, tmp_path, monkeypatch)
    _finish(qtbot, win)
    win._executing = True  # what Apply / Undo set before their task starts
    win._set_busy(True)
    try:
        assert not win.model.flags(first) & Qt.ItemFlag.ItemIsUserCheckable
        assert not win.model.setData(first, Qt.CheckState.Unchecked, CHECK)
        win.toggle_selected_checks()
        win.toggle_visible_checks()
        win.set_source_checked(False)
        assert not win._check_queue and not win._check_overlay
    finally:
        win._executing = False
        win._set_busy(False)
    assert win.model.flags(first) & Qt.ItemFlag.ItemIsUserCheckable
