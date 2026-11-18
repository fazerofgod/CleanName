"""History window: list of batches, detail of the selected one, undo of a chosen batch.

The dialog never touches the disk: it builds the undo plan to announce its conflicts, asks for
confirmation, then emits ``undo_requested`` so that the main window runs it in the worker.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cleanname.core.config import Settings
from cleanname.core.history import (
    KIND_APPLY,
    KIND_CLEANUP,
    KIND_EMPTY_QUARANTINE,
    KIND_UNDO,
    BatchSummary,
    HistoryStore,
)

_KIND_LABELS = {KIND_APPLY: "Apply", KIND_UNDO: "Undo", KIND_CLEANUP: "Cleanup",
                KIND_EMPTY_QUARANTINE: "Empty Quarantine"}
_UNDOABLE = (KIND_APPLY, KIND_CLEANUP)
_BATCH_COLUMNS = ["Date", "Type", "Operations", "Succeeded", "Failed", "Status"]
_OP_COLUMNS = ["Source → Target", "State", "Message"]


def batch_status(batch: BatchSummary) -> str:
    if batch.undone:
        return "Undone"
    return "Complete" if batch.complete else "Incomplete"


def _item(text: str, *, right: bool = False) -> QTableWidgetItem:
    cell = QTableWidgetItem(text)
    cell.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
    if right:
        cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return cell


def _table(columns: list[str]) -> QTableWidget:
    table = QTableWidget(0, len(columns))
    table.setHorizontalHeaderLabels(columns)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.verticalHeader().setVisible(False)
    table.setAlternatingRowColors(True)
    return table


class HistoryDialog(QDialog):
    #: emitted with the batch id once the user confirmed the undo
    undo_requested = Signal(str)

    def __init__(self, history: HistoryStore, settings: Settings, parent: QWidget | None = None, *,
                 confirm: Callable[[str, str], bool] | None = None) -> None:
        super().__init__(parent)
        self.history = history
        self.settings = settings
        self._confirm = confirm or self._ask
        self._batches: list[BatchSummary] = []
        self.setWindowTitle("History")
        self.resize(900, 560)

        self.batch_table = _table(_BATCH_COLUMNS)
        header = self.batch_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        self.op_table = _table(_OP_COLUMNS)
        op_header = self.op_table.horizontalHeader()
        op_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        op_header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        op_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.detail_label = QLabel("Select a batch to see its operations.")
        self.undo_button = QPushButton("Undo Selected Batch…")
        self.reveal_button = QPushButton("Reveal History Folder")
        close = QPushButton("Close")
        close.clicked.connect(self.close)

        lower = QWidget()
        lower_box = QVBoxLayout(lower)
        lower_box.setContentsMargins(0, 0, 0, 0)
        lower_box.addWidget(self.detail_label)
        lower_box.addWidget(self.op_table)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.batch_table)
        split.addWidget(lower)
        buttons = QHBoxLayout()
        buttons.addWidget(self.reveal_button)
        buttons.addStretch(1)
        buttons.addWidget(self.undo_button)
        buttons.addWidget(close)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)
        layout.addWidget(split)
        layout.addLayout(buttons)

        self.batch_table.itemSelectionChanged.connect(self._on_selection)
        self.undo_button.clicked.connect(self.undo_selected)
        self.reveal_button.clicked.connect(self.reveal_folder)
        self.refresh()

    # -- content -----------------------------------------------------------------------------
    def refresh(self) -> None:
        """Reload the batches (keeps the selection when the batch still exists)."""
        keep = self.selected_batch_id()
        self._batches = self.history.list_batches()
        table = self.batch_table
        table.blockSignals(True)
        table.setRowCount(len(self._batches))
        for row, batch in enumerate(self._batches):
            counts = batch.counts
            total = sum(counts.get(k, 0) for k in ("done", "failed", "skipped"))
            cells = [
                batch.created_at.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
                _KIND_LABELS.get(batch.kind, batch.kind),
                str(total), str(counts.get("done", 0)), str(counts.get("failed", 0)),
                batch_status(batch),
            ]
            for col, text in enumerate(cells):
                table.setItem(row, col, _item(text, right=col in (2, 3, 4)))
        table.blockSignals(False)
        index = next((i for i, b in enumerate(self._batches) if b.id == keep), -1)
        if index >= 0:
            table.selectRow(index)
        else:
            table.clearSelection()
        self._on_selection()

    def selected_batch_id(self) -> str | None:
        rows = self.batch_table.selectionModel().selectedRows() if self.batch_table.selectionModel() else []
        if not rows or rows[0].row() >= len(self._batches):
            return None
        return self._batches[rows[0].row()].id

    def _selected_batch(self) -> BatchSummary | None:
        batch_id = self.selected_batch_id()
        return next((b for b in self._batches if b.id == batch_id), None)

    def _on_selection(self) -> None:
        batch = self._selected_batch()
        self.op_table.setRowCount(0)
        self.undo_button.setEnabled(
            batch is not None and batch.kind in _UNDOABLE and not batch.undone)
        if batch is None:
            self.detail_label.setText("Select a batch to see its operations.")
            return
        record = self.history.load_batch(batch.id)
        self.detail_label.setText(f"{len(record.ops)} operations · mode {batch.mode or '?'}")
        self.op_table.setRowCount(len(record.ops))
        for row, op in enumerate(record.ops):
            self.op_table.setItem(row, 0, _item(f"{op.source} → {op.target}"))
            self.op_table.setItem(row, 1, _item(op.state))
            self.op_table.setItem(row, 2, _item(op.message))

    # -- actions -----------------------------------------------------------------------------
    def _ask(self, title: str, text: str) -> bool:
        answer = QMessageBox.question(
            self, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    def undo_selected(self) -> None:
        """Build the undo plan, announce its blocking conflicts, ask, then request the undo."""
        batch = self._selected_batch()
        if batch is None or batch.kind not in _UNDOABLE or batch.undone:
            return
        plan = self.history.build_undo_plan(batch.id, self.settings)
        blocked = plan.blocking_ops()
        total = len(plan.operations)
        what = "Restore this cleanup" if batch.kind == KIND_CLEANUP else "Undo this batch"
        text = f"{what} ({total} operation{'s' if total != 1 else ''})?"
        if blocked:
            lines = [f"{op.source.name}: {'; '.join(c.message for c in op.conflicts) or 'blocked'}"
                     for op in blocked[:8]]
            more = f"\n… and {len(blocked) - 8} more" if len(blocked) > 8 else ""
            text += (f"\n\n{len(blocked)} operation{'s' if len(blocked) != 1 else ''} cannot be undone "
                     "and will be skipped:\n" + "\n".join(lines) + more)
        if self._confirm("Undo Selected Batch", text):
            self.undo_requested.emit(batch.id)

    def reveal_folder(self) -> None:
        root = self.history.root
        if root.is_dir():
            subprocess.run(["open", str(root)], check=False)
        else:
            QMessageBox.information(self, "History", "There is no history yet.")
