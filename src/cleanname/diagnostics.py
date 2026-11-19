"""Freeze diagnostics: a UI watchdog (stack dump on a blocked event loop) and an exception hook.

A frozen window leaves no crash report, so the watchdog writes the stack of every thread into the
log file when the UI thread stops answering. It is only installed by the real application.
"""

from __future__ import annotations

import faulthandler
import logging
import sys
import threading
import time
from pathlib import Path
from types import TracebackType

from PySide6.QtCore import QObject, QTimer

from cleanname.core.config import logs_dir

log = logging.getLogger(__name__)

HEARTBEAT_MS = 500
FREEZE_SECONDS = 3.0


class UiWatchdog:
    """A thread watching the heartbeat of a UI-thread QTimer; dumps all stacks once per freeze."""

    def __init__(self, parent: QObject | None = None, *, log_file: Path | None = None,
                 threshold: float = FREEZE_SECONDS, heartbeat_ms: int = HEARTBEAT_MS) -> None:
        self.log_file = log_file or logs_dir() / "cleanname.log"
        self.threshold = threshold
        self.dumps = 0
        self._beat = time.monotonic()
        self._dumped = False
        self._stop = threading.Event()
        self._timer = QTimer(parent)  # created (and fired) in the UI thread
        self._timer.setInterval(heartbeat_ms)
        self._timer.timeout.connect(self._tick)
        self._thread = threading.Thread(target=self._watch, name="ui-watchdog", daemon=True)

    def start(self) -> None:
        self._beat = time.monotonic()
        self._timer.start()
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._timer.stop()
        if self._thread.is_alive():
            self._thread.join(timeout=2)

    def _tick(self) -> None:
        self._beat = time.monotonic()
        self._dumped = False

    def _watch(self) -> None:
        poll = min(0.25, max(0.01, self.threshold / 4))
        while not self._stop.wait(poll):
            stalled = time.monotonic() - self._beat
            if stalled > self.threshold and not self._dumped:
                self._dumped = True  # once per freeze: re-armed by the next heartbeat
                self._dump(stalled)

    def _dump(self, stalled: float) -> None:
        try:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_file, "a", encoding="utf-8") as out:
                out.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} WARNING cleanname.diagnostics: "
                          f"UI thread blocked for {stalled:.1f} s, stacks of all threads:\n")
                out.flush()
                faulthandler.dump_traceback(file=out, all_threads=True)
            self.dumps += 1
        except Exception:  # noqa: BLE001 - diagnostics must never break the application
            pass


def install_excepthook() -> None:
    """Journal uncaught exceptions (main thread and worker threads), then defer to the previous hook."""
    previous = sys.excepthook

    def hook(kind: type[BaseException], value: BaseException, tb: TracebackType | None) -> None:
        logging.getLogger("cleanname").critical("Uncaught exception", exc_info=(kind, value, tb))
        previous(kind, value, tb)

    sys.excepthook = hook

    def thread_hook(args: threading.ExceptHookArgs) -> None:
        logging.getLogger("cleanname").critical(
            "Uncaught exception in thread %s", getattr(args.thread, "name", "?"),
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    threading.excepthook = thread_hook
