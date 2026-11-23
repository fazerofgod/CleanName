"""NamingDialog and its wiring in the main window (offscreen)."""

from __future__ import annotations

from pathlib import Path

import pytest

from cleanname.core import naming_format as nf
from cleanname.core.config import NamingSettings, Settings, load_settings
from cleanname.ui.main_window import MainWindow
from cleanname.ui.naming_dialog import NamingDialog
from helpers import wait_worker, build_plex_tree


@pytest.fixture(autouse=True)
def _reset_season_patterns():
    nf.activate(None)
    yield
    nf.activate(None)


def _dialog(qtbot, naming: NamingSettings | None = None, sep: str = "space") -> NamingDialog:
    dialog = NamingDialog(naming or NamingSettings(), sep)
    qtbot.addWidget(dialog)
    return dialog


def test_plus_menu_inserts_token_and_updates_preview(qtbot) -> None:
    d = _dialog(qtbot)
    assert d.previews["movie_file"].text() == "The Matrix (1999)"
    menu = d.add_buttons["movie_file"].menu()
    sub = {a.text(): a for a in menu.actions()}
    assert set(sub) == {"Movie ▸", "Series ▸", "Episode ▸", "Quality & IDs ▸"}
    edit = d.edits["movie_file"]
    edit.setText("{Movie Title}")
    edit.setCursorPosition(len(edit.text()))
    next(a for a in sub["Quality & IDs ▸"].menu().actions() if a.text() == "{Resolution}").trigger()
    assert edit.text() == "{Movie Title}{Resolution}"
    assert d.previews["movie_file"].text() == "The Matrix1080p"
    assert d.preset_combo.currentText() == "Custom"


def test_invalid_shows_error_and_disables_ok(qtbot) -> None:
    d = _dialog(qtbot)
    d.edits["episode_file"].setText("{Nope}")
    assert d.errors["episode_file"].isVisibleTo(d) and "Unknown token" in d.errors["episode_file"].text()
    assert not d.ok_button.isEnabled()
    d.edits["episode_file"].setText("{Series Title} S{season:00}E{episode:00}")
    assert d.ok_button.isEnabled() and not d.errors["episode_file"].isVisibleTo(d)


def test_preset_and_plex_warning(qtbot) -> None:
    d = _dialog(qtbot)
    assert d.warning_label.text() == ""
    d.preset_combo.setCurrentText("Compact (Show.Saison1/Show.S01E01)")
    assert d.edits["season_folder"].text() == "{Series Title}.Saison{season:0}"
    assert d.previews["season_folder"].text() == "Marsupilami.Saison1"
    assert d.previews["episode_file"].text() == "Marsupilami.S01E01"
    assert "Plex may not recognise this season folder" in d.warning_label.text()
    d.preset_combo.setCurrentText("Plex with dots")
    assert d.separator() == "dot" and d.previews["episode_file"].text() == "Marsupilami.(1993).S01E01.Pilot"


def test_changed_is_debounced_and_accept_flushes(qtbot) -> None:
    d = _dialog(qtbot)
    seen = []
    d.changed.connect(lambda n, s: seen.append((n, s)))
    d.edits["season_folder"].setText("S{season:00}")
    d.edits["season_folder"].setText("Saison {season:0}")
    d.accept()
    assert len(seen) == 1 and seen[0][0].season_folder == "Saison {season:0}"


@pytest.fixture
def window(tmp_path: Path, qtbot) -> tuple[MainWindow, Path]:
    dl = build_plex_tree(tmp_path)
    win = MainWindow(Settings())
    qtbot.addWidget(win)
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([dl])
    qtbot.waitUntil(lambda: not win.is_busy, timeout=30000)
    return win, dl


def _targets(win: MainWindow) -> dict[str, Path | None]:
    return {i.id: i.target_path for i in win.session.items}


def _change(win: MainWindow, qtbot, dialog: NamingDialog, **templates: str) -> None:
    with wait_worker(qtbot, win.worker.type_applied):
        for kind, text in templates.items():
            dialog.edits[kind].setText(text)
        dialog.flush()


def test_header_button_opens_dialog(window, qtbot) -> None:
    win, _ = window
    assert win.header.naming_button.toolTip() == "Naming format…"
    win.header.naming_button.click()
    assert isinstance(win._naming_dialog, NamingDialog)
    win._naming_dialog.reject()
    assert win._naming_dialog is None


def test_cancel_restores_and_ok_saves(window, qtbot) -> None:
    win, _ = window
    before = _targets(win)
    saved = load_settings(win.session.settings_file).naming
    win.open_naming_dialog()
    dialog = win._naming_dialog
    _change(win, qtbot, dialog, season_folder="Saison {season:0}")
    assert win.settings.naming.season_folder == "Saison {season:0}"
    assert _targets(win) != before  # live preview in the session
    with wait_worker(qtbot, win.worker.type_applied):
        dialog.reject()
    assert win.settings.naming == NamingSettings() and _targets(win) == before
    assert load_settings(win.session.settings_file).naming == saved  # nothing saved

    win.open_naming_dialog()
    dialog = win._naming_dialog
    _change(win, qtbot, dialog, season_folder="Saison {season:0}")
    changed = _targets(win)
    dialog.accept()
    assert win._naming_dialog is None
    assert load_settings(win.session.settings_file).naming.season_folder == "Saison {season:0}"
    assert _targets(win) == changed
