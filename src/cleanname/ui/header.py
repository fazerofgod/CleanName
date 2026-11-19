"""Single-line window header: view switch, filters, search, Apply (with its caption) and the menu button."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import QGridLayout, QLabel, QMenu, QWidget

from cleanname.ui import style
from cleanname.ui.widgets import ApplyButton, ControlButton, SearchField, SegmentedControl, StyledComboBox

HEADER_V_MARGIN = 12
SEARCH_WIDTH = 220


def changes_text(count: int, scoped: bool = False) -> str:
    """Caption under the Apply button (``scoped``: a shortcut filters the lists, Apply stays global)."""
    if count <= 0:
        return "Nothing to apply"
    text = f"{count} change" if count == 1 else f"{count} changes"
    return f"{text} (all shortcuts)" if scoped else text


class HeaderBar(QWidget):
    """One row, 20 px side margins and 12 px top and bottom.

    Left to right: Files | Folders, type filter, status filter, stretch, search, Apply (caption
    below it) and the ☰ menu button. All controls are 32 px high and share the vertical centre of
    the Apply button (they sit in the same grid row; only the caption has a row of its own).
    """

    def __init__(self, labels: list[str], type_filters: list[tuple[str, str]],
                 status_filters: list[tuple[str, str]], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("headerBar")
        grid = QGridLayout(self)
        grid.setContentsMargins(style.PAGE_MARGIN, HEADER_V_MARGIN, style.PAGE_MARGIN, HEADER_V_MARGIN)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(3)
        self.segmented = SegmentedControl(labels)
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
        self.search.setFixedWidth(SEARCH_WIDTH)
        self.apply_button = ApplyButton("Apply")
        self.apply_button.setToolTip("Rename everything now (⌘↩)")
        self.apply_button.setDefault(True)
        self.apply_caption = QLabel(changes_text(0))
        self.apply_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.menu_button = ControlButton(glyph="menu")
        self.menu_button.setToolTip("Menu")
        self._menu: QMenu | None = None
        row = [self.segmented, self.type_combo, self.status_combo, None, self.search,
               self.apply_button, self.menu_button]
        for column, widget in enumerate(row):
            if widget is not None:
                grid.addWidget(widget, 0, column, Qt.AlignmentFlag.AlignVCenter)
        grid.setColumnStretch(3, 1)
        grid.addWidget(self.apply_caption, 1, 5)
        style.ThemeHook(self, self._recolor)

    def _recolor(self, t: style.Theme) -> None:
        self.apply_caption.setStyleSheet(f"color: {style.css(t.dim)}; font-size: 11px;")

    def set_menu(self, menu: QMenu) -> None:
        """Attach the ☰ menu (built by the window)."""
        self._menu = menu
        self.menu_button.setMenu(menu)

    @property
    def menu(self) -> QMenu | None:
        return self._menu

    def set_pending(self, count: int, scoped: bool = False) -> None:
        self.apply_caption.setText(changes_text(count, scoped))

    def paintEvent(self, _event) -> None:  # noqa: N802
        t = style.current_theme()
        p = QPainter(self)
        p.fillRect(self.rect(), style.window_gradient(self.rect(), t))
        p.setPen(QPen(t.separator, 1))
        p.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        p.end()
