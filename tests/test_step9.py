"""Step 9: one-line header, ⚙ menu, shortcut results (state file, badges, startup verify), bug 'und'."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from cleanname.core.associations import language_from_name, split_sidecar_suffix
from cleanname.core.config import Settings, load_settings, save_settings
from cleanname.core.shortcut_state import (
    ShortcutRecord,
    ShortcutState,
    load_shortcut_state,
    save_shortcut_state,
    shortcut_state_path,
)
from cleanname.ui.main_window import MainWindow
from cleanname.ui.new_items_dialog import NewItemsDialog, report_text
from cleanname.ui.preferences_dialog import PreferencesDialog
from cleanname.ui.widgets import DropZone
from helpers import MATRIX, build_plex_tree, wait_worker

pytestmark = pytest.mark.usefixtures("tick_all")


@pytest.fixture
def dl(tmp_path: Path) -> Path:
    return build_plex_tree(tmp_path)


@pytest.fixture
def window(dl: Path, qtbot, tmp_path: Path) -> MainWindow:
    win = MainWindow(Settings(), state_path=tmp_path / "ui_state.json")
    qtbot.addWidget(win)
    return win


def _idle(window: MainWindow, qtbot) -> None:
    qtbot.waitUntil(lambda: not window.is_busy, timeout=30000)
    qtbot.waitUntil(lambda: not window._plan_stale, timeout=30000)  # the plan is checked after the rows


def _verify(window: MainWindow, qtbot, **kw) -> None:
    with wait_worker(qtbot, window.worker.finished):
        window.verify(**kw)
    _idle(window, qtbot)


# -- header ----------------------------------------------------------------------------------

def test_header_is_one_aligned_row(window: MainWindow) -> None:
    window.resize(1180, 720)
    window.show()
    h = window.header
    row = [h.segmented, h.type_combo, h.status_combo, h.collection_button, h.naming_button, h.clean_button,
           h.verify_button, h.apply_button]
    xs = [w.mapTo(h, w.rect().topLeft()).x() for w in row]
    assert xs == sorted(xs) and len(set(xs)) == len(xs)
    assert len({w.height() for w in row}) == 1 and row[0].height() == 32
    axis = h.apply_button.geometry().center().y()
    assert all(abs(w.geometry().center().y() - axis) <= 1 for w in row)
    assert not hasattr(h, "apply_caption")
    assert all(b.width() == b.height() == 32 for b in (h.naming_button, h.clean_button, h.collection_button))
    assert h.clean_button.toolTip().startswith("Clean Directory") and h.verify_button.text() == "Refresh" and h.verify_button.toolTip() == "Refresh (⌘R)"
    texts = {b.text() for b in h.findChildren(QPushButton)}
    assert not texts & {"Add Files…", "Add Folder…"}
    assert not hasattr(window, "filter_bar") and not hasattr(h, "add_files_button")
    assert window.act_add_files.shortcut().toString() == "Ctrl+O"
    assert window.act_add_folder.shortcut().toString() == "Ctrl+Shift+O"


def test_sidebar_is_full_height_and_clear_lives_in_footer(window: MainWindow) -> None:
    window.show()
    assert window.centralWidget() is window.splitter and window.splitter.widget(0) is window.shortcuts
    column = window.splitter.widget(1)
    assert window.header.parent() is column and window.footer.parent() is column
    assert window.statusBar() is window.footer and window.clear_button.parent() is window.footer
    assert window.segmented.parent() is window.header and window.shortcuts.width() >= 280
    tools = window.header.tools  # the menu, then the search, on top of the sidebar, level with the views
    assert tools.parent() is window.shortcuts and window.header.menu_button.x() < window.search.x()
    level = lambda w: w.mapTo(window, w.rect().center()).y()  # noqa: E731
    assert abs(level(window.search) - level(window.segmented)) <= 1
    assert all(b.testAttribute(Qt.WidgetAttribute.WA_LayoutUsesWidgetRect)  # else macOS shifts them by 2 px
               for b in (window.header.menu_button, window.apply_button, window.type_combo))
    window.act_toggle_sidebar.trigger()  # hidden: they move to the header, the menu is never lost
    assert tools.parent() is window.header and window.search.isVisible() and window.header.menu_button.isVisible()
    window.act_toggle_sidebar.trigger()
    assert tools.parent() is window.shortcuts and window.search.isVisible()
    assert window.header.y() == 0 and window.shortcuts.y() == 0
    assert window.shortcuts.mapTo(window, window.shortcuts.rect().bottomLeft()).y() \
        == window.footer.mapTo(window, window.footer.rect().bottomLeft()).y()


def test_hamburger_menu_entries(window: MainWindow) -> None:
    menu = window.header.menu
    assert menu is window.header.menu_button.menu()
    entries = [a.text() if not a.isSeparator() else "-" for a in menu.actions()]
    assert entries == ["Settings…", "Naming Format…", "Watched Folders…", "History…", "Undo Last Apply", "-",
                       "Clean Directory…", "Empty Quarantine…", "-", "Open Error Log",
                       "Show Logs in Finder", "-", "Hide Shortcuts", "About CleanName"]
    assert menu.actions()[0].shortcut().toString() == "Ctrl+,"
    assert menu.actions()[3].shortcut().toString() == "Ctrl+Shift+H"
    assert menu.actions()[4].shortcut().toString() == "Ctrl+Z"
    assert menu.actions()[6].shortcut().toString() == "Ctrl+Shift+K"
    window.toggle_shortcuts()
    assert menu.actions()[12].text() == "Show Shortcuts"


def test_empty_list_shows_the_drop_zone(window: MainWindow) -> None:
    zone = window.central.currentWidget()
    assert isinstance(zone, DropZone) and zone is window.empty_state
    assert zone.title_label.text() == "Drop files or folders here"
    assert "add a shortcut in the sidebar" in zone.subtitle_label.text()
    window.central.set_drop_active(True)
    assert zone.is_active() and window.central.drop_active()
    window.central.set_drop_active(False)
    assert not zone.is_active()


# -- shortcut_state (core) ---------------------------------------------------------------------

def _record(pending: list[str], to_rename: int = 1) -> ShortcutRecord:
    return ShortcutRecord(last_verified="2026-11-18T10:00:00+01:00", to_rename=to_rename,
                          compliant=2, files_scanned=9, pending=pending)


def test_state_save_reload_atomic(tmp_path: Path) -> None:
    path = tmp_path / "shortcuts_state.json"
    state = ShortcutState({"/a": _record(["x.mkv"]), "/b": ShortcutRecord(missing=True)})
    save_shortcut_state(state, path)
    assert [p.name for p in tmp_path.iterdir()] == ["shortcuts_state.json"]  # no temp file left
    loaded = load_shortcut_state(path)
    assert loaded.records == state.records
    data = json.loads(path.read_text())["shortcuts"]["/a"]
    assert set(data) == {"last_verified", "to_rename", "compliant", "files_scanned", "missing", "pending",
                       "mount_url", "dev"}
    assert shortcut_state_path() == Path(__import__("os").environ["CLEANNAME_HOME"]) / "shortcuts_state.json"
    path.write_text("{broken")
    assert load_shortcut_state(path).records == {}


def test_state_remap_remove_forget_and_new_items() -> None:
    state = ShortcutState({"/old": _record(["a.mkv", "b.mkv"]), "/gone": _record([])})
    assert state.remap([("/old", "/new")]) and state.get("/old") is None
    assert state.get("/new").pending == ["a.mkv", "b.mkv"]
    state.remove("/gone")
    assert state.get("/gone") is None
    previous = state.copy()
    state.set("/new", _record(["a.mkv", "b.mkv", "c.mkv"]))
    state.set("/other", _record(["z.mkv"]))
    assert state.new_items(previous) == {"/new": ["c.mkv"], "/other": ["z.mkv"]}
    assert state.forget_done([Path("/new/a.mkv"), Path("/new/b.mkv"), Path("/new/c.mkv")])
    assert state.get("/new").pending == [] and state.get("/new").to_rename == 0
    assert state.prune(["/new"]) and list(state.records) == ["/new"]


def test_state_updates_after_rename_of_a_shortcut_folder(window: MainWindow, qtbot, dl: Path) -> None:
    window.add_shortcuts([dl / MATRIX])
    _verify(window, qtbot)
    old = str(dl / MATRIX)
    assert window.shortcut_state.get(old).pending
    with wait_worker(qtbot, window.worker.apply_finished):
        window.apply()
    _idle(window, qtbot)
    new = window.session.bookmarks[0]
    assert new != old and window.shortcut_state.get(old) is None and window.shortcut_state.get(new)
    assert load_shortcut_state().get(new) is not None  # persisted


def test_removing_a_shortcut_removes_its_result(window: MainWindow, qtbot, dl: Path) -> None:
    window.add_shortcuts([dl])
    _verify(window, qtbot)
    assert str(dl) in load_shortcut_state().records
    window.remove_shortcuts([str(dl)])
    assert str(dl) not in load_shortcut_state().records


# -- Verify All: one result per shortcut --------------------------------------------------------

def test_verify_all_gives_each_shortcut_its_badge(window: MainWindow, qtbot, dl: Path, tmp_path: Path) -> None:
    lib = tmp_path / "lib"
    (lib / "The Matrix (1999)").mkdir(parents=True)
    (lib / "The Matrix (1999)" / "The Matrix (1999).mkv").write_bytes(b"ok")
    gone = tmp_path / "gone"
    window.add_shortcuts([dl, lib])
    window.session.add_bookmark(gone)
    window._refresh_shortcuts()
    _verify(window, qtbot)
    panel = window.shortcuts
    assert panel.badge_of(str(dl)) > 0 and panel.badge_of(str(lib)) == 0
    assert panel.is_missing(str(gone))
    rec = window.shortcut_state.get(str(dl))
    assert rec.to_rename == panel.badge_of(str(dl)) and rec.files_scanned > 0 and rec.pending
    assert window.shortcut_state.get(str(lib)).compliant == 1
    assert window.shortcut_state.get(str(gone)).missing
    tip = panel.list.item(1).toolTip()
    assert "Last refreshed" in tip and f"{rec.to_rename} to rename · {rec.compliant} compliant" in tip
    # a second Verify All still counts the items that are already listed
    _verify(window, qtbot)
    assert panel.badge_of(str(dl)) == rec.to_rename
    # restored at startup
    again = MainWindow(Settings(bookmarks=[str(dl), str(lib), str(gone)]),
                       state_path=tmp_path / "ui2.json")
    qtbot.addWidget(again)
    assert again.shortcuts.badge_of(str(dl)) == rec.to_rename and again.shortcuts.badge_of(str(lib)) == 0
    assert "Last refreshed" in again.shortcuts.list.item(1).toolTip()


# -- verification at startup ---------------------------------------------------------------------

def test_startup_setting_is_persisted_and_edited_in_general_tab(tmp_path: Path) -> None:
    settings = Settings()
    assert settings.verify_shortcuts_on_startup is True
    dialog = PreferencesDialog(settings, neurelease_available=False)
    assert dialog.sections.item(0).text() == "General"
    assert dialog.startup_verify_check.text() == "Refresh shortcuts contents on startup"
    assert dialog.startup_verify_check.isChecked()
    dialog.startup_verify_check.setChecked(False)
    new = dialog.result_settings()
    assert not new.verify_shortcuts_on_startup
    save_settings(new)
    assert load_settings().verify_shortcuts_on_startup is False  # an explicit choice is kept


def test_startup_verify_off_does_nothing(window: MainWindow, dl: Path) -> None:
    window.settings.verify_shortcuts_on_startup = False
    window.add_shortcuts([dl])
    assert window.run_startup_verify() is False and not window.is_busy


def test_startup_check_is_quiet_and_never_busy(window: MainWindow, qtbot, dl: Path) -> None:
    window.add_shortcuts([dl])
    assert window.run_startup_verify()
    assert not window.is_busy and not window.isModal()  # no lock, no modal sheet
    qtbot.waitUntil(lambda: not window._startup_check, timeout=30000)
    assert not window.session.items and not window.banner.isVisibleTo(window)  # first walk: baseline


def test_new_items_report_is_capped_at_50(qtbot) -> None:
    items = {"/x/Shows": [f"e{i}.mkv" for i in range(53)], "/x/Films": ["a.mkv"]}
    text = report_text(items)
    assert text.count(".mkv") == 51 and "and 3 more" in text
    assert text.index("Shows (53)") < text.index("Films (1)")
    dialog = NewItemsDialog(items)
    qtbot.addWidget(dialog)
    assert dialog.windowTitle() == "New items detected"
    assert dialog.show_button.text() == "Show" and dialog.dismiss_button.text() == "Dismiss"
    details = NewItemsDialog(items, details_only=True)
    qtbot.addWidget(details)
    assert details.dismiss_button.text() == "Close" and details.show_button.isHidden()


# -- bug: « The verification: und » ----------------------------------------------------------------

def test_language_without_alpha2_does_not_crash() -> None:
    assert language_from_name("Subs und") == "und"
    assert split_sidecar_suffix("Movie.und")[1].lang == "und"
    assert language_from_name("2_English") == "en"


def test_verify_with_und_subtitle_ends_with_full_summary_and_no_error(
        window: MainWindow, qtbot, dl: Path, monkeypatch) -> None:
    (dl / MATRIX / "Subs" / "und.srt").write_bytes(b"u")
    errors: list[str] = []
    monkeypatch.setattr(window, "_show_error", errors.append)
    window.add_shortcuts([dl])
    with wait_worker(qtbot, window.worker.finished):
        window.verify()
    _idle(window, qtbot)
    assert not errors
    text = window.statusBar().currentMessage()
    assert text.startswith("Refreshed 1 shortcut · ") and "files scanned" in text
    assert "to rename" in text and "already compliant" in text and text.rstrip().endswith("skipped")


def test_worker_failure_message_is_complete(window: MainWindow, qtbot, dl: Path, monkeypatch) -> None:
    errors: list[str] = []
    monkeypatch.setattr(window, "_show_error", errors.append)

    def boom(*_a, **_k):
        raise KeyError("und")

    monkeypatch.setattr(window.session, "verify", boom)
    window.add_shortcuts([dl])
    with wait_worker(qtbot, window.worker.finished):
        window.verify()
    _idle(window, qtbot)
    assert errors == ["The refresh failed (KeyError): 'und'"]
