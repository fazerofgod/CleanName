"""A dialog is never destroyed while its worker thread still runs Python (PySide GC race: SIGSEGV in tp_traverse)."""

from __future__ import annotations

import time

from PySide6.QtCore import QTimer
from shiboken6 import isValid

from cleanname.core.config import Settings
from cleanname.core.history import HistoryStore
from cleanname.core.session import Session
from cleanname.ui.cleanup_dialog import CleanupDialog
from cleanname.ui.quarantine_dialog import EmptyQuarantineDialog


def _busy_then_delete(qtbot, dialog) -> None:
    started: list[bool] = []
    # a task running in the worker thread (QTimer with the worker as context runs there)
    QTimer.singleShot(0, dialog.worker, lambda: (started.append(True), time.sleep(0.4)))
    qtbot.waitUntil(lambda: bool(started), timeout=5000)
    dialog.deleteLater()
    qtbot.wait(50)
    assert isValid(dialog)                          # postponed: the task is still running
    qtbot.waitUntil(lambda: not isValid(dialog), timeout=5000)


def test_cleanup_dialog_deletion_waits_for_its_thread(qtbot) -> None:
    _busy_then_delete(qtbot, CleanupDialog(Session(Settings()), HistoryStore()))


def test_quarantine_dialog_deletion_waits_for_its_thread(qtbot) -> None:
    _busy_then_delete(qtbot, EmptyQuarantineDialog(Session(Settings()), HistoryStore()))


def test_idle_dialog_is_deleted_at_once(qtbot) -> None:
    d = CleanupDialog(Session(Settings()), HistoryStore())
    d.close()                                        # stops the thread
    d.deleteLater()
    qtbot.waitUntil(lambda: not isValid(d), timeout=2000)
