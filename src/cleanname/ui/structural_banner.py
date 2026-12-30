"""Yellow banner above the list: « N folder moves / merges to review » with a link to the Actions view.

Same look as the blue startup banner, amber variant with a warning icon (presentation only).
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QStyle, QVBoxLayout, QWidget

from cleanname.core.problems import FIX_LABEL
from cleanname.ui import style

REVIEW_TEXT = "Review"
SHOW_TEXT = "Show Errors"
FIX_TOOLTIP = "Proposes new names in the list. No file is touched until you click Apply."
OUTER_MARGIN = 20


def pending_text(count: int) -> str:
    return f"{count} folder {'move / merge' if count == 1 else 'moves / merges'} to review"


class PendingActionsBanner(QWidget):
    """One amber strip: the number of pending actions of the source on screen and a Review link."""

    review_requested = Signal()
    tint = "orange"  # theme colour

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setVisible(False)
        self._count = 0
        outer = QVBoxLayout(self)
        outer.setContentsMargins(OUTER_MARGIN, 10, OUTER_MARGIN, 0)
        self.frame = QFrame()
        self.frame.setObjectName("structuralBanner")
        outer.addWidget(self.frame)
        row = QHBoxLayout(self.frame)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(8)
        icon = QLabel()
        icon.setObjectName("structuralIcon")
        icon.setPixmap(self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning).pixmap(16, 16))
        self.label = QLabel()
        self.label.setObjectName("structuralText")
        self.review_button = QPushButton(REVIEW_TEXT)
        self.review_button.setObjectName("structuralLink")
        self.review_button.setFlat(True)
        self.review_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.review_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.review_button.clicked.connect(self.review_requested)
        row.addWidget(icon)
        row.addWidget(self.label, 1)
        row.addWidget(self.review_button)
        style.ThemeHook(self, lambda t: style.apply_window_background(self, t))
        style.ThemeWatcher(self, self._css)

    def _css(self, t: style.Theme) -> str:
        color = getattr(t, self.tint)
        tint = style.css(style.blend(t.window, color, 0.20 if t.dark else 0.14))
        edge = style.css(style.blend(t.window, color, 0.55))
        return (f"#structuralBanner {{ background: {tint}; border: 1px solid {edge}; border-radius: 10px; }}"
                f"#structuralText, #structuralIcon {{ background: transparent; }}"
                f"#structuralLink {{ background: transparent; border: none; padding: 0 4px; "
                f"color: {style.css(t.accent)}; }}")

    @property
    def count(self) -> int:
        return self._count

    def set_count(self, count: int, *, allowed: bool = True) -> None:
        """Show the banner for ``count`` actions; hidden when there are none or ``allowed`` is False."""
        self._count = count
        self.label.setText(pending_text(count))
        self.setVisible(allowed and count > 0)


class ErrorsBanner(PendingActionsBanner):
    """Red strip: the items in error of the source on screen, with Fix Errors when the app can solve some."""

    tint = "red"

    def set_errors(self, total: int, fixable: int, *, allowed: bool = True) -> None:
        self._count = total
        text = f"{total} {'error' if total == 1 else 'errors'}"
        if fixable == total:
            text += ": CleanName can fix it" if total == 1 else ": CleanName can fix them all"
        elif fixable:
            text += f": CleanName can fix {fixable}, the others need you (hover a row to see how)"
        else:
            text += ": hover the row to see how to solve it" if total == 1 else ": hover a row to see how to solve it"
        self.label.setText(text)
        self.review_button.setText(FIX_LABEL if fixable else SHOW_TEXT)
        self.review_button.setToolTip(FIX_TOOLTIP if fixable else "List only the items in error")
        self.setVisible(allowed and total > 0)
