"""error.log: every failure (worker task, uncaught exception, Qt warning, freeze) is journaled."""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import QProcess, QtMsgType

from cleanname import __version__
from cleanname.core.config import Settings
from cleanname.core.session import Session
from cleanname.diagnostics import install_excepthook, qt_message_handler
from cleanname.logging_setup import error_log_path, log_session_start, setup_logging
from cleanname.ui.main_window import MainWindow
from helpers import wait_worker


def _flush() -> None:
    for handler in logging.getLogger("cleanname").handlers:
        handler.flush()


def test_error_log_next_to_the_main_log_and_warning_only(tmp_path: Path) -> None:
    main = setup_logging()
    assert error_log_path() == main.parent / "error.log"
    log = logging.getLogger("cleanname.test")
    log.info("just info")
    log.warning("careful")
    _flush()
    text = error_log_path().read_text()
    assert "careful" in text and "just info" not in text
    assert "WARNING cleanname.test [MainThread]: careful" in text
    assert str(tmp_path) in str(error_log_path())  # tests never touch the real ~/Library


def test_session_start_lines() -> None:
    main = setup_logging()
    log_session_start(__version__, "6.x")
    _flush()
    assert "=== session start" in error_log_path().read_text()
    assert f"v{__version__} ===" in error_log_path().read_text()
    assert "Python" in main.read_text() and "Qt 6.x" in main.read_text()
    assert "Python" not in error_log_path().read_text()  # the info line is not an error


def test_worker_task_exception_lands_in_error_log(qtbot, monkeypatch: pytest.MonkeyPatch) -> None:
    setup_logging()
    win = MainWindow(Settings())
    qtbot.addWidget(win)
    shown: list[str] = []
    monkeypatch.setattr(win, "_show_error", shown.append)  # no modal dialog

    def boom(self, *args, **kwargs):
        raise RuntimeError("kaboom in analysis")

    monkeypatch.setattr(Session, "set_content_types", boom)
    with wait_worker(qtbot, win.worker.finished):
        win.worker.set_content_type(["x"], "movie")
    _flush()
    text = error_log_path().read_text()
    assert "kaboom in analysis" in text and "Traceback" in text and "cleanname-worker" in text
    assert shown and "kaboom" in shown[0]


def test_excepthooks_write_to_error_log(monkeypatch: pytest.MonkeyPatch) -> None:
    setup_logging()
    monkeypatch.setattr(sys, "excepthook", lambda *a: None)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    install_excepthook()
    try:
        raise ValueError("main thread failure")
    except ValueError:
        sys.excepthook(*sys.exc_info())

    def target() -> None:
        raise KeyError("thread failure")

    thread = threading.Thread(target=target, name="t-fail")
    thread.start()
    thread.join()
    _flush()
    text = error_log_path().read_text()
    assert "main thread failure" in text and "thread failure" in text and "t-fail" in text


def test_qt_messages_are_mapped_and_noise_dropped() -> None:
    setup_logging()

    class Ctx:
        file = None
        line = 0

    qt_message_handler(QtMsgType.QtWarningMsg, Ctx(), "QFoo: bad thing")
    qt_message_handler(QtMsgType.QtWarningMsg, Ctx(), "Window move completed without beginning")
    qt_message_handler(QtMsgType.QtDebugMsg, Ctx(), "debug chatter")
    _flush()
    text = error_log_path().read_text()
    assert "QFoo: bad thing" in text and "Window move" not in text and "debug chatter" not in text


def test_menu_actions_open_the_log(qtbot, monkeypatch: pytest.MonkeyPatch) -> None:
    win = MainWindow(Settings())
    qtbot.addWidget(win)
    assert win.act_open_error_log in win._header_menu_entries()
    assert win.act_show_logs in win._header_menu_entries()
    calls: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(QProcess, "startDetached", staticmethod(lambda prog, args: calls.append((prog, args)) or True))
    win.act_open_error_log.trigger()
    win.act_show_logs.trigger()
    assert calls[0] == ("open", ["-a", "Console", str(error_log_path())])
    assert calls[1] == ("open", [str(error_log_path().parent)])
