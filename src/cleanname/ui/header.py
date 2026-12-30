"""Single-line header of the right column: views and filters on the left; collections, naming, clean, refresh and Apply on the right."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QMenu, QWidget

from cleanname.ui import style
from cleanname.ui.widgets import ApplyButton, ControlButton, SearchField, SegmentedControl, StyledComboBox

HEADER_V_MARGIN = 12
SEARCH_WIDTH = 120  # at least; it fills the sidebar


def apply_text(count: int | None, held_back: str = "", hidden: int = 0) -> str:
    """Label of the Apply button: ``Apply N changes`` (``Apply 1 change``), ``Nothing to apply`` at 0.

    ``None``: the plan is being checked in the background (``Checking…``). ``held_back``: what to say
    instead of "Nothing to apply" at 0 when operations exist but wait (stale or offline shortcuts).
    ``hidden``: operations among ``count`` whose row the filters hide.
    """
    if count is None:
        return "Checking…"
    if count <= 0:
        return held_back or "Nothing to apply"
    if hidden:
        return f"Apply ({count}) · {hidden} hidden"
    return f"Apply {count} change" if count == 1 else f"Apply {count} changes"


class HeaderBar(QWidget):
    """One row, 20 px side margins and 12 px top and bottom.

    Left to right: views, type filter, status filter, stretch, collections, naming format, the broom (Clean
    Directory), Refresh and Apply. All controls are 32 px high and share the same vertical centre.
    ``tools`` (the ⚙ menu button and the search) sits on top of the sidebar, and here when the sidebar is hidden.
    """

    def __init__(self, view_labels: list[str], type_filters: list[tuple[str, str]],
                 status_filters: list[tuple[str, str]], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("headerBar")
        grid = self._grid = QGridLayout(self)
        grid.setContentsMargins(style.PAGE_MARGIN, HEADER_V_MARGIN, style.PAGE_MARGIN, HEADER_V_MARGIN)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(3)
        self.segmented = SegmentedControl(view_labels)  # wired by the window
        self.type_combo = StyledComboBox()
        for label, key in type_filters:
            self.type_combo.addItem(label, key)
        self.type_combo.setToolTip("Filter by type")
        self.status_combo = StyledComboBox()
        for label, key in status_filters:
            self.status_combo.addItem(label, key)
        self.status_combo.setToolTip("Filter by status")
        self.search = SearchField()
        self.search.setPlaceholderText("Search")
        self.search.setMinimumWidth(SEARCH_WIDTH)
        self.apply_button = ApplyButton(apply_text(0))
        self.apply_button.setToolTip("Rename everything now (⌘↩)")
        self.apply_button.setDefault(True)
        self.collection_button = ControlButton(glyph="collection")
        self.collection_button.setToolTip("Group films by collection…")
        self.naming_button = ControlButton(glyph="naming")
        self.naming_button.setToolTip("Naming format…")
        self.clean_button = ControlButton(glyph="broom")
        self.clean_button.setToolTip("Clean Directory… (⇧⌘K)")
        self.verify_button = ControlButton("Refresh")  # text only: ControlButton has no glyph + text
        self.verify_button.setToolTip("Refresh (⌘R)")
        self.menu_button = ControlButton(glyph="gear")
        self.menu_button.setToolTip("Menu")
        self._menu: QMenu | None = None
        self.tools = QWidget()
        tools = QHBoxLayout(self.tools)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(8)
        tools.addWidget(self.menu_button)
        tools.addWidget(self.search, 1)
        row = [self.tools, self.segmented, self.type_combo, self.status_combo, None, self.collection_button,
               self.naming_button, self.clean_button, self.verify_button, self.apply_button]
        for column, widget in enumerate(row):
            if widget is not None:
                grid.addWidget(widget, 0, column, Qt.AlignmentFlag.AlignVCenter)
        grid.setColumnStretch(4, 1)

    def take_tools(self) -> None:
        """Bring the menu and the search back here (the sidebar that holds them is hidden)."""
        self._grid.addWidget(self.tools, 0, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_menu(self, menu: QMenu) -> None:
        """Attach the ⚙ menu (built by the window)."""
        self._menu = menu
        self.menu_button.setMenu(menu)

    @property
    def menu(self) -> QMenu | None:
        return self._menu

    def set_pending(self, count: int | None, held_back: str = "", hidden: int = 0) -> None:
        self.apply_button.setText(apply_text(count, held_back, hidden))
        self.apply_button.updateGeometry()

    def paintEvent(self, _event) -> None:  # noqa: N802
        t = style.current_theme()
        p = QPainter(self)
        p.fillRect(self.rect(), style.window_gradient(self.rect(), t))
        p.setPen(QPen(t.separator, 1))
        p.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        p.end()
