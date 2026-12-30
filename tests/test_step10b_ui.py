"""Step 10b interface: Clean Directory dialog, Empty Quarantine, Settings > Cleanup, auto mode at Apply."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from cleanname.core.cleanup import list_quarantine
from cleanname.core.config import Settings, load_settings, save_settings
from cleanname.core.history import KIND_CLEANUP, KIND_EMPTY_QUARANTINE, KIND_UNDO, HistoryStore
from cleanname.core.session import Session
from cleanname.ui.cleanup_dialog import CleanupDialog, TypedConfirmDialog
from cleanname.ui.main_window import MainWindow
from cleanname.ui.preferences_dialog import PreferencesDialog
from cleanname.ui.quarantine_dialog import EmptyQuarantineDialog
from helpers import build_plex_tree, wait_idle, wait_worker

pytestmark = pytest.mark.usefixtures("tick_all")

OLD = time.time() - 86400
CHECKED, UNCHECKED, PARTIAL = (Qt.CheckState.Checked, Qt.CheckState.Unchecked,
                               Qt.CheckState.PartiallyChecked)

FILES = {
    "R/Movie.mkv": 100_000, "R/Movie.nfo": 7, "R/a.url": 5, "R/b.log": 9, "R/c.sfv": 3,
    "R/poster.jpg": 4, "R/Sample/s.mkv": 100, "R/Sample/p.png": 4, "R/Big.sample.mkv": 60_000,
}


def make(root: Path, files: dict[str, int]) -> Path:
    for rel, size in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(os.urandom(1) * size)
        os.utime(p, (OLD, OLD))
    return root


def snap(root: Path) -> dict[str, tuple[bool, str]]:
    out = {}
    for p in sorted(root.rglob("*")):
        digest = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""
        out[str(p.relative_to(root))] = (p.is_dir(), digest)
    return out


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return make(tmp_path / "dl", FILES)


@pytest.fixture
def session(root: Path) -> Session:
    s = Session(Settings())
    s.input_paths = [root]
    return s


def open_dialog(qtbot, session: Session, **kw) -> CleanupDialog:
    dialog = CleanupDialog(session, HistoryStore(), **kw)
    qtbot.addWidget(dialog)
    dialog.start_detection()
    qtbot.waitUntil(lambda: dialog.state == "ready", timeout=30000)
    return dialog


def file_row(dialog: CleanupDialog, name: str):
    return next(item for c, item in dialog._file_items if c.name == name)


def wait_state(qtbot, dialog, state: str) -> None:
    qtbot.waitUntil(lambda: dialog.state == state, timeout=30000)


# -- tree and selection ----------------------------------------------------------------------------

def test_default_selection_and_tristate(qtbot, session: Session) -> None:
    d = open_dialog(qtbot, session)
    assert d.tree.headerItem().text(0) == "Name"
    assert [d.tree.headerItem().text(i) for i in range(5)] == ["Name", "Location", "Size", "Rule", "Action"]
    l1, l2 = d.level_item(1), d.level_item(2)
    assert l1.checkState(0) == CHECKED and l2.checkState(0) == UNCHECKED
    assert {n for n in ("a.url", "b.log", "c.sfv") if file_row(d, n).checkState(0) == CHECKED} == {
        "a.url", "b.log", "c.sfv"}
    assert file_row(d, "Movie.nfo").checkState(0) == UNCHECKED
    assert "Level 1" in l1.text(0) and "3 files" in l1.text(0) and "B" in l1.text(0)
    d.refresh_summary()
    assert d.summary_label.text().startswith("3 files selected")
    assert d.clean_button.text() == "Clean 3 Files" and d.clean_button.isEnabled()
    # one file of a category -> partially checked category and level
    file_row(d, "a.url").setCheckState(0, UNCHECKED)
    web = next(l1.child(i) for i in range(l1.childCount()) if l1.child(i).data(0, Qt.ItemDataRole.UserRole) == "web_shortcuts")
    assert web.checkState(0) == UNCHECKED and l1.checkState(0) == PARTIAL
    l2.setCheckState(0, CHECKED)  # a level click checks every file below
    assert file_row(d, "Movie.nfo").checkState(0) == CHECKED
    assert all(item.checkState(0) == CHECKED for c, item in d._file_items if c.level == 2)
    qtbot.waitUntil(lambda: d.clean_button.text() == "Clean 5 Files")  # coalesced update
    assert file_row(d, "p.png").text(1) == "dl/R/Sample" and file_row(d, "a.url").text(1) == "dl/R"


def test_select_buttons(qtbot, session: Session) -> None:
    d = open_dialog(qtbot, session)
    d.level2_button.click()
    levels = {c.name: item.checkState(0) for c, item in d._file_items}
    assert levels["Movie.nfo"] == CHECKED and levels["a.url"] == UNCHECKED
    d.none_button.click()
    assert d.selected_paths() == set() and not d.clean_button.isEnabled()
    assert d.clean_button.text() == "Clean 0 Files"
    d.level1_button.click()
    assert {c.name for c in d.selected_candidates()} == {"a.url", "b.log", "c.sfv"}
    assert d.summary_label.text().startswith("3 files selected")


def test_show_protected_and_ignored(qtbot, session: Session) -> None:
    d = open_dialog(qtbot, session)
    protected, ignored = d.extra_group("protected"), d.extra_group("ignored")
    assert protected is not None and protected.isHidden()
    d.show_protected_check.setChecked(True)
    assert not protected.isHidden()
    reasons = {protected.child(i).text(0): protected.child(i).text(4) for i in range(protected.childCount())}
    assert reasons["Movie.mkv"] == "protected (video)"
    assert "Plex artwork" in reasons["poster.jpg"]
    assert "possible sample — not certified" in reasons["Big.sample.mkv"]
    assert protected.child(0).flags() & Qt.ItemFlag.ItemIsUserCheckable == Qt.ItemFlag(0)  # greyed, no box
    assert ignored is None or ignored.isHidden() is False
    d.show_protected_check.setChecked(False)
    assert protected.isHidden()


def test_nothing_written_before_clean(qtbot, session: Session, root: Path, tmp_path: Path,
                                      _isolated_home: Path) -> None:
    before = snap(root)
    d = open_dialog(qtbot, session)
    d.level2_button.click()
    d.none_button.click()
    d.set_action("delete")
    assert snap(root) == before and not _isolated_home.exists()
    assert d.state == "ready"


def test_root_notes_refused_and_expanded(qtbot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    make(home / "Downloads", {"Film.2020.1080p-GRP/F.mkv": 500, "Film.2020.1080p-GRP/a.url": 5, "loose.url": 5})
    monkeypatch.setenv("HOME", str(home))
    s = Session(Settings())
    d = open_dialog(qtbot, s, roots=[home / "Downloads", home, tmp_path / "missing"],
                    confirm_scan=lambda text: True)
    texts = [d.roots_list.item(i).text() for i in range(3)]
    assert "whole folder — confirmed" in texts[0]  # a protected root designated by the user: scanned whole
    assert "refused" in texts[1] and "cannot read" in texts[2]
    assert d.roots_list.item(0).checkState() == CHECKED and d.roots_list.item(1).checkState() == UNCHECKED
    assert sorted(c.name for c, _ in d._file_items) == ["a.url", "loose.url"]
    assert d.extra_group("errors") is not None


def _fake_volume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from cleanname.core import cleanup as cu
    vol = make(tmp_path / "Films", {"top.url": 5, "A/B/C/D/E/F/G/deep.url": 5})
    real = os.path.realpath(vol)
    monkeypatch.setattr(cu, "_is_volume_root", lambda r: r == real)
    return vol


def test_volume_root_confirmation_cancel_then_continue(qtbot, tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    vol = _fake_volume(tmp_path, monkeypatch)
    asked: list[str] = []
    answers = iter([False, True])
    d = CleanupDialog(Session(Settings()), HistoryStore(), roots=[vol],
                      confirm_scan=lambda t: asked.append(t) or next(answers))
    qtbot.addWidget(d)
    d.start_detection()  # Cancel: nothing starts
    assert d.state == "idle" and d.report is None and len(asked) == 1
    assert asked[0].startswith(f"{vol} is the root of volume Films. Every sub-folder will be scanned")
    d.start_detection()  # Scan Everything
    qtbot.waitUntil(lambda: d.state == "ready", timeout=30000)
    assert sorted(c.name for c, _ in d._file_items) == ["deep.url", "top.url"]
    assert "whole volume — confirmed" in d.roots_list.item(0).text()
    assert d.roots_list.item(0).checkState() == CHECKED


def test_partial_report_needs_confirmation_to_clean(qtbot, tmp_path: Path) -> None:
    root = make(tmp_path / "dl", {f"R/f{i}.url": 5 for i in range(30)})
    s = Session(Settings())
    s.settings.cleanup.max_entries = 10
    s.input_paths = [root]
    asked: list[str] = []
    d = open_dialog(qtbot, s, confirm=lambda t, m: asked.append(t) or t != "Partial Report")
    assert d.report.partial and d.summary_label.text().startswith("Partial report")
    d.clean_button.click()
    assert asked == ["Move to Quarantine", "Partial Report"] and d.state == "ready"
    assert not d.report.partial_confirmed and (root / "R/f0.url").exists()


def test_settings_cleanup_depth_and_entries(qtbot) -> None:
    s = Settings()
    dlg = PreferencesDialog(s, neurelease_available=False)
    qtbot.addWidget(dlg)
    assert dlg.cleanup_depth_spin.value() == 0 and dlg.cleanup_entries_spin.value() == 200_000
    dlg.cleanup_depth_spin.setValue(4)
    dlg.cleanup_entries_spin.setValue(5000)
    out = dlg.result_settings()
    assert out.cleanup.max_depth == 4 and out.cleanup.max_entries == 5000


# -- cleaning ---------------------------------------------------------------------------------------

def test_quarantine_end_to_end_then_restore(qtbot, session: Session, root: Path) -> None:
    before = snap(root)
    asked: list[tuple[str, str]] = []
    d = open_dialog(qtbot, session, confirm=lambda t, m: asked.append((t, m)) or True)
    d.clean_button.click()
    wait_state(qtbot, d, "report")
    assert asked and asked[0][1] == "Move 3 files (17 B) to quarantine? You can restore them from History."
    for name in ("a.url", "b.log", "c.sfv"):
        assert not (root / "R" / name).exists()
    assert (root / "R/Movie.nfo").exists() and (root / "R/Movie.mkv").exists()
    rows = {d.report_tree.topLevelItem(i).text(0): d.report_tree.topLevelItem(i).text(2)
            for i in range(d.report_tree.topLevelItemCount())}
    assert rows["a.url"] == "quarantined" and set(rows) == {"a.url", "b.log", "c.sfv"}
    assert "Processed 3" in d.report_summary.text() and "Moved to quarantine" in d.report_summary.text()
    assert d.restore_button.isEnabled() and d.changed
    assert [b.kind for b in HistoryStore().list_batches()] == [KIND_CLEANUP]
    d.restore_button.click()
    qtbot.waitUntil(lambda: d.restored, timeout=30000)
    wait_state(qtbot, d, "report")
    assert snap(root) == before  # byte-identical, quarantine folders gone
    assert "Restored 3 files" in d.report_note.text() and not d.restore_button.isEnabled()
    assert [b.kind for b in HistoryStore().list_batches()][0] == KIND_UNDO
    d.done_button.click()
    assert d.result() == d.DialogCode.Accepted


def test_clean_declined_does_nothing(qtbot, session: Session, root: Path) -> None:
    before = snap(root)
    d = open_dialog(qtbot, session, confirm=lambda t, m: False)
    d.clean_button.click()
    assert d.state == "ready" and snap(root) == before and not HistoryStore().list_batches()


def test_delete_requires_typed_confirmation(qtbot, session: Session, root: Path) -> None:
    session.settings.cleanup.action = "delete"
    texts: list[str] = []
    answers = iter([False, True])
    d = open_dialog(qtbot, session, confirm_delete=lambda t: texts.append(t) or next(answers))
    assert d.action == "delete" and not d.warning_label.isHidden()
    assert d.action_control.current() == 1
    d.clean_button.click()  # declined: nothing happens
    assert (root / "R/a.url").exists() and d.state == "ready"
    d.clean_button.click()
    wait_state(qtbot, d, "report")
    assert texts[0].startswith("Permanently delete 3 files") and "cannot be undone" in texts[0]
    assert not (root / "R/a.url").exists() and not (root / ".cleanname-quarantine").exists()
    assert not d.restore_button.isVisibleTo(d) and "cannot be restored" in d.report_note.text()
    assert "Reclaimed" in d.report_summary.text()
    rows = {d.report_tree.topLevelItem(i).text(0): d.report_tree.topLevelItem(i).text(2)
            for i in range(d.report_tree.topLevelItemCount())}
    assert rows["a.url"] == "deleted"


def test_footer_action_switch_shows_warning(qtbot, session: Session) -> None:
    d = open_dialog(qtbot, session)
    assert d.action == "quarantine" and d.warning_label.isHidden()
    d.action_control.buttons[1].click()
    assert d.action == "delete" and not d.warning_label.isHidden()
    assert file_row(d, "a.url").text(4) == "Delete permanently"
    d.action_control.buttons[0].click()
    assert d.warning_label.isHidden() and file_row(d, "a.url").text(4) == "Quarantine"


def test_typed_confirm_dialog_needs_the_word(qtbot) -> None:
    dialog = TypedConfirmDialog("Delete", "Sure?")
    qtbot.addWidget(dialog)
    assert not dialog.confirm_button.isEnabled()
    dialog.edit.setText("delet")
    assert not dialog.confirm_button.isEnabled()
    dialog.edit.setText("delete")
    assert dialog.confirm_button.isEnabled()
    assert "Permanent — cannot be undone" == dialog.warning_label.text()


def test_export_report_json(qtbot, session: Session, tmp_path: Path) -> None:
    out = tmp_path / "report.json"
    d = open_dialog(qtbot, session, confirm=lambda t, m: True, save_path=lambda name: str(out))
    d.clean_button.click()
    wait_state(qtbot, d, "report")
    d.export_button.click()
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["action"] == "quarantine" and data["summary"]["quarantined"] == 3
    assert data["batch_id"] and len(data["candidates"]) >= 3 and data["protected"]
    assert str(out) in d.report_note.text()


def test_close_blocked_while_detecting_cancels(qtbot, session: Session) -> None:
    d = CleanupDialog(session, HistoryStore())
    qtbot.addWidget(d)
    d.start_detection()
    d.reject()  # cancel requested, closes once the worker answers
    qtbot.waitUntil(lambda: d.result() == d.DialogCode.Rejected, timeout=30000)


# -- Empty Quarantine -----------------------------------------------------------------------------

def test_empty_quarantine_with_confirmation(qtbot, session: Session, root: Path) -> None:
    d = open_dialog(qtbot, session, confirm=lambda t, m: True)
    d.clean_button.click()
    wait_state(qtbot, d, "report")
    d.done_button.click()
    assert list_quarantine(root, session.settings).files
    answers = iter([False, True])
    asked: list[str] = []
    q = EmptyQuarantineDialog(session, HistoryStore(), confirm_delete=lambda t: asked.append(t) or next(answers))
    qtbot.addWidget(q)
    q.start()
    qtbot.waitUntil(lambda: q.state == "ready", timeout=30000)
    assert q.table.rowCount() == 1 and q.table.item(0, 1).text() == "3" and q.empty_button.isEnabled()
    assert "reversible" not in q.intro_label.text().lower() and "no longer be restored" in q.intro_label.text()
    q.empty_button.click()  # declined
    assert q.state == "ready" and list_quarantine(root, session.settings).files
    q.empty_button.click()
    qtbot.waitUntil(lambda: q.state == "done", timeout=30000)
    assert asked[0].startswith("Permanently delete 3 files") and "cannot be undone" in asked[0]
    assert "Permanently deleted 3 files" in q.status_label.text() and "cannot be undone" in q.status_label.text()
    assert not (root / ".cleanname-quarantine").exists()
    assert HistoryStore().list_batches()[0].kind == KIND_EMPTY_QUARANTINE


def test_empty_quarantine_when_nothing(qtbot, session: Session) -> None:
    q = EmptyQuarantineDialog(session, HistoryStore())
    qtbot.addWidget(q)
    q.start()
    qtbot.waitUntil(lambda: q.state == "ready", timeout=30000)
    assert q.status_label.text() == "The quarantine is empty." and not q.empty_button.isEnabled()


# -- Settings > Cleanup ---------------------------------------------------------------------------

def test_settings_cleanup_tab_persists(qtbot, tmp_path: Path) -> None:
    s = Settings()
    dialog = PreferencesDialog(s, neurelease_available=False)
    qtbot.addWidget(dialog)
    names = [dialog.sections.item(i).text() for i in range(dialog.sections.count())]
    assert names == ["General", "Naming", "Collections", "Files", "Cleanup"] and dialog.pages.count() == 5
    dialog.sections.setCurrentRow(4)
    assert dialog.pages.currentIndex() == 4
    assert dialog.cleanup_mode_combo.currentData() == "dry_run"
    assert dialog.cleanup_action_combo.currentData() == "quarantine" and dialog.cleanup_action_warning.isHidden()
    t = dialog.cleanup_table
    assert t.rowCount() == 11 and [t.horizontalHeaderItem(i).text() for i in range(5)] == [
        "Category", "Level", "Description", "Enabled", "Auto"]
    assert t.item(0, 4).checkState() == CHECKED and t.item(0, 4).text() == ""
    assert t.item(4, 4).checkState() == UNCHECKED and t.item(4, 4).text() == "only when explicitly enabled"
    assert "Automatic" in dialog.cleanup_mode_note.text() and "Apply" in dialog.cleanup_mode_note.text()

    dialog.cleanup_mode_combo.setCurrentIndex(dialog.cleanup_mode_combo.findData("auto"))
    dialog.cleanup_action_combo.setCurrentIndex(dialog.cleanup_action_combo.findData("delete"))
    assert not dialog.cleanup_action_warning.isHidden()
    t.item(4, 4).setCheckState(CHECKED)  # text_metadata auto
    t.item(1, 3).setCheckState(UNCHECKED)  # web_shortcuts disabled
    out = dialog.result_settings()
    assert out.cleanup.mode == "auto" and out.cleanup.action == "delete"
    assert out.cleanup.categories.text_metadata.auto and not out.cleanup.categories.web_shortcuts.enabled
    assert out.cleanup.categories.logs.auto  # untouched
    path = tmp_path / "settings.json"
    save_settings(out, path)
    again = load_settings(path)
    assert again.cleanup.mode == "auto" and again.cleanup.categories.text_metadata.auto
    reopened = PreferencesDialog(again, neurelease_available=False)
    qtbot.addWidget(reopened)
    assert reopened.cleanup_mode_combo.currentData() == "auto"
    assert reopened.cleanup_table.item(4, 4).checkState() == CHECKED
    assert reopened.cleanup_table.item(1, 3).checkState() == UNCHECKED
    reopened.restore_defaults()
    assert reopened.cleanup_mode_combo.currentData() == "dry_run"
    assert reopened.cleanup_action_combo.currentData() == "quarantine"
    assert reopened.cleanup_table.item(4, 4).checkState() == UNCHECKED
    assert reopened.cleanup_table.item(1, 3).checkState() == CHECKED
    assert reopened.result_settings().cleanup == Settings().cleanup


def test_settings_empty_quarantine_button_signals(qtbot) -> None:
    dialog = PreferencesDialog(Settings(), neurelease_available=False)
    qtbot.addWidget(dialog)
    with qtbot.waitSignal(dialog.empty_quarantine_requested):
        dialog.empty_quarantine_button.click()


# -- main window ----------------------------------------------------------------------------------

JUNK = {"a.url": 5, "Thumbs.db": 6, "notes.nfo": 7}


@pytest.fixture
def dl(tmp_path: Path) -> Path:
    dl = build_plex_tree(tmp_path)
    make(dl, {f"{k}": v for k, v in JUNK.items()})
    for p in dl.rglob("*"):
        if p.is_file():
            os.utime(p, (OLD, OLD))
    return dl


def _load(window: MainWindow, qtbot, dl: Path) -> None:
    with wait_worker(qtbot, window.worker.finished):
        window.add_paths([dl])
    wait_idle(qtbot, window)


def _apply(window: MainWindow, qtbot) -> None:
    with wait_worker(qtbot, window.worker.apply_finished):
        window.apply_button.click()
    wait_idle(qtbot, window)


def test_menu_entries_and_actions(qtbot) -> None:
    window = MainWindow(Settings())
    qtbot.addWidget(window)
    assert window.act_clean.text() == "Clean Directory…" and window.act_clean.shortcut().toString() == "Ctrl+Shift+K"
    assert window.act_empty_quarantine.text() == "Empty Quarantine…"
    file_menu = next(a.menu() for a in window.menuBar().actions() if a.text() == "File")
    assert window.act_clean in file_menu.actions()
    assert window.act_clean in window.header.menu.actions()


def test_auto_mode_at_apply_cleans_auto_categories_only(qtbot, dl: Path, tmp_path: Path) -> None:
    s = Settings()
    s.cleanup.mode = "auto"
    window = MainWindow(s, state_path=tmp_path / "ui_state.json")
    qtbot.addWidget(window)
    window._show_problems = lambda *a: None
    _load(window, qtbot, dl)
    assert (dl / "a.url").exists()
    _apply(window, qtbot)
    # level 1 (auto by default) gone, level 2 (.nfo of the notes) kept: no auto flag
    assert not (dl / "a.url").exists() and not (dl / "Thumbs.db").exists()
    assert (dl / "notes.nfo").exists()
    kinds = [b.kind for b in HistoryStore().list_batches()]
    assert kinds.count("cleanup") == 1 and kinds.count("apply") == 1  # two separate batches
    assert kinds.index("apply") < kinds.index("cleanup")  # newest first: the cleanup ran first
    message = window.statusBar().currentMessage()
    assert message.startswith("Cleanup: 2 files quarantined · Renamed ")
    assert (dl / "The Matrix (1999)" / "The Matrix (1999).mkv").is_file()  # the renames still happen
    assert not [i for i in window.session.items if not os.path.lexists(i.source)]


def test_auto_mode_level2_needs_explicit_auto(qtbot, dl: Path, tmp_path: Path) -> None:
    s = Settings()
    s.cleanup.mode = "auto"
    s.cleanup.categories.text_metadata.auto = True
    window = MainWindow(s, state_path=tmp_path / "ui_state.json")
    qtbot.addWidget(window)
    window._show_problems = lambda *a: None
    _load(window, qtbot, dl)
    _apply(window, qtbot)
    assert not (dl / "notes.nfo").exists()  # explicit level 2 auto
    assert not (dl / "a.url").exists()
    assert next(dl.rglob("*.mkv"), None) is not None  # videos are never touched
    assert [b.kind for b in HistoryStore().list_batches()].count("cleanup") == 1


def test_default_mode_apply_unchanged(qtbot, dl: Path, tmp_path: Path) -> None:
    window = MainWindow(Settings(), state_path=tmp_path / "ui_state.json")
    qtbot.addWidget(window)
    _load(window, qtbot, dl)
    _apply(window, qtbot)
    assert (dl / "a.url").exists() and (dl / "Thumbs.db").exists()
    assert [b.kind for b in HistoryStore().list_batches()] == ["apply"]
    assert window.statusBar().currentMessage().startswith("Renamed ")


def test_window_refreshes_after_cleanup(qtbot, dl: Path, tmp_path: Path, monkeypatch) -> None:
    window = MainWindow(Settings(), state_path=tmp_path / "ui_state.json")
    qtbot.addWidget(window)
    _load(window, qtbot, dl)
    nfo = [i for i in window.session.items if i.source.name.endswith(".nfo")]
    assert nfo
    monkeypatch.setattr(CleanupDialog, "_ask", lambda self, t, m: True)
    dialog = window.clean_directory()
    assert dialog is not None and window.clean_directory() is None  # one at a time
    qtbot.waitUntil(lambda: dialog.state == "ready", timeout=30000)
    dialog.level2_button.click()
    with wait_worker(qtbot, window.worker.finished):
        dialog.clean_button.click()
        wait_state(qtbot, dialog, "report")
        dialog.done_button.click()
    wait_idle(qtbot, window)
    assert not any(i.source.suffix == ".nfo" for i in window.session.items)
    assert not (dl / "notes.nfo").exists()


def test_refresh_after_cleanup_prunes_off_the_ui_thread(qtbot, dl: Path, tmp_path: Path, monkeypatch) -> None:
    window = MainWindow(Settings(), state_path=tmp_path / "ui_state.json")
    qtbot.addWidget(window)
    _load(window, qtbot, dl)
    victim = next(i for i in window.session.items if i.source.name.endswith(".nfo"))
    victim.source.unlink()
    threads: list[threading.Thread] = []
    real = Session.prune_missing

    def spy(self):
        threads.append(threading.current_thread())
        return real(self)

    monkeypatch.setattr(Session, "prune_missing", spy)
    with wait_worker(qtbot, window.worker.finished):
        window.refresh_after_cleanup([dl])
        assert window.is_busy  # the prune is a worker task, not a call on the UI thread
    wait_idle(qtbot, window)
    assert threads and all(t is not threading.main_thread() for t in threads)
    assert victim.id not in {i.id for i in window.session.items}
