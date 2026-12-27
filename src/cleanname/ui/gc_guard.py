"""Run the cyclic garbage collector on the GUI thread only.

Automatic collection runs on whichever thread allocates: on a worker it walks (and may free) widget
wrappers owned by the GUI thread, which segfaults in shiboken's ``tp_traverse``.
"""

from __future__ import annotations

import gc

import shiboken6
from PySide6.QtCore import QCoreApplication, QTimer

_INTERVAL_MS = 1000
_timer: QTimer | None = None


def install_gui_thread_gc() -> None:
    """Replace automatic collection with a timer of the application (call on the GUI thread; idempotent)."""
    global _timer
    if _timer is None or not shiboken6.isValid(_timer):
        _timer = QTimer(QCoreApplication.instance())
        _timer.timeout.connect(_collect)
        _timer.start(_INTERVAL_MS)
    gc.disable()


def _collect() -> None:
    for generation in (2, 1, 0):  # the oldest one due covers the younger ones
        if gc.get_count()[generation] > (gc.get_threshold()[generation] or 10):
            gc.collect(generation)
            return
