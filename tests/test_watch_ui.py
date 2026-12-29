from __future__ import annotations

import threading
from pathlib import Path

import pytest

from cleanname.core import watch
from cleanname.core.config import Settings, load_settings
from cleanname.core.history import HistoryStore
from cleanname.ui.main_window import MainWindow
from cleanname.ui.watch_dialog import NOT_SUPPORTED, WatchDialog, WatchService


def test_service_starts_only_with_an_active_folder_and_stops(qtbot, tmp_path: Path) -> None:
    service = WatchService(HistoryStore())
    service.start(Settings())
    assert service._thread is None
    settings = Settings()
    settings.watch.folders = [{"path": str(tmp_path.resolve()), "type": "film"}]
    with qtbot.waitSignal(service.status, timeout=5000):
        service.start(settings)
    assert service.text == "Watching"
    other = WatchService(HistoryStore())
    with qtbot.waitSignal(other.status, timeout=5000):
        other.start(settings)
    assert other.text == "Running in another process"
    assert other.stop(5) and service.stop(5)


def test_window_is_idle_by_default_and_dialog_saves(qtbot, tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(WatchDialog, "synchronous", True)
    window = MainWindow(Settings())
    qtbot.addWidget(window)
    assert window.watch._thread is None
    assert not [t for t in threading.enumerate() if t.name == "folder-watcher"]
    assert window.act_watch in window._header_menu_entries()
    window.show_watched_folders()
    dialog = window._watch_dialog
    folder = tmp_path.resolve() / "in"
    folder.mkdir()
    dialog.save_folders([{"path": str(folder), "type": "musique"}])
    assert load_settings(window.session.settings_file).watch.folders[0]["path"] == str(folder)
    assert NOT_SUPPORTED in dialog.folder_table.item(0, 2).text()
    warned: list = []
    monkeypatch.setattr("cleanname.ui.watch_dialog.QMessageBox.warning", lambda *a: warned.append(a[2]))
    dialog.save_folders([*window.settings.watch.folders, {"path": "relative", "type": "film"}])
    assert warned and len(window.settings.watch.folders) == 1
    window.watch.busy.set()
    assert not window.close()
    window.watch.busy.clear()
    watch.set_paused(True)
    dialog.refresh()
    assert dialog.pause_button.text() == "Resume"
    assert window.close()
    assert window.watch.stop(5)


def test_background_results_come_back_on_the_gui_thread(qtbot) -> None:
    dialog = WatchDialog(Settings(), WatchService(HistoryStore()))
    qtbot.addWidget(dialog)
    seen: list = []
    dialog._background(threading.get_ident, lambda worker: seen.append((worker, threading.get_ident())))
    qtbot.waitUntil(lambda: bool(seen), timeout=5000)
    assert seen[0][0] != seen[0][1] == threading.get_ident()
