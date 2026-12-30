"""Tests of the status counter, the settings dialog, the history dialog and the icon (offscreen)."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialogButtonBox

from cleanname.core.config import Settings, load_settings, save_settings, settings_path
from cleanname.core.models import ItemStatus
from cleanname.ui.app_icon import icon_path, load_app_icon
from cleanname.ui.history_dialog import HistoryDialog, batch_status
from cleanname.ui.main_window import MainWindow
from cleanname.ui.preferences_dialog import PreferencesDialog, parse_extensions
from helpers import wait_worker, build_plex_tree, dir_names, file_contents

pytestmark = pytest.mark.usefixtures("tick_all")


@pytest.fixture
def dl(tmp_path: Path) -> Path:
    return build_plex_tree(tmp_path)


@pytest.fixture
def window(dl: Path, qtbot) -> MainWindow:
    win = MainWindow(Settings())
    qtbot.addWidget(win)
    return win


def _idle(window: MainWindow, qtbot) -> None:
    qtbot.waitUntil(lambda: not window.is_busy, timeout=30000)
    qtbot.waitUntil(lambda: not window._plan_stale, timeout=30000)  # the plan is checked after the rows


def _load(window: MainWindow, qtbot, dl: Path) -> None:
    with wait_worker(qtbot, window.worker.finished):
        window.add_paths([dl])
    _idle(window, qtbot)


def _walk(nodes):
    for node in nodes:
        yield node
        yield from _walk(node.children)


# -- status counter ------------------------------------------------------------------------------
def test_counter_includes_children(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    nodes = [n for n in _walk(window.session.tree()) if n.group is None]  # virtual show rows are no items
    roots = {id(n) for n in window.session.tree()}
    children = [n for n in nodes if id(n) not in roots]
    assert children
    review_children = [n for n in children if n.item.status is ItemStatus.REVIEW]
    assert review_children, "the scenario must contain a child that needs review"
    review_total = sum(1 for n in nodes if n.item.status is ItemStatus.REVIEW)
    text = window.counts_label.text()
    assert text.startswith(f"{len(nodes)} items")
    assert f"{review_total} need review" in text
    assert len(nodes) > len(window.session.tree())


# -- preferences ---------------------------------------------------------------------------------
def test_parse_extensions() -> None:
    assert parse_extensions("MKV, .mp4 ,mkv") == ["mkv", "mp4"]
    assert parse_extensions("") == []
    assert parse_extensions("mk v") is None
    assert parse_extensions("mkv;mp4") is None


def test_preferences_round_trip_and_persist(qtbot) -> None:
    dialog = PreferencesDialog(Settings(), neurelease_available=True)
    qtbot.addWidget(dialog)
    dialog.case_combo.setCurrentIndex(dialog.case_combo.findData("title"))
    dialog.portable_check.setChecked(False)
    dialog.colon_edit.setText(" – ")
    dialog.edition_check.setChecked(False)
    dialog.video_edit.setText("mkv, .MP4")
    dialog.subtitle_edit.setText("srt")
    dialog.depth_spin.setValue(5)
    dialog.exclude_edit.setPlainText("*.part\n\n@eaDir")
    dialog.items_spin.setValue(123)
    dialog.verify_combo.setCurrentIndex(dialog.verify_combo.findData("size"))
    dialog.second_check.setChecked(False)
    result = dialog.result_settings()
    assert result.clean.title_case == "title" and not result.clean.portable_names
    assert result.clean.colon_replacement == " – " and not result.clean.keep_edition_tags
    assert result.extensions.video == ["mkv", "mp4"] and result.extensions.subtitle == ["srt"]
    assert result.scan.max_depth == 5 and result.scan.max_items == 123
    assert result.scan.exclude_patterns == ["*.part", "@eaDir"]
    assert result.execution.verify == "size" and not result.parsing.second_opinion
    save_settings(result)
    assert load_settings(settings_path()) == result


def test_preferences_validation_blocks_ok(qtbot) -> None:
    dialog = PreferencesDialog(Settings(), neurelease_available=True)
    qtbot.addWidget(dialog)
    assert dialog.ok_button.isEnabled() and not dialog.error_label.text()
    dialog.video_edit.setText("mk v")
    assert not dialog.ok_button.isEnabled() and dialog.error_label.text()
    dialog.video_edit.setText("mkv")
    dialog.colon_edit.setText("a/b")
    assert not dialog.ok_button.isEnabled()
    dialog.colon_edit.setText(" - ")
    assert dialog.ok_button.isEnabled()


def test_preferences_restore_defaults(qtbot) -> None:
    changed = Settings()
    changed.clean.title_case = "preserve"
    changed.scan.max_depth = 9
    changed.extensions.video = ["mkv"]
    dialog = PreferencesDialog(changed, neurelease_available=True)
    qtbot.addWidget(dialog)
    assert dialog.depth_spin.value() == 9
    dialog.buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).click()
    result = dialog.result_settings()
    defaults = Settings()
    assert result.clean == defaults.clean and result.scan == defaults.scan
    assert result.extensions.video == defaults.extensions.video


def test_preferences_second_opinion_disabled_without_neurelease(qtbot) -> None:
    dialog = PreferencesDialog(Settings(), neurelease_available=False)
    qtbot.addWidget(dialog)
    assert not dialog.second_check.isEnabled()
    assert "not installed" in dialog.second_note.text()
    assert dialog.result_settings().parsing.second_opinion is True  # untouched


def test_preferences_change_saves_and_reanalyzes(window: MainWindow, qtbot, dl: Path) -> None:
    _load(window, qtbot, dl)
    new = Settings()
    new.clean.colon_replacement = " – "
    new.clean.title_case = "preserve"
    with wait_worker(qtbot, window.worker.finished):
        window.apply_preferences(new)
    _idle(window, qtbot)
    assert window.settings.clean.title_case == "preserve"
    assert window.session.settings is window.settings
    assert load_settings().clean.title_case == "preserve"


def test_preferences_unchanged_does_not_reanalyze(window: MainWindow, qtbot, dl: Path, monkeypatch) -> None:
    _load(window, qtbot, dl)
    calls: list[int] = []
    monkeypatch.setattr(window, "reanalyze", lambda: calls.append(1))
    window.apply_preferences(Settings())
    assert not calls
    changed = Settings()
    changed.scan.max_depth = 7
    changed.execution.verify = "size"
    window.apply_preferences(changed)
    assert not calls and window.settings.scan.max_depth == 7  # saved, nothing to analyse again
    changed = copy.deepcopy(changed)
    changed.clean.title_case = "preserve"
    window.apply_preferences(changed)
    assert calls == [1]


def test_settings_menu_action(window: MainWindow, monkeypatch) -> None:
    assert window.act_settings.shortcut().toString() == "Ctrl+,"
    shown: list[bool] = []
    monkeypatch.setattr(PreferencesDialog, "exec", lambda self: shown.append(True) or 0)
    window.act_settings.trigger()
    assert shown


# -- history -------------------------------------------------------------------------------------
def _apply(window: MainWindow, qtbot, dl: Path) -> tuple[dict, set]:
    before = (file_contents(dl), dir_names(dl))
    _load(window, qtbot, dl)
    with wait_worker(qtbot, window.worker.apply_finished):
        window.apply()
    _idle(window, qtbot)
    return before


def test_history_lists_batches_and_details(window: MainWindow, qtbot, dl: Path) -> None:
    _apply(window, qtbot, dl)
    dialog = HistoryDialog(window.history, window.settings, window)
    qtbot.addWidget(dialog)
    assert dialog.batch_table.rowCount() == 1
    assert dialog.batch_table.item(0, 1).text() == "Apply"
    assert dialog.batch_table.item(0, 5).text() == "Complete"
    assert not dialog.undo_button.isEnabled()
    dialog.batch_table.selectRow(0)
    assert dialog.undo_button.isEnabled()
    assert dialog.op_table.rowCount() == int(dialog.batch_table.item(0, 2).text())
    assert "→" in dialog.op_table.item(0, 0).text() and dialog.op_table.item(0, 1).text() == "done"


def test_undo_selected_batch_end_to_end(window: MainWindow, qtbot, dl: Path, monkeypatch) -> None:
    before_files, before_dirs = _apply(window, qtbot, dl)
    assert file_contents(dl) != before_files
    asked: list[str] = []
    window.show_history()
    dialog = window._history_dialog
    monkeypatch.setattr(dialog, "_confirm", lambda title, text: asked.append(text) or True)
    dialog.batch_table.selectRow(0)
    with wait_worker(qtbot, window.worker.undo_finished):
        dialog.undo_button.click()
    _idle(window, qtbot)
    assert asked and asked[0].startswith("Undo this batch (")
    assert file_contents(dl) == before_files and dir_names(dl) == before_dirs
    # the dialog was refreshed: apply batch is Undone, an Undo batch is listed
    kinds = [dialog.batch_table.item(r, 1).text() for r in range(dialog.batch_table.rowCount())]
    statuses = [dialog.batch_table.item(r, 5).text() for r in range(dialog.batch_table.rowCount())]
    assert sorted(kinds) == ["Apply", "Undo"] and "Undone" in statuses
    dialog.batch_table.selectRow(kinds.index("Apply"))
    assert not dialog.undo_button.isEnabled()
    dialog.batch_table.selectRow(kinds.index("Undo"))
    assert not dialog.undo_button.isEnabled()


def test_undo_selected_batch_declined_and_conflicts_announced(window: MainWindow, qtbot, dl: Path) -> None:
    _apply(window, qtbot, dl)
    after = file_contents(dl)
    victim = next(p for p in sorted(dl.rglob("*.mkv")) if p.name.startswith("The Matrix"))
    victim.write_bytes(b"modified since the batch")
    asked: list[str] = []
    dialog = HistoryDialog(window.history, window.settings, window,
                           confirm=lambda title, text: asked.append(text) or False)
    qtbot.addWidget(dialog)
    emitted: list[str] = []
    dialog.undo_requested.connect(emitted.append)
    dialog.batch_table.selectRow(0)
    dialog.undo_button.click()
    assert asked and "skipped and reported" in asked[0]
    assert not emitted
    assert {k: v for k, v in file_contents(dl).items() if k != str(victim.relative_to(dl))} == {
        k: v for k, v in after.items() if k != str(victim.relative_to(dl))}


def test_undo_selected_batch_builds_no_plan_on_the_ui_thread(window: MainWindow, qtbot, dl: Path,
                                                             monkeypatch) -> None:
    _apply(window, qtbot, dl)
    monkeypatch.setattr(window.history, "build_undo_plan", lambda *a: pytest.fail("built by the dialog"))
    dialog = HistoryDialog(window.history, window.settings, window, confirm=lambda title, text: True)
    qtbot.addWidget(dialog)
    emitted: list[str] = []
    dialog.undo_requested.connect(emitted.append)
    dialog.batch_table.selectRow(0)
    dialog.undo_button.click()
    assert len(emitted) == 1


def test_history_reveal_folder_and_status(window: MainWindow, qtbot, dl: Path, monkeypatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr("cleanname.ui.history_dialog.subprocess.run", lambda cmd, **k: calls.append(cmd))
    dialog = HistoryDialog(window.history, window.settings, window)
    qtbot.addWidget(dialog)
    monkeypatch.setattr("cleanname.ui.history_dialog.QMessageBox.information", lambda *a: None)
    dialog.reveal_button.click()
    assert not calls  # no history yet: nothing to reveal
    _apply(window, qtbot, dl)
    dialog.reveal_button.click()
    assert calls == [["open", str(window.history.root)]]
    assert batch_status(window.history.list_batches()[0]) == "Complete"


def test_history_menu_action(window: MainWindow) -> None:
    assert window.act_history.shortcut().toString() == "Ctrl+Shift+H"
    window.act_history.trigger()
    assert window._history_dialog is not None and window._history_dialog.isVisible()
    window._history_dialog.close()


# -- icon ----------------------------------------------------------------------------------------
def test_icon_loaded_when_present(window: MainWindow) -> None:
    path = icon_path()
    assert path is not None and path.name == "CleanName.icns"
    assert load_app_icon() is not None
    assert not window.windowIcon().isNull()
