"""Modal sheet showing the progress of a scan: phase, current path, counters and a name journal.

Presentation only: the window feeds it with batches coming from the worker.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from cleanname.ui import style
from cleanname.ui.widgets import ElidedLabel

MAX_LOG_LINES = 3000
FOLDER_PREFIX = "▸ "
FILE_INDENT = "    "
PHASE_SCANNING = "Scanning folders…"
PHASE_ANALYZING = "Analyzing names…"


def counters_text(folders: int, files: int, media: int) -> str:
    return f"Folders {folders} · Files {files} · Media {media}"


def log_line(name: str, is_dir: bool) -> str:
    return f"{FOLDER_PREFIX}{name}" if is_dir else f"{FILE_INDENT}{name}"


class ScanDialog(QDialog):
    """Sheet attached to the window; Cancel while running, Done (default button) once finished."""

    cancel_requested = Signal()

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumSize(560, 420)
        self._finished = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(style.PAGE_MARGIN, style.PAGE_MARGIN, style.PAGE_MARGIN,
                                  style.PAGE_MARGIN)
        layout.setSpacing(10)
        self.title_label = QLabel(title)
        font = self.title_label.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() + 2)
        self.title_label.setFont(font)
        self.phase_label = QLabel(PHASE_SCANNING)
        self.path_label = ElidedLabel("")
        self.path_label.setEnabled(False)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.counters_label = QLabel(counters_text(0, 0, 0))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(MAX_LOG_LINES)
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        mono = QFont(mono)
        mono.setPointSize(10)
        self.log.setFont(mono)
        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        self.summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.summary_label.setVisible(False)
        self.button = QPushButton("Cancel")
        self.button.setAutoDefault(False)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.button)
        for widget in (self.title_label, self.phase_label, self.path_label, self.progress,
                       self.counters_label):
            layout.addWidget(widget)
        layout.addWidget(self.log, 1)
        layout.addWidget(self.summary_label)
        layout.addLayout(row)
        self.button.clicked.connect(self._on_button)

    # -- feeding -----------------------------------------------------------------------------
    def set_phase(self, text: str) -> None:
        self.phase_label.setText(text)

    def set_progress(self, done: int, total: int) -> None:
        """Percentage when ``total`` is known, indeterminate otherwise."""
        if total > 0:
            self.progress.setRange(0, 100)
            self.progress.setValue(min(100, round(100 * done / total)))
        else:
            self.progress.setRange(0, 0)

    def set_current_path(self, path: str) -> None:
        self.path_label.set_full_text(path)

    def set_counters(self, folders: int, files: int, media: int) -> None:
        self.counters_label.setText(counters_text(folders, files, media))

    def add_entries(self, entries: list[tuple[str, bool]]) -> None:
        """Append scanned names (``(name, is_dir)``) and follow the end of the journal."""
        if not entries:
            return
        lines = [log_line(n, d) for n, d in entries[-MAX_LOG_LINES:]]
        self.log.appendPlainText("\n".join(lines))
        bar = self.log.verticalScrollBar()
        bar.setValue(bar.maximum())

    def log_lines(self) -> list[str]:
        return self.log.toPlainText().splitlines()

    # -- end ---------------------------------------------------------------------------------
    @property
    def is_finished(self) -> bool:
        return self._finished

    def finish(self, summary: str, details: list[str] | None = None) -> None:
        """Show the summary (and the warnings) and turn Cancel into the default Done button."""
        self._finished = True
        self.phase_label.setText("Finished")
        self.path_label.set_full_text("")
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        text = summary
        if details:
            text += "\n" + "\n".join(details)
        self.summary_label.setText(text)
        self.summary_label.setVisible(True)
        self.button.setEnabled(True)
        self.button.setText("Done")
        self.button.setDefault(True)
        self.button.setAutoDefault(True)
        self.button.setFocus()

    def _on_button(self) -> None:
        if self._finished:
            self.accept()
            return
        self.button.setEnabled(False)
        self.button.setText("Cancelling…")
        self.cancel_requested.emit()

    def reject(self) -> None:
        if self._finished:
            super().reject()
        else:
            self._on_button()
