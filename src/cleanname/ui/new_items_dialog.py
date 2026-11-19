"""« New items detected » window: details of what the launch check found (presentation only)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QVBoxLayout, QWidget

from cleanname.core.shortcut_state import MAX_NEW_PER_SHORTCUT
from cleanname.ui import style
from cleanname.ui.widgets import ApplyButton, ControlButton

TITLE = "New items detected"


def limited_lines(items: list[str], limit: int = MAX_NEW_PER_SHORTCUT) -> list[str]:
    """At most ``limit`` items, then ``and N more``."""
    shown = [f"    {item}" for item in items[:limit]]
    if len(items) > limit:
        shown.append(f"    and {len(items) - limit} more")
    return shown


def report_text(new_items: dict[str, list[str]]) -> str:
    """One block per shortcut: its name, then its new items (50 at most)."""
    blocks = []
    for path, items in new_items.items():
        name = Path(path).name or path
        blocks.append("\n".join([f"{name} ({len(items)})", *limited_lines(items)]))
    return "\n\n".join(blocks)


class NewItemsDialog(QDialog):
    """Lists, per shortcut, the items to rename that were not pending at the last verification.

    ``Show`` accepts (the window keeps those items and comes to the front), ``Dismiss`` rejects.
    """

    def __init__(self, new_items: dict[str, list[str]], parent: QWidget | None = None, *,
                 details_only: bool = False) -> None:
        super().__init__(parent)
        self.setWindowTitle(TITLE)
        self.setMinimumSize(520, 360)
        total = sum(len(v) for v in new_items.values())
        layout = QVBoxLayout(self)
        layout.setContentsMargins(style.PAGE_MARGIN, style.PAGE_MARGIN, style.PAGE_MARGIN,
                                  style.PAGE_MARGIN)
        layout.setSpacing(12)
        self.title_label = QLabel(TITLE)
        font = self.title_label.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() + 3)
        self.title_label.setFont(font)
        noun = "item" if total == 1 else "items"
        where = f"{len(new_items)} {'shortcut' if len(new_items) == 1 else 'shortcuts'}"
        self.summary_label = QLabel(
            f"{total} new {noun} in {where}." if details_only else f"{total} new {noun} to rename in {where}.")
        self.summary_label.setWordWrap(True)
        self.report = QPlainTextEdit(report_text(new_items))
        self.report.setReadOnly(True)
        self.report.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.show_button = ApplyButton("Show")
        self.show_button.setDefault(not details_only)
        self.dismiss_button = ControlButton("Close" if details_only else "Dismiss")
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.dismiss_button)
        row.addWidget(self.show_button)
        self.show_button.setVisible(not details_only)
        for widget in (self.title_label, self.summary_label):
            layout.addWidget(widget)
        layout.addWidget(self.report, 1)
        layout.addLayout(row)
        self.show_button.clicked.connect(self.accept)
        self.dismiss_button.clicked.connect(self.reject)
