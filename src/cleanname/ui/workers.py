"""Background analysis: a QObject living in a QThread (scan then analyse, or re-analyse)."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot

from cleanname.core.scanner import ScanResult
from cleanname.core.session import Session

log = logging.getLogger(__name__)

PHASE_SCAN = "Scanning"
PHASE_ANALYZE = "Analyzing"
_PROGRESS_INTERVAL = 0.05


def needs_confirmation(result: ScanResult, allow_exceed_limit: bool) -> bool:
    """True when the UI must confirm a scan before its items are added and analysed."""
    return (result.limit_exceeded and not allow_exceed_limit) or bool(result.warnings)


class AnalysisWorker(QObject):
    """Runs session tasks off the UI thread.

    Call :meth:`add_paths` / :meth:`reanalyze` from the UI thread. When a scan needs a
    confirmation, the task waits until :meth:`proceed` is called from the UI thread.
    """

    progress = Signal(int, int, str)
    scan_finished = Signal(object)
    finished = Signal(bool)
    failed = Signal(str)

    _request_add = Signal(object, bool)
    _request_reanalyze = Signal()

    def __init__(self, session: Session, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self._cancel = threading.Event()
        self._decision = threading.Event()
        self._proceed = False
        self._last_emit = 0.0
        self._request_add.connect(self._run_add)
        self._request_reanalyze.connect(self._run_reanalyze)

    # -- UI-thread API -----------------------------------------------------------------------
    def add_paths(self, paths: list[Path], allow_exceed_limit: bool = False) -> None:
        self._cancel.clear()
        self._request_add.emit(list(paths), allow_exceed_limit)

    def reanalyze(self) -> None:
        self._cancel.clear()
        self._request_reanalyze.emit()

    def cancel(self) -> None:
        """Request cancellation of the running task (thread-safe)."""
        self._cancel.set()

    def proceed(self, accepted: bool) -> None:
        """Answer the confirmation requested after ``scan_finished`` (thread-safe)."""
        self._proceed = accepted
        self._decision.set()

    # -- helpers -----------------------------------------------------------------------------
    def _emit_progress(self, done: int, total: int, phase: str, *, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self._last_emit >= _PROGRESS_INTERVAL:
            self._last_emit = now
            self.progress.emit(done, total, phase)

    def _wait_decision(self) -> bool:
        while not self._decision.wait(0.05):
            if self._cancel.is_set():
                return False
        return self._proceed

    # -- tasks (run in the worker thread) ----------------------------------------------------
    @Slot(object, bool)
    def _run_add(self, paths: list[Path], allow_exceed_limit: bool) -> None:
        session = self.session
        try:
            self._decision.clear()
            self._proceed = False
            self._emit_progress(0, 0, PHASE_SCAN, force=True)
            result = session.scan_paths(
                paths, allow_exceed_limit=allow_exceed_limit, cancel=self._cancel,
                progress=lambda n: self._emit_progress(n, 0, PHASE_SCAN))
            if self._cancel.is_set():
                self.finished.emit(True)
                return
            self.scan_finished.emit(result)
            if needs_confirmation(result, allow_exceed_limit) and not self._wait_decision():
                self.finished.emit(self._cancel.is_set())
                return
            if not result.items:
                self.finished.emit(False)
                return
            previous_paths = list(session.input_paths)
            session.add_items(result.items, paths)
            ok = session.analyze(
                cancel=self._cancel,
                progress=lambda d, t: self._emit_progress(d, t, PHASE_ANALYZE))
            if not ok:  # cancelled: roll the addition back
                session.remove([i.id for i in result.items])
                session.input_paths = previous_paths
            self.finished.emit(not ok)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            log.exception("analysis failed")
            self.failed.emit(str(exc))
            self.finished.emit(False)

    @Slot()
    def _run_reanalyze(self) -> None:
        try:
            self._emit_progress(0, len(self.session.items), PHASE_ANALYZE, force=True)
            ok = self.session.analyze(
                cancel=self._cancel,
                progress=lambda d, t: self._emit_progress(d, t, PHASE_ANALYZE))
            self.finished.emit(not ok)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            log.exception("analysis failed")
            self.failed.emit(str(exc))
            self.finished.emit(False)
