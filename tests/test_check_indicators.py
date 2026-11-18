"""The check indicators of item views: checked, partial and unchecked must look different."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTreeWidget, QTreeWidgetItem

from cleanname.ui import style


def _grab_tree(qtbot, state: Qt.CheckState) -> object:
    tree = QTreeWidget()
    tree.setHeaderHidden(True)
    tree.resize(160, 60)
    item = QTreeWidgetItem(tree)
    item.setText(0, "x")
    item.setCheckState(0, state)
    tree.setStyleSheet(style.check_indicator_css(style.current_theme(), "QTreeView"))
    qtbot.addWidget(tree)
    return tree.grab().toImage()


def test_indicator_images_differ_per_state():
    theme = style.current_theme()
    imgs = {s: style._indicator_image(theme, s, 2) for s in ("unchecked", "checked", "partial")}
    assert imgs["checked"] != imgs["partial"]
    assert imgs["checked"] != imgs["unchecked"]
    assert imgs["partial"] != imgs["unchecked"]
    assert style._indicator_image(theme, "checked_disabled", 2) != imgs["checked"]


def test_rendered_checked_differs_from_partial(qtbot):
    checked = _grab_tree(qtbot, Qt.CheckState.Checked)
    partial = _grab_tree(qtbot, Qt.CheckState.PartiallyChecked)
    unchecked = _grab_tree(qtbot, Qt.CheckState.Unchecked)
    assert checked != partial
    assert checked != unchecked
    assert partial != unchecked
