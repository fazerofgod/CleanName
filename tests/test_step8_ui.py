"""Step 8 (UI, offscreen): scan feedback in the footer, header/footer style, columns, status icons, shortcuts."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from PySide6.QtGui import QPalette

from cleanname import __version__
from cleanname.core.config import Settings
from cleanname.core.models import ItemStatus
from cleanname.ui import style
from cleanname.ui.main_window import MainWindow
from cleanname.ui.table_model import COL_STATUS, DEFAULT_VISIBLE_COLUMNS, state_kind
from helpers import wait_worker, build_plex_tree

pytestmark = pytest.mark.usefixtures("tick_all")


def _dark_palette():
    from PySide6.QtGui import QColor, QPalette

    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor("#1e1e1e"))
    return palette


@pytest.fixture
def dl(tmp_path: Path) -> Path:
    return build_plex_tree(tmp_path)


@pytest.fixture
def window(dl: Path, qtbot, tmp_path: Path) -> MainWindow:
    win = MainWindow(Settings(), state_path=tmp_path / "ui_state.json")
    qtbot.addWidget(win)
    return win


def _idle(window: MainWindow, qtbot) -> None:
    qtbot.waitUntil(lambda: not window.is_busy, timeout=30000)
    qtbot.waitUntil(lambda: not window._plan_stale, timeout=30000)  # the plan is checked after the rows


def test_every_scan_reports_in_the_footer_and_the_status_bar(window: MainWindow, qtbot, dl: Path) -> None:
    seen: list[tuple[bool, bool]] = []  # (cancel button shown, window modal) while the task runs
    window.worker.progress.connect(
        lambda *_: seen.append((window.cancel_button.isVisibleTo(window), window.isModal())))
    with wait_worker(qtbot, window.worker.finished):
        window.add_paths([dl])
    _idle(window, qtbot)
    assert seen and all(cancel and not modal for cancel, modal in seen)  # Cancel is in the footer, no sheet
    assert window.statusBar().currentMessage().startswith("Scanned ")
    assert not window.cancel_button.isVisibleTo(window)  # hidden again once the task is over


def test_verify_summary_goes_to_the_status_bar(window: MainWindow, qtbot, dl: Path, tmp_path: Path) -> None:
    gone = tmp_path / "gone"
    window.add_shortcuts([dl])
    window.session.add_bookmark(gone)
    window._refresh_shortcuts()
    assert window.shortcuts.is_missing(str(gone)) and not window.shortcuts.is_missing(str(dl))
    with wait_worker(qtbot, window.worker.verify_finished):
        window.verify()
    _idle(window, qtbot)
    text = window.statusBar().currentMessage()
    assert text.startswith("Refreshed 1 shortcut · ") and "files scanned" in text
    assert "to rename" in text and "already compliant" in text and "1 skipped" in text


def test_window_title_counts_items(window: MainWindow, qtbot, dl: Path) -> None:
    assert window.windowTitle() == f"CleanName {__version__} — 0 items"
    with wait_worker(qtbot, window.worker.finished):
        window.add_paths([dl])
    _idle(window, qtbot)
    assert re.fullmatch(rf"CleanName {re.escape(__version__)} — \d+ items", window.windowTitle())


def test_header_footer_margins_and_blue_apply(window: MainWindow) -> None:
    header = window.header.layout().contentsMargins()
    assert header.left() == header.right() == 20 and header.top() == header.bottom() == 12
    footer = window.statusBar().contentsMargins()
    assert footer.left() == footer.right() == 20
    assert window.search.placeholderText() == "Search"
    assert window.apply_button.text() == "Nothing to apply"
    light, dark = style.theme_for(QPalette()), style.theme_for(_dark_palette())
    assert light.apply[0].name() == "#2e8bff" and light.apply[1].name() == "#0a6cff"
    assert dark.apply[0].name() == "#3b9bff" and dark.apply[1].name() == "#0a84ff"
    assert window.type_combo.itemText(0) == "All types" and window.status_combo.itemText(0) == "All statuses"


def test_columns_default_and_toggle_via_view_menu(window: MainWindow, qtbot, dl: Path, tmp_path: Path) -> None:
    tree, model = window.tree, window.model
    for key in DEFAULT_VISIBLE_COLUMNS:
        assert not tree.isColumnHidden(model.column_of(key))
    for key in ("status", "confidence", "warnings"):
        assert tree.isColumnHidden(model.column_of(key))
    action = window.column_actions[COL_STATUS]
    assert not action.isChecked()
    assert any(a.text() == "Columns" for a in window.view_menu.actions())
    action.trigger()
    assert not tree.isColumnHidden(model.column_of(COL_STATUS))
    window.close()
    saved = json.loads((tmp_path / "ui_state.json").read_text())
    assert COL_STATUS in saved["columns_visible"]


def test_columns_state_restored(dl: Path, qtbot, tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"columns_visible": ["original", "transformed", "warnings"]}))
    win = MainWindow(Settings(), state_path=path)
    qtbot.addWidget(win)
    assert not win.tree.isColumnHidden(win.model.column_of("warnings"))
    assert win.tree.isColumnHidden(win.model.column_of("content"))


def test_state_icon_matches_status(window: MainWindow, qtbot, dl: Path) -> None:
    with wait_worker(qtbot, window.worker.finished):
        window.add_paths([dl])
    _idle(window, qtbot)
    from PySide6.QtCore import Qt

    col = window.model.column_of("transformed")
    expected = {style.STATE_READY: ItemStatus.READY, style.STATE_REVIEW: ItemStatus.REVIEW}
    seen: set[str] = set()
    for item in window.session.items:
        if item.is_dir:
            continue
        index = window.model.index_of(item, col)
        if not index.isValid():
            continue
        icon = window.model.data(index, Qt.ItemDataRole.DecorationRole)
        kind = state_kind(item)
        if kind is None:
            assert icon is None
            continue
        assert icon is not None and not icon.isNull()
        assert icon.cacheKey() == style.state_icon(kind, False).cacheKey()
        assert item.status is expected.get(kind, item.status)
        seen.add(kind)
    assert {style.STATE_READY, style.STATE_REVIEW} <= seen


def test_state_kind_rules() -> None:
    from pathlib import Path as P

    from cleanname.core.models import MediaItem

    item = MediaItem(source=P("/a/b.mkv"), is_dir=False)
    item.target_path = P("/a/c.mkv")
    item.status = ItemStatus.READY
    assert state_kind(item) == style.STATE_READY
    item.status = ItemStatus.REVIEW
    assert state_kind(item) == style.STATE_REVIEW
    item.status = ItemStatus.CONFLICT
    assert state_kind(item) == style.STATE_ERROR
    item.status = ItemStatus.ERROR
    item.target_path = None
    assert state_kind(item) == style.STATE_ERROR
    item.status = ItemStatus.UNCHANGED
    assert state_kind(item) is None
    assert not style.state_icon(style.STATE_ERROR, True).isNull()


def test_shortcut_badge_is_a_count_and_dark_detection(window: MainWindow) -> None:
    from PySide6.QtGui import QPalette

    from cleanname.ui.shortcuts_panel import badge_text

    assert badge_text(4) == "4"
    palette = _dark_palette()
    assert style.theme_for(palette).dark and style.theme_for(palette).accent.name() == "#0a84ff"
    assert not style.theme_for(QPalette()).dark


def test_no_qt_thread_affinity_warning_during_add_verify_apply(window: MainWindow, qtbot, dl: Path, qt_thread_warnings) -> None:
    with wait_worker(qtbot, window.worker.finished):
        window.add_paths([dl])
    _idle(window, qtbot)
    window.add_shortcuts([dl])
    with wait_worker(qtbot, window.worker.verify_finished):
        window.verify()
    _idle(window, qtbot)
    assert window.session.pending_count > 0
    qtbot.waitUntil(window.apply_button.isEnabled)  # the source change settles on the next turn
    with wait_worker(qtbot, window.worker.apply_finished):
        window.apply_button.click()
    _idle(window, qtbot)
    window.shutdown()
    assert not [m for m in qt_thread_warnings if "thread" in m.lower() or "killTimer" in m]
