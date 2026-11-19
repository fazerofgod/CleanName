"""Non-modal banner shown above the list when the launch check found new items (presentation only)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from cleanname.ui import style
from cleanname.ui.widgets import ApplyButton, ControlButton

REVIEW_TEXT = "Review & Rename"
DISMISS_TEXT = "Dismiss"
DETAILS_TEXT = "Details"
OUTER_MARGIN = 20


def banner_text(folders: int, files: int, shortcut_names: list[str]) -> str:
    """« 3 new folders · 12 new files in Films, Series »."""
    parts = []
    if folders:
        parts.append(f"{folders} new {'folder' if folders == 1 else 'folders'}")
    if files:
        parts.append(f"{files} new {'file' if files == 1 else 'files'}")
    text = " · ".join(parts)
    return f"{text} in {', '.join(shortcut_names)}" if shortcut_names else text


class StartupBanner(QWidget):
    """Rounded, lightly accent-tinted strip with Review & Rename, Dismiss and a discreet Details link."""

    review_requested = Signal()
    dismissed = Signal()
    details_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setVisible(False)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(OUTER_MARGIN, OUTER_MARGIN, OUTER_MARGIN, 0)
        self.frame = QFrame()
        self.frame.setObjectName("startupBanner")
        outer.addWidget(self.frame)
        row = QHBoxLayout(self.frame)
        row.setContentsMargins(14, 10, 14, 10)
        row.setSpacing(10)
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.label.setObjectName("startupBannerText")
        self.details_button = QPushButton(DETAILS_TEXT)
        self.details_button.setObjectName("startupBannerLink")
        self.details_button.setFlat(True)
        self.details_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.details_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.dismiss_button = ControlButton(DISMISS_TEXT)
        self.review_button = ApplyButton(REVIEW_TEXT)
        row.addWidget(self.label, 1)
        row.addWidget(self.details_button)
        row.addWidget(self.dismiss_button)
        row.addWidget(self.review_button)
        self.review_button.clicked.connect(self.review_requested)
        self.dismiss_button.clicked.connect(self.dismissed)
        self.details_button.clicked.connect(self.details_requested)
        style.ThemeHook(self, lambda t: style.apply_window_background(self, t))  # no transparent margins
        style.ThemeWatcher(self, self._css)

    @staticmethod
    def _css(t: style.Theme) -> str:
        tint = style.css(style.blend(t.window, t.accent, 0.16 if t.dark else 0.10))
        edge = style.css(style.blend(t.window, t.accent, 0.40))
        return (f"#startupBanner {{ background: {tint}; border: 1px solid {edge}; border-radius: 10px; }}"
                f"#startupBannerText {{ background: transparent; }}"
                f"#startupBannerLink {{ background: transparent; border: none; padding: 0 4px; "
                f"color: {style.css(t.accent)}; }}")

    def show_findings(self, text: str) -> None:
        self.label.setText(text)
        self.setVisible(True)

    def dismiss(self) -> None:
        self.setVisible(False)
