from __future__ import annotations

import threading
from pathlib import Path

import pytest
from PySide6.QtWidgets import QPushButton

from cleanname.core import watch
from cleanname.core.config import Settings, load_settings
from cleanname.core.history import HistoryStore
from cleanname.ui import folder_picker, watch_dialog
from cleanname.ui.main_window import MainWindow
from cleanname.ui.shortcuts_panel import MagicRole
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


@pytest.fixture
def magic(qtbot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(WatchDialog, "synchronous", True)
    monkeypatch.setattr(WatchService, "start", lambda self, settings: None)
    window = MainWindow(Settings())
    qtbot.addWidget(window)
    folder = tmp_path.resolve() / "in"
    folder.mkdir()
    (folder / "Dune.2021.1080p.mkv").write_bytes(b"x")
    window.asked = []
    window.answer = True
    monkeypatch.setattr(window, "_ask", lambda title, text, confirm="": window.asked.append(text) or window.answer)
    monkeypatch.setattr("cleanname.ui.main_window.folder_picker.pick_folders",
                        lambda parent, start, done: done([folder]))
    yield window, folder
    qtbot.waitUntil(lambda: not window.is_busy)
    window.close()


def test_magic_folder_is_explained_then_listed_in_gold(magic, qtbot) -> None:
    window, folder = magic
    panel = window.shortcuts
    assert [a.text() for a in panel.add_button.menu().actions()] == ["Add Shortcut…", "Add Magic Folder…"]
    window.answer = False
    panel.act_add_magic.trigger()
    assert "without asking" in window.asked[0] and not panel.paths() and not window.settings.watch.folders
    window.answer = True
    panel.act_add_magic.trigger()
    assert panel.paths() == [str(folder)] and panel.is_magic(str(folder))
    panel.act_add_magic.trigger()  # twice: still one entry
    saved = load_settings(window.session.settings_file).watch.folders
    assert saved == [{"type": "auto", "collections": "sequels", "path": str(folder), "enabled": True}]
    qtbot.waitUntil(lambda: not window.is_busy)
    window._on_watcher_moved(str(folder / "Dune.2021.1080p.mkv"))  # organised in the background
    (folder / "Dune.2021.1080p.mkv").unlink()
    window._moved_timer.stop()
    window._refresh_moved()
    qtbot.waitUntil(lambda: not window.is_busy)
    assert panel.badge_of(str(folder)) == 0
    assert "Remove Magic Folder" in [a.text() for a in panel.context_menu(str(folder)).actions()]
    window.remove_shortcuts([str(folder)])  # removed from the list: no longer renamed
    assert not panel.paths() and not load_settings(window.session.settings_file).watch.folders


def test_refused_magic_folder_adds_nothing_and_a_disabled_one_is_not_gold(magic, monkeypatch) -> None:
    window, folder = magic
    warned: list = []
    monkeypatch.setattr("cleanname.ui.watch_dialog.QMessageBox.warning", lambda *a: warned.append(a[2]))
    window.add_magic_folders([Path.home()])
    assert warned and not window.shortcuts.paths() and not window.settings.watch.folders
    window.add_magic_folders([folder])
    window._set_watched_folders([{**window.settings.watch.folders[0], "enabled": False}])
    assert window.shortcuts.list.item(1).data(MagicRole) is False


def test_magic_folder_follows_a_rename(magic) -> None:
    window, folder = magic
    window.add_magic_folders([folder])
    new = str(folder.with_name("out"))
    window.session.bookmark_moves.append((str(folder), new))
    window.settings.bookmarks[:] = [new]
    window._sync_shortcut_state(None)
    assert [f["path"] for f in window.settings.watch.folders] == [new] and window.shortcuts.is_magic(new)


def test_folder_form_refuses_a_folder_without_write_access(qtbot, tmp_path: Path, monkeypatch) -> None:
    form = watch_dialog.FolderForm({"path": "/old"})
    qtbot.addWidget(form)
    locked, good = tmp_path / "locked", tmp_path / "good"
    locked.mkdir(mode=0o555)
    good.mkdir()
    said = []
    monkeypatch.setattr(folder_picker.QMessageBox, "warning", lambda parent, title, text: said.append(text))
    choose = form.path_edit.parent().findChild(QPushButton)
    for folder, expected in ((locked, "/old"), (good, str(good))):
        monkeypatch.setattr(watch_dialog.QFileDialog, "getExistingDirectory", lambda *_a, f=folder: str(f))
        choose.click()
        assert form.path_edit.text() == expected
    assert len(said) == 1
