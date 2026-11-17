"""Background tasks: a QObject living in a QThread (add, re-analyse, verify, apply, undo)."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot

from cleanname.core.history import HistoryStore
from cleanname.core.session import Session

log = logging.getLogger(__name__)

PHASE_SCAN = "Scanning"
PHASE_ANALYZE = "Analyzing"
PHASE_VERIFY = "Verifying"
PHASE_APPLY = "Renaming"
PHASE_UNDO = "Undoing"
_PROGRESS_INTERVAL = 0.05


class AnalysisWorker(QObject):
    """Runs session tasks off the UI thread.

    Call the task methods from the UI thread; results come back through signals. The worker
    never touches the disk itself: renames go through ``Session.apply`` (the executor).
    """

    progress = Signal(int, int, str)
    scan_finished = Signal(object)  # ScanResult of an add (before the analysis)
    verify_finished = Signal(object)  # VerifyResult
    apply_finished = Signal(object)  # ExecutionReport
    undo_finished = Signal(object)  # ExecutionReport | None
    finished = Signal(bool)  # cancelled
    failed = Signal(str)

    _request_add = Signal(object, bool)
    _request_reanalyze = Signal()
    _request_verify = Signal(object)
    _request_apply = Signal(object)
    _request_undo = Signal(object)
    _request_undo_batch = Signal(object, str)

    def __init__(self, session: Session, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self._cancel = threading.Event()
        self._last_emit = 0.0
        self._request_add.connect(self._run_add)
        self._request_reanalyze.connect(self._run_reanalyze)
        self._request_verify.connect(self._run_verify)
        self._request_apply.connect(self._run_apply)
        self._request_undo.connect(self._run_undo)
        self._request_undo_batch.connect(self._run_undo_batch)

    # -- UI-thread API -----------------------------------------------------------------------
    def add_paths(self, paths: list[Path], allow_exceed_limit: bool = False) -> None:
        self._cancel.clear()
        self._request_add.emit(list(paths), allow_exceed_limit)

    def reanalyze(self) -> None:
        self._cancel.clear()
        self._request_reanalyze.emit()

    def verify(self, bookmarks: list[str] | None = None) -> None:
        """Verify ``bookmarks`` (None: all of them)."""
        self._cancel.clear()
        self._request_verify.emit(None if bookmarks is None else list(bookmarks))

    def apply(self, history: HistoryStore) -> None:
        self._cancel.clear()
        self._request_apply.emit(history)

    def undo(self, history: HistoryStore) -> None:
        self._cancel.clear()
        self._request_undo.emit(history)

    def undo_batch(self, history: HistoryStore, batch_id: str) -> None:
        self._cancel.clear()
        self._request_undo_batch.emit(history, batch_id)

    def cancel(self) -> None:
        """Request cancellation of the running task (thread-safe)."""
        self._cancel.set()

    # -- helpers -----------------------------------------------------------------------------
    def _emit_progress(self, done: int, total: int, phase: str, *, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self._last_emit >= _PROGRESS_INTERVAL:
            self._last_emit = now
            self.progress.emit(done, total, phase)

    def _fail(self, what: str, exc: Exception) -> None:
        log.exception("%s failed", what)
        self.failed.emit(f"{what}: {exc}")
        self.finished.emit(False)

    # -- tasks (run in the worker thread) ----------------------------------------------------
    @Slot(object, bool)
    def _run_add(self, paths: list[Path], allow_exceed_limit: bool) -> None:
        session = self.session
        try:
            self._emit_progress(0, 0, PHASE_SCAN, force=True)
            before = {i.id for i in session.items}
            previous_paths = list(session.input_paths)
            result = session.add_paths(
                paths, cancel=self._cancel, allow_exceed_limit=allow_exceed_limit,
                progress=lambda n: self._emit_progress(n, 0, PHASE_SCAN))
            self.scan_finished.emit(result)
            if result.limit_exceeded and not allow_exceed_limit:
                self.finished.emit(False)  # nothing was added: the UI may ask and retry
                return
            if self._cancel.is_set() or not result.items:
                self._rollback(before, previous_paths)
                self.finished.emit(self._cancel.is_set())
                return
            ok = session.analyze(cancel=self._cancel,
                                 progress=lambda d, t: self._emit_progress(d, t, PHASE_ANALYZE))
            if not ok:  # cancelled: roll the addition back
                self._rollback(before, previous_paths)
            else:
                session.refresh_plan()
            self.finished.emit(not ok)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The analysis", exc)

    def _rollback(self, before: set[str], previous_paths: list[Path]) -> None:
        self.session.remove([i.id for i in self.session.items if i.id not in before])
        self.session.input_paths = previous_paths

    @Slot()
    def _run_reanalyze(self) -> None:
        try:
            self._emit_progress(0, len(self.session.items), PHASE_ANALYZE, force=True)
            ok = self.session.analyze(
                cancel=self._cancel, progress=lambda d, t: self._emit_progress(d, t, PHASE_ANALYZE))
            if ok:
                self.session.refresh_plan()
            self.finished.emit(not ok)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The analysis", exc)

    @Slot(object)
    def _run_verify(self, bookmarks: list[str] | None) -> None:
        try:
            self._emit_progress(0, 0, PHASE_VERIFY, force=True)
            result = self.session.verify(bookmarks, cancel=self._cancel)
            self.session.refresh_plan()
            self.verify_finished.emit(result)
            self.finished.emit(self._cancel.is_set())
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The verification", exc)

    @Slot(object)
    def _run_apply(self, history: HistoryStore) -> None:
        try:
            self._emit_progress(0, 0, PHASE_APPLY, force=True)
            report = self.session.apply(
                history, cancel=self._cancel,
                progress=lambda d, t, _op: self._emit_progress(d, t, PHASE_APPLY))
            self.apply_finished.emit(report)
            self.finished.emit(report.cancelled)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("Apply", exc)

    @Slot(object)
    def _run_undo(self, history: HistoryStore) -> None:
        try:
            self._emit_progress(0, 0, PHASE_UNDO, force=True)
            report = self.session.undo_last(history)
            self.undo_finished.emit(report)
            self.finished.emit(False)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("Undo", exc)

    @Slot(object, str)
    def _run_undo_batch(self, history: HistoryStore, batch_id: str) -> None:
        try:
            self._emit_progress(0, 0, PHASE_UNDO, force=True)
            report = self.session.undo_batch(history, batch_id)
            self.undo_finished.emit(report)
            self.finished.emit(False)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("Undo", exc)
