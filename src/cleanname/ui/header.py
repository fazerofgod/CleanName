"""Window header (view switch, add buttons, search, Apply) and the filter bar below it."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from cleanname.ui import style
from cleanname.ui.widgets import SegmentedControl

_HEADER_V_MARGIN = 14
_SEARCH_WIDTH = 220


def changes_text(count: int) -> str:
    """Caption under the Apply button."""
    if count <= 0:
        return "Nothing to apply"
    return f"{count} change" if count == 1 else f"{count} changes"


def _header_qss(t: style.Theme) -> str:
    return (style.pill_qss(t, "QPushButton#pill") + style.apply_button_qss(t) + style.field_qss(t)
            + f"QFrame#vline {{ background: {t.separator.name()}; border: none; }}"
            f"QLabel#caption {{ color: {t.dim.name()}; font-size: 11px; }}")


class HeaderBar(QWidget):
    """Custom header replacing the toolbar: generous 20 px side margins, 14 px top and bottom."""

    def __init__(self, labels: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("headerBar")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(style.PAGE_MARGIN, _HEADER_V_MARGIN, style.PAGE_MARGIN,
                                  _HEADER_V_MARGIN)
        layout.setSpacing(10)
        self.segmented = SegmentedControl(labels)
        layout.addWidget(self.segmented)
        layout.addSpacing(6)
        self.add_files_button = self._pill("Add Files…")
        self.add_folder_button = self._pill("Add Folder…")
        layout.addWidget(self.add_files_button)
        layout.addWidget(self.add_folder_button)
        layout.addStretch(1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(_SEARCH_WIDTH)
        layout.addWidget(self.search)
        self.separator = QFrame()
        self.separator.setObjectName("vline")
        self.separator.setFixedWidth(1)
        self.separator.setFixedHeight(28)
        layout.addWidget(self.separator)
        block = QVBoxLayout()
        block.setSpacing(3)
        self.apply_button = QPushButton("Apply")
        self.apply_button.setObjectName("applyButton")
        self.apply_button.setToolTip("Rename everything now (⌘↩)")
        self.apply_button.setDefault(True)
        self.apply_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.apply_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.apply_caption = QLabel(changes_text(0))
        self.apply_caption.setObjectName("caption")
        self.apply_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        block.addWidget(self.apply_button)
        block.addWidget(self.apply_caption)
        layout.addLayout(block)
        style.ThemeWatcher(self, _header_qss)

    @staticmethod
    def _pill(text: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("pill")
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return button

    def set_pending(self, count: int) -> None:
        self.apply_caption.setText(changes_text(count))


class FilterBar(QWidget):
    """Thin secondary bar with the Type and Status filters (same 20 px side margins)."""

    def __init__(self, type_filters: list[tuple[str, str]], status_filters: list[tuple[str, str]],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("filterBar")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(style.PAGE_MARGIN, 0, style.PAGE_MARGIN, 10)
        layout.setSpacing(8)
        self.type_combo = QComboBox()
        for label, key in type_filters:
            self.type_combo.addItem(label, key)
        self.type_combo.setToolTip("Filter by type")
        self.status_combo = QComboBox()
        for label, key in status_filters:
            self.status_combo.addItem(label, key)
        self.status_combo.setToolTip("Filter by status")
        layout.addWidget(self.type_combo)
        layout.addWidget(self.status_combo)
        layout.addStretch(1)
        style.ThemeWatcher(self, style.field_qss)
