"""Yellow banners above the list: what must be moved, grouped or created besides renaming.

Same look as the blue startup banner, amber variant with a warning icon. One banner per media, at
most :data:`MAX_BANNERS` shown, then « and N more… » which opens the full list (presentation only).
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QStyle, QVBoxLayout, QWidget

from cleanname.core.structural import StructuralChange
from cleanname.ui import style

MAX_BANNERS = 3
FINDER_TEXT = "Show in Finder"
SELECT_TEXT = "Select"
DISMISS_TEXT = "Dismiss"
OUTER_MARGIN = 20


def more_text(count: int) -> str:
    return f"and {count} more…"


def change_key(change: StructuralChange) -> tuple[str, tuple[str, ...]]:
    """Identity of a banner: it comes back when the actions of the media change."""
    return change.media, tuple(change.actions)


def _link(text: str) -> QPushButton:
    button = QPushButton(text)
    button.setObjectName("structuralLink")
    button.setFlat(True)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    return button


class StructuralBanners(QWidget):
    """Stack of yellow banners (max 3) with the « and N more… » panel."""

    reveal_requested = Signal(object)  # Path
    select_requested = Signal(object)  # list[str] of item ids

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setVisible(False)
        self._changes: list[StructuralChange] = []
        self._dismissed: set[tuple[str, tuple[str, ...]]] = set()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(OUTER_MARGIN, 10, OUTER_MARGIN, 0)
        outer.setSpacing(6)
        self._rows = QVBoxLayout()
        self._rows.setSpacing(6)
        outer.addLayout(self._rows)
        self.more_button = _link("")
        outer.addWidget(self.more_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.more_button.clicked.connect(self._toggle_panel)
        self.panel = QFrame()
        self.panel.setObjectName("structuralPanel")
        self._panel_rows = QVBoxLayout(self.panel)
        self._panel_rows.setContentsMargins(8, 6, 8, 6)
        self._panel_rows.setSpacing(4)
        self.panel.setVisible(False)
        outer.addWidget(self.panel)
        style.ThemeHook(self, lambda t: style.apply_window_background(self, t))
        style.ThemeWatcher(self, self._css)

    @staticmethod
    def _css(t: style.Theme) -> str:
        tint = style.css(style.blend(t.window, t.orange, 0.20 if t.dark else 0.14))
        edge = style.css(style.blend(t.window, t.orange, 0.55))
        return (f"#structuralBanner, #structuralPanel {{ background: {tint}; border: 1px solid {edge}; "
                f"border-radius: 10px; }}"
                f"#structuralText, #structuralIcon {{ background: transparent; }}"
                f"#structuralLink {{ background: transparent; border: none; padding: 0 4px; "
                f"color: {style.css(t.accent)}; }}")

    # -- model ---------------------------------------------------------------------------------
    @property
    def visible_changes(self) -> list[StructuralChange]:
        return [c for c in self._changes if change_key(c) not in self._dismissed]

    def set_changes(self, changes: list[StructuralChange]) -> None:
        """Show ``changes`` (dismissed ones stay hidden until their actions change)."""
        self._changes = list(changes)
        current = {change_key(c) for c in changes}
        self._dismissed &= current  # a banner whose plan changed is new again
        self._rebuild()

    def dismiss(self, change: StructuralChange) -> None:
        self._dismissed.add(change_key(change))
        self._rebuild()

    # -- widgets -------------------------------------------------------------------------------
    def _row(self, change: StructuralChange) -> QFrame:
        frame = QFrame()
        frame.setObjectName("structuralBanner")
        row = QHBoxLayout(frame)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(8)
        icon = QLabel()
        icon.setObjectName("structuralIcon")
        icon.setPixmap(self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning).pixmap(16, 16))
        label = QLabel(change.text)
        label.setObjectName("structuralText")
        label.setWordWrap(True)
        label.setToolTip("\n".join(change.actions))
        finder, select, dismiss = _link(FINDER_TEXT), _link(SELECT_TEXT), _link(DISMISS_TEXT)
        finder.clicked.connect(lambda: self.reveal_requested.emit(Path(change.folder)))
        select.clicked.connect(lambda: self.select_requested.emit(list(change.item_ids)))
        dismiss.clicked.connect(lambda: self.dismiss(change))
        row.addWidget(icon)
        row.addWidget(label, 1)
        for button in (finder, select, dismiss):
            row.addWidget(button)
        return frame

    @staticmethod
    def _clear(layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _rebuild(self) -> None:
        shown = self.visible_changes
        self._clear(self._rows)
        for change in shown[:MAX_BANNERS]:
            self._rows.addWidget(self._row(change))
        rest = len(shown) - MAX_BANNERS
        self.more_button.setVisible(rest > 0)
        if rest > 0:
            self.more_button.setText(more_text(rest))
        self._clear(self._panel_rows)
        if rest > 0:
            for change in shown:
                self._panel_rows.addWidget(self._row(change))
        else:
            self.panel.setVisible(False)
        self.setVisible(bool(shown))

    def _toggle_panel(self) -> None:
        self.panel.setVisible(not self.panel.isVisibleTo(self))
