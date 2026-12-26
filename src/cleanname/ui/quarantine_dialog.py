"""Empty Quarantine: lists the quarantined files per folder and deletes them for good.

Presentation only: listing and deletion run in a :class:`CleanupWorker` (``list_quarantine`` is
read-only; ``Session.empty_quarantine`` goes through the executor). The deletion is PERMANENT and
is never presented as reversible: a typed confirmation is required.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cleanname.core import cleanup_view as view
from cleanname.core.history import HistoryStore
from cleanname.core.session import Session
from cleanname.ui import style
from cleanname.ui.cleanup_dialog import TypedConfirmDialog
from cleanname.ui.widgets import ApplyButton, ControlButton
from cleanname.ui.workers import CleanupWorker, WorkerThread

_COLUMNS = ["Folder", "Files", "Size"]


class EmptyQuarantineDialog(QDialog):
    busy_changed = Signal(bool)

    def __init__(self, session: Session, history: HistoryStore, parent: QWidget | None = None, *,
                 confirm_delete: Callable[[str], bool] | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.history = history
        self._confirm_delete = confirm_delete or self._ask_delete
        self.state = "listing"  # listing | ready | emptying | done
        self.listings: list = []
        self.results: list = []
        self.setWindowTitle("Empty Quarantine")
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.resize(640, 420)
        style.ThemeHook(self, lambda t: style.apply_window_background(self, t))

        self.worker = CleanupWorker(session)
        self._runner = WorkerThread(self.worker, self, "cleanname-quarantine")
        self.worker.quarantine_listed.connect(self._on_listed)
        self.worker.quarantine_emptied.connect(self._on_emptied)
        self.worker.failed.connect(self._on_failed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(style.PAGE_MARGIN, style.PAGE_MARGIN, style.PAGE_MARGIN,
                                  style.PAGE_MARGIN)
        layout.setSpacing(10)
        title = QLabel("Empty Quarantine")
        font = title.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() + 2)
        title.setFont(font)
        self.intro_label = QLabel(
            "Files that Clean Directory moved to quarantine, per folder. Emptying the quarantine "
            "deletes them permanently: they can no longer be restored.")
        self.intro_label.setWordWrap(True)
        self.table = QTableWidget(0, len(_COLUMNS))
        self.table.setHorizontalHeaderLabels(_COLUMNS)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.status_label = QLabel("Looking for quarantined files…")
        self.status_label.setWordWrap(True)
        self.warning_label = QLabel("Permanent — cannot be undone")
        style.themed_label_color(self.warning_label, lambda t: t.red, " font-weight: 600;")
        self.close_button = ControlButton("Close")
        self.empty_button = ApplyButton("Empty Quarantine…")
        self.empty_button.setEnabled(False)
        row = QHBoxLayout()
        row.addWidget(self.warning_label)
        row.addStretch(1)
        row.addWidget(self.close_button)
        row.addWidget(self.empty_button)
        for widget in (title, self.intro_label):
            layout.addWidget(widget)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.status_label)
        layout.addLayout(row)
        self.close_button.clicked.connect(self.reject)
        self.empty_button.clicked.connect(self.empty)

    def start(self) -> None:
        """List the quarantine of every folder of the session (read-only)."""
        self.state = "listing"
        self.worker.list_quarantine()

    # -- listing -----------------------------------------------------------------------------
    def _fill(self) -> None:
        self.table.setRowCount(len(self.listings))
        for row, listing in enumerate(self.listings):
            cells = [str(listing.root), str(len(listing.files)), view.human_size(listing.total_size)]
            for col, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                if col:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(row, col, cell)

    def _on_listed(self, listings: list) -> None:
        self.listings = [x for x in listings if x.files or x.dirs]
        self._fill()
        count, size = view.quarantine_totals(self.listings)
        self.state = "ready"
        if count:
            self.status_label.setText(f"{view.plural(count, 'file')} in quarantine · {view.human_size(size)}")
        else:
            self.status_label.setText("The quarantine is empty.")
        self.empty_button.setEnabled(count > 0)

    # -- emptying ----------------------------------------------------------------------------
    def empty(self) -> None:
        if self.state != "ready":
            return
        count, size = view.quarantine_totals(self.listings)
        if count == 0:
            return
        text = (f"Permanently delete {view.plural(count, 'file')} ({view.human_size(size)}) "
                "from the quarantine? This cannot be undone.")
        if not self._confirm_delete(text):
            return
        self.state = "emptying"
        self.empty_button.setEnabled(False)
        self.close_button.setEnabled(False)
        self.status_label.setText("Deleting…")
        self.busy_changed.emit(True)
        self.worker.empty_quarantine([x.root for x in self.listings], self.history)

    def _on_emptied(self, results: list) -> None:
        self.results = results
        deleted = failed = size = 0
        problems: list[str] = []
        for listing, report in results:
            if report is None:
                continue
            sm = report.summary()
            deleted += sm["done"]
            failed += sm["failed"] + sm["skipped"]
            size += listing.total_size if not (sm["failed"] or sm["skipped"]) else 0
            problems += [f"{r.source.name}: {r.message}" for r in report.results
                         if r.state.value in ("failed", "skipped")]
        text = f"Permanently deleted {view.plural(deleted, 'file')}"
        text += f" ({view.human_size(size)})." if size else "."
        if failed:
            text += f" {view.plural(failed, 'file')} could not be deleted:\n" + "\n".join(problems[:8])
        self.status_label.setText(text + " This cannot be undone.")
        self.state = "done"
        self.close_button.setEnabled(True)
        self.close_button.setText("Done")
        self.busy_changed.emit(False)
        self.table.setRowCount(0)

    def _on_failed(self, message: str) -> None:
        was = self.state
        QMessageBox.critical(self, "Empty Quarantine", message)
        self.state = "ready" if was == "emptying" else "done"
        self.close_button.setEnabled(True)
        self.empty_button.setEnabled(self.state == "ready")
        if was == "emptying":
            self.busy_changed.emit(False)

    def _ask_delete(self, text: str) -> bool:
        return TypedConfirmDialog.ask("Empty Quarantine", text, self)

    # -- closing -----------------------------------------------------------------------------
    def reject(self) -> None:
        if self.state != "emptying":
            super().reject()

    def done(self, result: int) -> None:  # noqa: A003 - Qt API
        if self.state == "emptying":
            return
        self._runner.stop()
        super().done(result)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.state in ("emptying",):
            event.ignore()
            return
        self._runner.stop()  # also for a dialog that was never shown (the thread must not outlive it)
        super().closeEvent(event)

    def deleteLater(self) -> None:  # noqa: N802 - Qt API
        # never while the worker thread still runs Python: destroying the widgets then races PySide's garbage
        # collector in that thread (SIGSEGV in SbkObject_tp_traverse); the deletion waits for the thread's end
        if not self._runner.run_when_finished(self._delete_now):
            super().deleteLater()

    def _delete_now(self) -> None:
        super().deleteLater()  # deleteLater twice is harmless
