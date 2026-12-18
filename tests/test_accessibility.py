"""Accessible names of the painted controls, status text of the table, sunburst name (offscreen)."""

from __future__ import annotations

from PySide6.QtCore import Qt

from cleanname.core.config import Settings
from cleanname.ui.main_window import MainWindow
from cleanname.ui.table_model import COL_STATUS
from cleanname.ui.sunburst import SunburstChart
from cleanname.ui.widgets import ApplyButton, ControlButton
from helpers import build_plex_tree, wait_worker


def test_buttons_name_follows_text(qtbot) -> None:
    for button in (ControlButton("Clear"), ApplyButton("Apply")):
        qtbot.addWidget(button)
        assert button.accessibleName() == button.text() != ""
        button.setText("Other")
        assert button.accessibleName() == "Other"


def test_glyph_button_uses_tooltip(qtbot) -> None:
    button = ControlButton(glyph="menu")
    qtbot.addWidget(button)
    button.setToolTip("Menu")
    assert button.accessibleName() == "Menu"


def test_sunburst_has_name(qtbot) -> None:
    chart = SunburstChart()
    qtbot.addWidget(chart)
    assert chart.accessibleName()


def test_status_cell_has_text(qtbot, tmp_path) -> None:
    win = MainWindow(Settings())
    qtbot.addWidget(win)
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([build_plex_tree(tmp_path)])
    model = win.model
    col = model.column_of(COL_STATUS)
    index = model.index(0, col, model.index(0, 0))
    if not index.isValid():
        index = model.index(0, col)
    assert index.data(Qt.ItemDataRole.AccessibleTextRole)
