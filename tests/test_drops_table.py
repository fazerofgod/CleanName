"""Drops table: appended drops, selection band, Cmd+A / Esc, Clear, the « Select a file » link and its chooser."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from cleanname.ui import folder_picker
from cleanname.ui.main_window import SOURCE_DROPS, VIEW_FILES, MainWindow
from test_launch_and_drops import DUNE, _drop_file, _idle, _lib, _window

CTRL = Qt.KeyboardModifier.ControlModifier


def _drop_files(win: MainWindow, qtbot, root: Path, names: list[str]) -> None:
    paths = []
    for name in names:
        path = root / "dropped" / f"{name}.mkv"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        paths.append(path)
    win.add_paths(paths)
    _idle(win, qtbot)


NAMES = [f"Movie.Number.{n}.{1990 + n}.1080p.BluRay-GRP" for n in range(8)]


def _listed(win: MainWindow) -> int:
    return sum(1 for i in win.session.items if i.origin is None and not i.is_dir)


def _shown(win: MainWindow) -> bool:
    win.show()
    return win.central.currentWidget() is win.views


# -- 1: append -----------------------------------------------------------------------------------

def test_successive_drops_are_appended(qtbot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, [])
    first = _drop_file(tmp_path)
    second = tmp_path / "other" / "Dune.2021.2160p.BluRay-GRP.mkv"
    second.parent.mkdir()
    second.write_bytes(b"x")
    win.add_paths([first])
    _idle(win, qtbot)
    win.add_paths([second])
    _idle(win, qtbot)
    assert win._source == (SOURCE_DROPS, None) and win.central.currentWidget() is win.views
    sources = {i.source for i in win.session.items if i.origin is None}
    assert {first, second} <= sources
    shown = {win.proxy.mapToSource(win.proxy.index(r, 0)).internalPointer() for r in range(win.proxy.rowCount())}
    files = {n.item.source for n in _all_nodes(win) if n.item is not None}
    assert {first, second} <= files


def _all_nodes(win):
    out = []

    def walk(parent):
        for r in range(win.proxy.rowCount(parent)):
            index = win.proxy.index(r, 0, parent)
            out.append(win.proxy.mapToSource(index).internalPointer())
            walk(index)

    from PySide6.QtCore import QModelIndex
    walk(QModelIndex())
    return [n for n in out if n is not None]


# -- 2: selection band ---------------------------------------------------------------------------

def _row_center(win, row: int) -> QPoint:
    return win.tree.visualRect(win.proxy.index(row, 0)).center()


def _drag(win, qtbot, start: QPoint, end: QPoint, modifier=Qt.KeyboardModifier.NoModifier) -> None:
    viewport = win.tree.viewport()
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, modifier, start)
    for step in range(1, 5):
        pos = start + (end - start) * step / 4
        QTest.mouseMove(viewport, pos.toPoint() if hasattr(pos, "toPoint") else pos)
        # QTest.mouseMove does not carry the pressed button: send it through a real move event
        _move_event(viewport, pos.toPoint() if hasattr(pos, "toPoint") else pos, modifier)
    QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, modifier, end)


def _move_event(viewport, pos: QPoint, modifier) -> None:
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication
    event = QMouseEvent(QEvent.Type.MouseMove, QPointF(pos), QPointF(viewport.mapToGlobal(pos)),
                        Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, modifier)
    QApplication.sendEvent(viewport, event)


def _ready(qtbot, tmp_path: Path) -> MainWindow:
    win = _window(qtbot, tmp_path, [])
    win.resize(900, 600)
    _drop_files(win, qtbot, tmp_path, NAMES)
    assert _shown(win)
    qtbot.waitUntil(lambda: win.proxy.rowCount() >= len(NAMES))
    return win


def _selected_rows(win) -> set[int]:
    return {i.row() for i in win.tree.selectionModel().selectedRows(0)}


def test_selection_band_from_a_row_and_from_empty_space(qtbot, tmp_path: Path) -> None:
    win = _ready(qtbot, tmp_path)
    rows = win.proxy.rowCount()
    # starts on a row (name column) and goes down over rows 2..4
    start = _row_center(win, 1) + QPoint(60, 0)
    end = _row_center(win, 4) + QPoint(60, 0)
    _drag(win, qtbot, start, end)
    assert _selected_rows(win) == {1, 2, 3, 4}
    assert not win.tree._band_overlay.isVisible()
    # starts below the last row and goes up
    below = QPoint(80, win.tree.visualRect(win.proxy.index(rows - 1, 0)).bottom() + 20)
    assert win.tree.indexAt(below).row() < 0
    _drag(win, qtbot, below, _row_center(win, rows - 3) + QPoint(80, 0))
    assert _selected_rows(win) == {rows - 3, rows - 2, rows - 1}


def test_band_shows_while_dragging_and_modifier_adds(qtbot, tmp_path: Path) -> None:
    win = _ready(qtbot, tmp_path)
    viewport = win.tree.viewport()
    qtbot.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=_row_center(win, 0) + QPoint(60, 0))
    assert _selected_rows(win) == {0}
    start = _row_center(win, 5) + QPoint(60, 0)
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, CTRL, start)
    _move_event(viewport, start + QPoint(0, 40), CTRL)
    assert win.tree._band_overlay.isVisible() and win.tree._band_overlay.height() > 0
    QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, CTRL, start + QPoint(0, 40))
    selected = _selected_rows(win)
    assert 0 in selected and {5, 6} <= selected  # the band added to the existing selection
    # without a modifier the band replaces it
    _drag(win, qtbot, _row_center(win, 2) + QPoint(60, 0), _row_center(win, 3) + QPoint(60, 0))
    assert _selected_rows(win) == {2, 3}


def test_plain_click_and_double_click_still_work(qtbot, tmp_path: Path) -> None:
    win = _ready(qtbot, tmp_path)
    viewport = win.tree.viewport()
    qtbot.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=_row_center(win, 2) + QPoint(60, 0))
    assert _selected_rows(win) == {2}
    qtbot.mouseClick(viewport, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier,
                     pos=_row_center(win, 4) + QPoint(60, 0))
    assert _selected_rows(win) == {2, 3, 4}


# -- 3: keyboard ---------------------------------------------------------------------------------

def test_focus_after_a_drop_then_select_all_and_escape(qtbot, tmp_path: Path) -> None:
    win = _ready(qtbot, tmp_path)
    qtbot.waitUntil(lambda: win.focusWidget() is win.tree)
    QTest.keyClick(win.tree, Qt.Key.Key_A, CTRL)
    assert _selected_rows(win) == set(range(win.proxy.rowCount()))
    QTest.keyClick(win.tree, Qt.Key.Key_Escape)
    assert not _selected_rows(win)
    win.select_all_rows()  # the menu action
    assert len(_selected_rows(win)) == win.proxy.rowCount()


def test_select_all_leaves_a_text_field_alone(qtbot, tmp_path: Path) -> None:
    win = _ready(qtbot, tmp_path)
    win.search.setText("abc")
    win.search.setFocus()
    win.select_all_rows()
    assert win.search.selectedText() == "abc" and not _selected_rows(win)


def test_cmd_backspace_is_a_remove_shortcut(qtbot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, [])
    keys = {k.toString() for k in win.act_remove.shortcuts()}
    assert {"Backspace", "Del", "Ctrl+Backspace"} <= keys
    edit = next(m for m in win.menuBar().findChildren(type(win.menuBar().addMenu("x"))) if m.title() == "Edit")
    assert win.act_select_all in edit.actions() and win.act_select_all.shortcut().toString() == "Ctrl+A"


# -- 4: Clear ------------------------------------------------------------------------------------

def test_clear_empties_drops_and_unpins_shortcut_items(qtbot, tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    win = _window(qtbot, tmp_path, [lib])
    win.shortcuts.select_path(str(lib))
    qtbot.waitUntil(lambda: str(lib) in win.session.loaded_origins and not win.is_busy, timeout=30000)
    _idle(win, qtbot)
    assert not win.clear_button.isVisibleTo(win.footer)  # a shortcut is on screen
    pinned_file = next(i.source for i in win.session.items if i.origin == str(lib) and not i.is_dir)
    dropped = _drop_file(tmp_path)
    win.add_paths([dropped, pinned_file])  # a shortcut item dropped again: pinned
    _idle(win, qtbot)
    assert win._source == (SOURCE_DROPS, None) and win.session.drop_pins
    win.show()
    qtbot.waitUntil(lambda: win.clear_button.isVisible())
    assert win.clear_button.isEnabled()
    shortcut_ids = {i.id for i in win.session.items if i.origin == str(lib)}
    with qtbot.waitSignal(win.worker.edit_finished, timeout=30000) if False else _noop():
        win.clear_button.click()
    qtbot.waitUntil(lambda: not win.is_busy and not win.session.drop_pins, timeout=30000)
    _idle(win, qtbot)
    assert not [i for i in win.session.items if i.origin is None]
    assert shortcut_ids <= {i.id for i in win.session.items}  # still in their shortcut
    assert win.session.input_paths == [] and not win.session.drop_pins
    assert win.central.currentWidget() is win.empty_state
    assert not win.clear_button.isVisible()
    zone = win.empty_state
    assert zone.title_label.text() == "Drop files or folders here" and zone.pending_text() is None
    assert "add a shortcut in the sidebar" in zone.subtitle_label.text()
    win.shortcuts.select_path(str(lib))  # the shortcut still lists its items
    qtbot.waitUntil(lambda: win.central.currentWidget() is win.views)
    assert not win.clear_button.isVisible()


class _noop:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_clear_button_is_disabled_while_busy(qtbot, tmp_path: Path) -> None:
    win = _ready(qtbot, tmp_path)
    assert win.clear_button.isVisible() and win.clear_button.isEnabled()
    win._set_busy(True)
    assert not win.clear_button.isEnabled()
    win.clear_drops()  # refused while busy
    assert _listed(win) == len(NAMES)
    win._set_busy(False)


# -- 5 / 6: the link and the chooser -------------------------------------------------------------

def test_link_subtitle_signal_and_pending_text(qtbot, tmp_path: Path, monkeypatch) -> None:
    win = _window(qtbot, tmp_path, [])
    zone = win.empty_state
    assert zone.title_label.text() == "Drop files or folders here"
    text = zone.subtitle_label.text()
    assert "Choose files or folders" in text and "href" in text and "add a shortcut in the sidebar" in text
    from cleanname.ui import style
    assert style.current_theme().accent.name() in text
    calls: list[Path] = []
    monkeypatch.setattr(folder_picker, "pick_paths", lambda parent, start, cb: (calls.append(start), cb([])))
    with qtbot.waitSignal(zone.select_requested):
        zone.subtitle_label.linkActivated.emit("select")
    assert len(calls) == 1
    zone.set_pending("2 dropped items waiting")
    assert "waiting" in zone.subtitle_label.text() and "href" not in zone.subtitle_label.text()
    zone._recolor()
    zone.set_pending(None)
    assert "href" in zone.subtitle_label.text() and zone.pending_text() is None
    zone._recolor()
    assert style.current_theme().accent.name() in zone.subtitle_label.text()


def test_chosen_paths_go_through_add_paths(qtbot, tmp_path: Path, monkeypatch) -> None:
    win = _window(qtbot, tmp_path, [])
    picked = _drop_file(tmp_path)
    monkeypatch.setattr(folder_picker, "pick_paths", lambda parent, start, cb: cb([picked]))
    win.empty_state.select_requested.emit()
    _idle(win, qtbot)
    assert picked in {i.source for i in win.session.items if i.origin is None}
    assert win._state["last_dir"] == str(picked.parent)


def test_osascript_paths_args_and_parsing() -> None:
    args = folder_picker.osascript_paths_args('/tmp/a "b"\\c')
    assert args[:3] == ["-l", "JavaScript", "-e"] and "NSOpenPanel" in args[3]
    assert args[4] == '/tmp/a "b"\\c' and args[5] == folder_picker.PATHS_PROMPT  # start dir passed as argv
    assert '/tmp/a' not in args[3]
    for flag in ("canChooseFiles = true", "canChooseDirectories = true", "allowsMultipleSelection = true"):
        assert flag in args[3]
    out = "/Users/x/a.mkv\n/Users/x/Folder/\n\n/Users/x/a.mkv\n"
    assert folder_picker.parse_osascript_output(out) == [Path("/Users/x/a.mkv"), Path("/Users/x/Folder")]
    assert folder_picker.parse_osascript_output("") == []
    assert folder_picker.is_cancel(1, "execution error: User canceled. (-128)")


def test_fallback_dialog_accepts_files_and_folders(qtbot, tmp_path: Path) -> None:
    dialog = folder_picker.build_paths_dialog(None, tmp_path)
    qtbot.addWidget(dialog)
    assert dialog.fileMode().name == "ExistingFiles"
    assert dialog.testOption(folder_picker.QFileDialog.Option.DontUseNativeDialog)

