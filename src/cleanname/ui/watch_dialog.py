"""Watched folders: the background worker thread and the window that configures and follows it.

Nothing here touches the disk or SQLite on the GUI thread: network volumes can block for a long time.
"""

from __future__ import annotations

import copy
import functools
import logging
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from cleanname.core import watch
from cleanname.core.config import Settings
from cleanname.core.history import HistoryStore
from cleanname.core.naming_format import PRESETS
from cleanname.ui import folder_picker
from cleanname.ui.finder import reveal_in_finder
from cleanname.ui.history_dialog import _item, _table

log = logging.getLogger(__name__)

NOT_SUPPORTED = "not supported yet"
ADD_WARNING = ("New entries that are certainly safe, INCLUDING those already in this folder, will be "
               "organised without asking. Everything can be undone.")
_TYPES = {"auto": "Films and series", "film": "Films", "serie": "Series", "musique": "Music", "application": "Applications"}
_COLLECTIONS = {"off": "Off", "sequels": "Sagas", "distributor": "Studio"}


class WatchService(QObject):
    """Runs :meth:`Watcher.run` on its own daemon thread. Nothing starts before :meth:`start`."""

    moved = Signal(str)  # an entry was organised or quarantined: its former path
    status = Signal(str)

    def __init__(self, history: HistoryStore, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.history = history
        self.busy = threading.Event()  # files are moving
        self.text = ""  # last status
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._started = False

    def start(self, settings: Settings) -> None:
        """(Re)start with ``settings``; the previous worker finishes its current entry first."""
        self._started = True
        self._stop.set()
        previous = self._thread
        self._stop = threading.Event()
        wanted = any(isinstance(f, dict) and f.get("enabled", True) and f.get("type") in watch.SUPPORTED_TYPES
                     for f in settings.watch.folders)
        if not wanted and previous is None:
            return
        self._thread = threading.Thread(
            target=self._run, args=(previous, copy.deepcopy(settings) if wanted else None, self._stop),
            name="folder-watcher", daemon=True)
        self._thread.start()

    def restart(self, settings: Settings) -> None:
        if self._started:
            self.start(settings)

    def stop(self, timeout: float) -> bool:
        """Ask the worker to stop and wait at most ``timeout`` seconds; False when still running."""
        self._started = False
        self._stop.set()
        if self._thread is None:
            return True
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def _emit(self, signal_name: str, *args: object) -> None:
        try:
            getattr(self, signal_name).emit(*args)
        except RuntimeError:  # the window is gone
            pass

    def _say(self, text: str) -> None:
        self.text = text
        self._emit("status", text)

    def _on_event(self, _level: str, path: str, message: str) -> None:
        if message == watch.DONE or message.startswith(watch.QUARANTINED):
            self._emit("moved", path)

    def _run(self, previous: threading.Thread | None, settings: Settings | None, stop: threading.Event) -> None:
        if previous is not None:
            previous.join()
        if stop.is_set():
            return
        if settings is None:
            self._say("No active folder")
            return
        try:
            if not watch.supported_and_valid(settings):
                self._say("No active folder")
                return
            watcher = watch.Watcher(settings, HistoryStore(self.history.root),
                                    on_event=self._on_event)
            watcher.busy = self.busy
            watcher.open()
            self._say("Watching")
            watcher.run(stop)
        except watch.WatcherBusy:
            self._say("Running in another process")
        except Exception as exc:
            log.warning("folder watcher stopped", exc_info=True)
            self._say(f"Stopped: {exc}")


class FolderForm(QDialog):
    def __init__(self, folder: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Watched Folder")
        self.resize(560, 0)
        self._original = dict(folder)
        self.path_edit = QLineEdit(str(folder.get("path") or ""))
        self.destination_edit = QLineEdit(str(folder.get("destination") or ""))
        self.destination_edit.setPlaceholderText("Empty: organise in place")
        self.type_combo = self._combo(_TYPES, folder.get("type"), suffix=True)
        self.collections_combo = self._combo(_COLLECTIONS, folder.get("collections"))
        self.preset_combo = self._combo({"": "Default for this type", **{k: k for k in PRESETS}},
                                        folder.get("preset"))
        self.enabled_check = QCheckBox("Enabled")
        self.enabled_check.setChecked(folder.get("enabled", True) is not False)
        warning = QLabel(ADD_WARNING)
        warning.setWordWrap(True)

        form = QFormLayout()
        form.addRow("Folder:", self._chooser(self.path_edit))
        form.addRow("Type:", self.type_combo)
        form.addRow("Destination:", self._chooser(self.destination_edit))
        form.addRow("Collections:", self.collections_combo)
        form.addRow("Naming preset:", self.preset_combo)
        form.addRow("", self.enabled_check)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(warning)
        layout.addWidget(buttons)
        self.type_combo.currentIndexChanged.connect(self._sync)
        self._sync()

    def _combo(self, choices: dict[str, str], current: object, *, suffix: bool = False) -> QComboBox:
        combo = QComboBox()
        for key, label in choices.items():
            if suffix and key not in watch.SUPPORTED_TYPES:
                label = f"{label} ({NOT_SUPPORTED})"
            combo.addItem(label, key)
        combo.setCurrentIndex(max(0, combo.findData(current or "")))
        return combo

    def _chooser(self, edit: QLineEdit) -> QWidget:
        def choose() -> None:
            path = QFileDialog.getExistingDirectory(self, "Choose a Folder", edit.text())
            if path and folder_picker.writable_only(self, [Path(path)]):
                edit.setText(path)

        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(edit)
        button = QPushButton("Choose…")
        button.clicked.connect(choose)
        row.addWidget(button)
        return box

    def _sync(self) -> None:
        self.collections_combo.setEnabled(self.type_combo.currentData() in ("auto", "film"))

    def folder(self) -> dict:
        return {**self._original, "path": self.path_edit.text().strip(), "type": self.type_combo.currentData(),
                "destination": self.destination_edit.text().strip(),
                "collections": self.collections_combo.currentData(),
                "preset": self.preset_combo.currentData(), "enabled": self.enabled_check.isChecked()}


class WatchDialog(QDialog):
    #: the new list of folders, already validated
    folders_changed = Signal(object)
    #: batch id whose undo the user confirmed
    undo_requested = Signal(str)
    _done = Signal(object, object)  # (callback, result) from a background task

    synchronous = False  # tests run the background tasks inline

    def __init__(self, settings: Settings, service: WatchService, parent: QWidget | None = None, *,
                 confirm: Callable[[str, str], bool] | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.service = service
        self._confirm = confirm or self._ask
        self._entries: list[dict] = []
        self._paused = False
        self.setWindowTitle("Watched Folders")
        self.resize(1000, 700)
        self._done.connect(self._deliver)  # a bound slot: always runs on the GUI thread

        self.folder_table = _table(["On", "Folder", "Type", "Destination", "Collections", "Preset"])
        self.folder_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.entry_table = _table(["State", "Entry", "Message"])
        self.entry_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.entry_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.status_label = QLabel()

        layout = QVBoxLayout(self)
        layout.addWidget(self.folder_table, 2)
        self.add_button, self.edit_button, self.remove_button = self._buttons(
            layout, ("Add…", self.add_folder), ("Edit…", self.edit_folder), ("Remove", self.remove_folder))
        layout.addWidget(self.status_label)
        layout.addWidget(self.entry_table, 3)
        (self.pause_button, self.retry_button, self.accept_button, self.undo_button,
         self.reveal_button) = self._buttons(
            layout, ("Pause", self.toggle_pause), ("Retry", self.retry_entry), ("Accept", self.accept_entry),
            ("Undo…", self.undo_entry), ("Show in Finder", self.reveal_entry))
        layout.addWidget(self.log_view, 1)
        self.entry_table.itemSelectionChanged.connect(self._update_buttons)
        self.folder_table.itemSelectionChanged.connect(self._update_buttons)

        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self.refresh)
        service.status.connect(self._status_changed)
        self._fill_folders()
        self.refresh()

    def _buttons(self, layout: QVBoxLayout, *specs: tuple[str, Callable[[], None]]) -> list[QPushButton]:
        row = QHBoxLayout()
        made = []
        for text, slot in specs:
            button = QPushButton(text)
            button.clicked.connect(lambda _checked=False, s=slot: s())
            row.addWidget(button)
            made.append(button)
        row.addStretch(1)
        layout.addLayout(row)
        return made

    @Slot(object, object)
    def _deliver(self, callback: Callable[[object], None], result: object) -> None:
        callback(result)

    @Slot(str)
    def _status_changed(self, _text: str) -> None:
        self._show_status()

    def showEvent(self, event) -> None:
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def _background(self, work: Callable[[], object], done: Callable[[object], None]) -> None:
        def run() -> None:
            try:
                result: object = work()
            except Exception as exc:
                log.warning("watched folders", exc_info=True)
                result = exc
            try:
                self._done.emit(done, result)
            except RuntimeError:  # the dialog is gone
                pass

        if self.synchronous:
            run()
        else:
            threading.Thread(target=run, daemon=True).start()

    # -- folders -----------------------------------------------------------------------------
    def _folders(self) -> list:
        return self.settings.watch.folders

    def _fill_folders(self) -> None:
        folders = [f if isinstance(f, dict) else {} for f in self._folders()]
        self.folder_table.setRowCount(len(folders))
        for row, f in enumerate(folders):
            kind = str(f.get("type") or "")
            label = _TYPES.get(kind, kind)
            if kind in _TYPES and kind not in watch.SUPPORTED_TYPES:
                label = f"{label} ({NOT_SUPPORTED})"
            cells = ["Yes" if f.get("enabled", True) else "No", str(f.get("path") or ""), label,
                     str(f.get("destination") or "In place"),
                     _COLLECTIONS.get(str(f.get("collections") or "off"), str(f.get("collections"))),
                     str(f.get("preset") or "Default")]
            for col, text in enumerate(cells):
                self.folder_table.setItem(row, col, _item(text))
        self._update_buttons()

    def _selected_row(self, table) -> int:
        rows = table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def add_folder(self) -> None:
        self._edit(-1, {"type": "film"})

    def edit_folder(self) -> None:
        row = self._selected_row(self.folder_table)
        if row >= 0:
            current = self._folders()[row]
            self._edit(row, current if isinstance(current, dict) else {})

    def _edit(self, row: int, folder: dict) -> None:
        form = FolderForm(folder, self)
        while form.exec() == QDialog.DialogCode.Accepted:
            new = list(self._folders())
            if row < 0:
                new.append(form.folder())
            else:
                new[row] = form.folder()
            typed = form.folder()
            self.save_folders(new, retry=functools.partial(self._edit, row, typed))
            return

    def save_folders(self, folders: list, retry: Callable[[], None] | None = None,
                     then: Callable[[], None] | None = None) -> None:
        """Validate ``folders`` off the GUI thread; show what is new and wrong, else save (and call ``then``)."""
        before = copy.deepcopy(self.settings)
        after = copy.deepcopy(self.settings)
        after.watch.folders = folders

        def problems(settings: Settings) -> set[str]:
            return {re.sub(r"^watched folder \d+ ", "", e) for e in watch.parse_folders(settings)[1]}

        def done(result: object) -> None:
            if isinstance(result, Exception) or result:
                text = str(result) if isinstance(result, Exception) else "\n".join(sorted(result))
                QMessageBox.warning(self if self.isVisible() else self.parent(), "Watched Folders", text)
                if retry is not None:
                    retry()
                return
            self.folders_changed.emit(folders)
            self._fill_folders()
            if then is not None:
                then()

        self._background(lambda: problems(after) - problems(before), done)

    def remove_folder(self) -> None:
        row = self._selected_row(self.folder_table)
        if row >= 0 and self._confirm("Remove Watched Folder",
                                      "Stop watching this folder? No file is touched."):
            folders = [f for i, f in enumerate(self._folders()) if i != row]
            self.folders_changed.emit(folders)
            self._fill_folders()

    # -- entries -----------------------------------------------------------------------------
    def refresh(self) -> None:
        self._background(lambda: (watch.entries(200), watch.events(200), watch.is_paused()), self._loaded)

    def _loaded(self, result: object) -> None:
        if isinstance(result, Exception):
            self.status_label.setText(str(result))
            return
        keep = self._selected_entry()
        self._entries, events, self._paused = result
        table = self.entry_table
        table.blockSignals(True)
        table.setRowCount(len(self._entries))
        for row, entry in enumerate(self._entries):
            for col, text in enumerate((entry["state"], entry["path"], entry["message"])):
                table.setItem(row, col, _item(text))
        index = next((i for i, e in enumerate(self._entries) if keep and e["id"] == keep["id"]), -1)
        table.selectRow(index) if index >= 0 else table.clearSelection()
        table.blockSignals(False)
        text = "\n".join(
            f"{time.strftime('%H:%M:%S', time.localtime(e['at']))}  {e['level']}  {e['path']}  {e['message']}"
            for e in events)
        if text != self.log_view.toPlainText():
            self.log_view.setPlainText(text)
            self.log_view.verticalScrollBar().setValue(self.log_view.verticalScrollBar().maximum())
        self._show_status()

    def _show_status(self) -> None:
        self.status_label.setText("Paused" if self._paused else self.service.text or "Not running")
        self.pause_button.setText("Resume" if self._paused else "Pause")
        self._update_buttons()

    def _selected_entry(self) -> dict | None:
        row = self._selected_row(self.entry_table)
        return self._entries[row] if 0 <= row < len(self._entries) else None

    def _update_buttons(self) -> None:
        if not hasattr(self, "reveal_button"):
            return
        folder = self._selected_row(self.folder_table) >= 0
        self.edit_button.setEnabled(folder)
        self.remove_button.setEnabled(folder)
        entry = self._selected_entry()
        state = entry["state"] if entry else ""
        self.retry_button.setEnabled(state not in ("", "processing"))
        self.accept_button.setEnabled(state == "held")
        self.undo_button.setEnabled(bool(entry and entry["batch_id"]) and state != "processing")
        self.reveal_button.setEnabled(entry is not None)

    def _act(self, work: Callable[[], None]) -> None:
        def done(result: object) -> None:
            if isinstance(result, Exception):
                QMessageBox.warning(self, "Watched Folders", str(result))
            self.refresh()

        self._background(work, done)

    def toggle_pause(self) -> None:
        paused = not self._paused
        self._act(lambda: watch.set_paused(paused))

    def retry_entry(self) -> None:
        if entry := self._selected_entry():
            self._act(lambda: watch.retry(entry["id"]))

    def accept_entry(self) -> None:
        if entry := self._selected_entry():
            self._act(lambda: watch.accept(entry["id"]))

    def undo_entry(self) -> None:
        entry = self._selected_entry()
        if entry and entry["batch_id"] and self._confirm(
                "Undo", "Undo the whole batch of this entry?\n\nFiles changed or moved since then are "
                        "skipped and reported."):
            self.undo_requested.emit(entry["batch_id"])

    def reveal_entry(self) -> None:
        if entry := self._selected_entry():
            reveal_in_finder(entry["path"], window=self.parent())

    def _ask(self, title: str, text: str) -> bool:
        answer = QMessageBox.question(
            self, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            return  # no default button: Return must not add or undo anything
        super().keyPressEvent(event)
