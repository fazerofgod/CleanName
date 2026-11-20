"""Folder chooser with multiple selection.

On macOS the native NSOpenPanel (through ``osascript``, run asynchronously with QProcess) already
handles a highlighted folder, an entered folder and several highlighted folders. Elsewhere, or when
osascript fails, a non-native QFileDialog with extended selection is used.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QProcess
from PySide6.QtWidgets import QAbstractItemView, QFileDialog, QListView, QTreeView, QWidget

PROMPT = "Add Shortcut"
FORCE_QT_ENV = "CLEANNAME_QT_FOLDER_PICKER"


def applescript_string(value: str) -> str:
    """``value`` as an AppleScript string literal (backslashes and quotes escaped)."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def osascript_args(start_dir: Path | str, prompt: str = PROMPT) -> list[str]:
    """Arguments of ``osascript`` showing a multi-selection folder chooser at ``start_dir``."""
    location = f" default location (POSIX file {applescript_string(str(start_dir))})" if start_dir else ""
    return [
        "-e", f"set fs to choose folder with prompt {applescript_string(prompt)}{location}"
              " with multiple selections allowed",
        "-e", 'set out to ""',
        "-e", "repeat with f in fs",
        "-e", "set out to out & POSIX path of f & linefeed",
        "-e", "end repeat",
        "-e", "return out",
    ]


def parse_osascript_output(text: str) -> list[Path]:
    """One path per line; empty lines dropped, trailing ``/`` removed (root kept), duplicates merged."""
    out: list[Path] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        path = Path(line.rstrip("/") or "/")
        if path not in out:
            out.append(path)
    return out


def is_cancel(exit_code: int, stderr: str) -> bool:
    return "-128" in stderr or (exit_code == 1 and "User canceled" in stderr)


def qt_dialog_folders(parent: QWidget | None, start_dir: Path | str) -> list[Path]:
    """Fallback: non-native dialog where several folders can be highlighted."""
    dialog = QFileDialog(parent, PROMPT, str(start_dir))
    dialog.setFileMode(QFileDialog.FileMode.Directory)
    dialog.setOption(QFileDialog.Option.DontUseNativeDialog, True)
    dialog.setOption(QFileDialog.Option.ShowDirsOnly, True)
    for view in (*dialog.findChildren(QListView), *dialog.findChildren(QTreeView)):
        if view.objectName() in ("listView", "treeView"):
            view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    if not dialog.exec():
        return []
    names = dialog.selectedFiles() or [dialog.directory().absolutePath()]
    return [Path(n) for n in names if n]


def _use_qt() -> bool:
    return sys.platform != "darwin" or os.environ.get(FORCE_QT_ENV) == "1"


def pick_folders(parent: QWidget | None, start_dir: Path | str,
                 callback: Callable[[list[Path]], None]) -> None:
    """Ask for folders and call ``callback(list)`` (empty on cancel). Never blocks the UI thread
    on macOS: osascript runs in a QProcess and the event loop keeps running."""
    if _use_qt():
        callback(qt_dialog_folders(parent, start_dir))
        return
    proc = QProcess(parent if isinstance(parent, QObject) else None)
    state = {"done": False}

    def finish(paths: list[Path]) -> None:
        if state["done"]:
            return
        state["done"] = True
        proc.deleteLater()
        callback(paths)

    def on_finished(code: int, _status) -> None:
        out = bytes(proc.readAllStandardOutput()).decode("utf-8", "replace")
        err = bytes(proc.readAllStandardError()).decode("utf-8", "replace")
        if code == 0:
            finish(parse_osascript_output(out))
        elif is_cancel(code, err):
            finish([])
        else:
            state["done"] = True  # osascript failed for another reason: Qt dialog instead
            proc.deleteLater()
            callback(qt_dialog_folders(parent, start_dir))

    def on_error(_error) -> None:
        if proc.state() == QProcess.ProcessState.NotRunning and not state["done"]:
            state["done"] = True
            proc.deleteLater()
            callback(qt_dialog_folders(parent, start_dir))

    proc.finished.connect(on_finished)
    proc.errorOccurred.connect(on_error)
    proc.start("osascript", osascript_args(start_dir))
