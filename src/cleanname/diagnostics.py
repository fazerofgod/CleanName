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

from PySide6.QtCore import QObject, QtMsgType, QTimer, qInstallMessageHandler

from cleanname.core.config import logs_dir

log = logging.getLogger(__name__)

HEARTBEAT_MS = 500
FREEZE_SECONDS = 3.0


class UiWatchdog:
    """A thread watching the heartbeat of a UI-thread QTimer; dumps all stacks once per freeze."""

    def __init__(self, parent: QObject | None = None, *, log_file: Path | None = None,
                 threshold: float = FREEZE_SECONDS, heartbeat_ms: int = HEARTBEAT_MS) -> None:
        self.log_file = log_file or logs_dir() / "cleanname.log"
        # a freeze is also a failure: the same dump lands in error.log (unless a test pins log_file)
        self.error_file: Path | None = logs_dir() / "error.log" if log_file is None else None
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
        log.info("ui-watchdog started (from thread %s)", threading.current_thread().name)

    def stop(self) -> None:
        self._stop.set()
        self._timer.stop()
        if self._thread.is_alive():
            self._thread.join(timeout=2)
        log.info("ui-watchdog stopped (from thread %s, alive=%s)", threading.current_thread().name,
                 self._thread.is_alive())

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
        for target in (self.log_file, self.error_file):
            if target is None:
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                with open(target, "a", encoding="utf-8") as out:
                    out.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} WARNING cleanname.diagnostics: "
                              f"UI thread blocked for {stalled:.1f} s, stacks of all threads:\n")
                    out.flush()
                    faulthandler.dump_traceback(file=out, all_threads=True)
            except Exception:  # noqa: BLE001 - diagnostics must never break the application
                pass
        self.dumps += 1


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


_NOISE = ("Window move completed without beginning",)
_QT_LEVELS = {
    QtMsgType.QtWarningMsg: logging.WARNING,
    QtMsgType.QtCriticalMsg: logging.ERROR,
    QtMsgType.QtFatalMsg: logging.CRITICAL,
}


def qt_message_handler(mode: QtMsgType, context, message: str) -> None:
    """Route Qt warnings, criticals and fatals to the log (debug/info messages are dropped)."""
    level = _QT_LEVELS.get(mode)
    if level is None or any(noise in message for noise in _NOISE):
        return
    where = f" ({context.file}:{context.line})" if getattr(context, "file", None) else ""
    logging.getLogger("cleanname.qt").log(level, "%s%s", message, where)


_fault_file = None  # kept open for the whole process: faulthandler writes to it on a hard crash


def install_crash_logging(path: Path | None = None) -> None:
    """Hard crashes (SIGSEGV, SIGABRT...) dump every stack into error.log; Qt messages are journaled."""
    global _fault_file
    target = path or logs_dir() / "error.log"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        _fault_file = open(target, "a", encoding="utf-8")  # noqa: SIM115 - must outlive this call
        faulthandler.enable(file=_fault_file, all_threads=True)
    except Exception:  # noqa: BLE001 - diagnostics must never break the application
        log.exception("faulthandler could not be enabled")
    qInstallMessageHandler(qt_message_handler)
