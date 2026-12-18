"""Selection check boxes: defaults, tri-state, Space, Check/Uncheck All, header box, Apply count and scope."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from cleanname.core.config import Settings
from cleanname.ui.header import apply_text
from cleanname.ui.main_window import MainWindow
from cleanname.ui.table_model import COL_ORIGINAL
from helpers import BB, MATRIX, build_plex_tree, wait_idle, wait_worker

EP3 = "Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.mkv"
EP4 = "Breaking.Bad.S02E04.1080p.BluRay.x264-GROUP.mkv"
CHECK = Qt.ItemDataRole.CheckStateRole


@pytest.fixture
def dl(tmp_path: Path) -> Path:
    base = build_plex_tree(tmp_path)
    (base / "Alien (1979)").mkdir()
    (base / "Alien (1979)" / "Alien (1979).mkv").write_bytes(b"already fine")
    return base


@pytest.fixture
def window(dl: Path, qtbot) -> MainWindow:
    win = MainWindow(Settings())
    qtbot.addWidget(win)
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([dl])
    wait_idle(qtbot, win)
    return win


def _index(win: MainWindow, name: str, column: int = 0):
    def walk(parent):
        for row in range(win.proxy.rowCount(parent)):
            index = win.proxy.index(row, 0, parent)
            yield index
            yield from walk(index)

    found = next(i for i in walk(win.proxy.index(-1, -1))
                 if (win.model.node_item(win.proxy.mapToSource(i)) is not None  # virtual group rows
                     and win.model.node_item(win.proxy.mapToSource(i)).source.name == name))
    return found.sibling(found.row(), column)


def _state(win: MainWindow, name: str):
    return _index(win, name).data(CHECK)


def _set(win: MainWindow, name: str, checked: bool) -> None:
    state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
    assert win.proxy.setData(_index(win, name), state, CHECK)


def _select(win: MainWindow, name: str) -> None:
    index = _index(win, name)
    win.tree.setCurrentIndex(index)
    win.tree.selectionModel().select(index, win.tree.selectionModel().SelectionFlag.ClearAndSelect
                                     | win.tree.selectionModel().SelectionFlag.Rows)


def _real_ops(win: MainWindow) -> int:
    """Operations that would run for the checked items, counted from a freshly built filtered plan."""
    plan = win.session.build_plan(win._apply_filter())
    return sum(1 for op in plan.operations if op.selected and not op.is_blocked)


def _sources(win: MainWindow) -> set[str]:
    plan = win.session.build_plan(win._apply_filter())
    return {op.source.name for op in plan.operations if op.selected and not op.is_blocked}


def test_default_checked_for_changes_and_absent_when_unchanged(window: MainWindow) -> None:
    assert _state(window, f"{MATRIX}.mkv") == Qt.CheckState.Checked
    assert _state(window, "Dune.2021.2160p.BluRay-GRP.mkv") == Qt.CheckState.Checked
    assert _state(window, "Alien (1979).mkv") is None  # nothing to do: no box
    flags = window.proxy.flags(_index(window, "Alien (1979).mkv"))
    assert not flags & Qt.ItemFlag.ItemIsUserCheckable
    assert window.proxy.flags(_index(window, f"{MATRIX}.mkv")) & Qt.ItemFlag.ItemIsUserCheckable
    assert window.proxy.data(_index(window, f"{MATRIX}.mkv", 1), CHECK) is None  # first column only
    assert window.model.columns()[0] == COL_ORIGINAL


def test_parent_and_children_are_tristate(window: MainWindow) -> None:
    movie = f"{MATRIX}.mkv"
    _set(window, "Gag Reel.mkv", False)
    assert _state(window, "Gag Reel.mkv") == Qt.CheckState.Unchecked
    assert _state(window, movie) == Qt.CheckState.PartiallyChecked
    linked = (movie, "Gag Reel.mkv", "Visual.Effects.mkv", f"{MATRIX}.nfo", "English.srt")
    _set(window, movie, False)  # a parent acts on its linked files, even those listed in other folders
    assert all(_state(window, n) == Qt.CheckState.Unchecked for n in linked)
    _set(window, movie, True)
    assert all(_state(window, n) == Qt.CheckState.Checked for n in linked)
    assert _state(window, "Dune.2021.2160p.BluRay-GRP.mkv") == Qt.CheckState.Checked


def test_space_toggles_the_selected_row(window: MainWindow, qtbot) -> None:
    _select(window, EP3)
    window.tree.setFocus()
    QTest.keyClick(window.tree, Qt.Key.Key_Space)
    assert _state(window, EP3) == Qt.CheckState.Unchecked
    assert _state(window, EP4) == Qt.CheckState.Checked
    QTest.keyClick(window.tree, Qt.Key.Key_Space)
    assert _state(window, EP3) == Qt.CheckState.Checked
    assert _state(window, "Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.fr.srt") == Qt.CheckState.Checked


def test_check_all_uncheck_all_and_the_apply_label(window: MainWindow) -> None:
    total = window.session.pending_count
    assert window.apply_button.text() == apply_text(total) == f"Apply {total} changes"
    window.act_uncheck_all.trigger()
    assert _state(window, f"{MATRIX}.mkv") == Qt.CheckState.Unchecked
    assert window.apply_button.text() == "Nothing to apply" and not window.apply_button.isEnabled()
    assert not window.act_apply.isEnabled()
    window.act_check_all.trigger()
    assert window.apply_button.text() == f"Apply {total} changes" and window.apply_button.isEnabled()
    assert apply_text(1) == "Apply 1 change"


def test_header_box_acts_on_the_visible_rows(window: MainWindow, qtbot) -> None:
    header = window.tree.check_header
    qtbot.waitUntil(lambda: header.check_state == Qt.CheckState.Checked, timeout=3000)
    window.search.setText("Dune")
    qtbot.waitUntil(lambda: window.proxy.rowCount() == 1, timeout=3000)
    header.toggle_requested.emit()  # all visible are checked: uncheck them
    assert _state(window, "Dune.2021.2160p.BluRay-GRP.mkv") == Qt.CheckState.Unchecked
    window.search.setText("")
    qtbot.waitUntil(lambda: window.proxy.rowCount() > 1, timeout=3000)
    assert _state(window, f"{MATRIX}.mkv") == Qt.CheckState.Checked  # hidden rows were not touched
    qtbot.waitUntil(lambda: header.check_state == Qt.CheckState.PartiallyChecked, timeout=3000)
    header.toggle_requested.emit()  # some checked: check everything visible
    assert _state(window, "Dune.2021.2160p.BluRay-GRP.mkv") == Qt.CheckState.Checked
    header.toggle_requested.emit()
    assert window.apply_button.text() == "Nothing to apply"


def test_checks_survive_a_reanalysis_and_a_type_change(window: MainWindow, qtbot) -> None:
    _set(window, "Dune.2021.2160p.BluRay-GRP.mkv", False)
    _set(window, "Gag Reel.mkv", False)
    with wait_worker(qtbot, window.worker.finished):
        window.reanalyze()
    wait_idle(qtbot, window)
    assert _state(window, "Dune.2021.2160p.BluRay-GRP.mkv") == Qt.CheckState.Unchecked
    reel = window.model.node_item(window.proxy.mapToSource(_index(window, "Gag Reel.mkv")))
    window.model.set_content_type(reel, "trailer")
    qtbot.waitUntil(lambda: window.apply_button.text() != "Checking…", timeout=10000)
    assert _state(window, "Gag Reel.mkv") == Qt.CheckState.Unchecked
    assert "Gag Reel-trailer.mkv" not in _sources(window)


def test_count_is_the_number_of_real_operations_of_the_checked_items(window: MainWindow) -> None:
    def shown() -> int:
        return int(window.apply_button.text().split()[1])

    assert shown() == _real_ops(window) == window.session.pending_count
    _set(window, "Gag Reel.mkv", False)
    assert shown() == _real_ops(window) == window.session.pending_count - 1
    before = shown()
    _set(window, EP3, False)  # a video carries its two subtitles
    ops = [o for o in window.session.plan.operations if o.source.name.startswith(EP3[:-4])]
    assert len(ops) == 2  # video + fr.srt (the folder is not one of them)
    assert shown() == before - len(ops) == _real_ops(window)
    _set(window, EP4, False)  # nothing of the folder is checked any more: its own operation drops
    folder_op = next(o for o in window.session.plan.operations if o.source.name == BB)
    assert folder_op.selected
    assert BB not in _sources(window)
    assert shown() == _real_ops(window)
    window.act_uncheck_all.trigger()
    assert window.apply_button.text() == "Nothing to apply"


def test_apply_runs_only_the_checked_items(window: MainWindow, dl: Path, qtbot) -> None:
    _set(window, "Gag Reel.mkv", False)
    _set(window, EP3, False)
    _set(window, EP4, False)  # unchecks the whole Breaking Bad folder
    with wait_worker(qtbot, window.worker.apply_finished):
        window.apply()
    wait_idle(qtbot, window)
    assert (dl / "The Matrix (1999)" / "Gag Reel.mkv").exists()  # unchecked: keeps its name
    assert not list((dl / "The Matrix (1999)").glob("Gag Reel-*"))
    assert (dl / BB / EP3).exists() and (dl / BB / EP4).exists()
    assert (dl / BB / "Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.fr.srt").exists()  # sidecar follows
    assert (dl / BB).is_dir()  # no checked element: the folder keeps its name
    assert (dl / "Dune (2021)").exists() or any(p.name.startswith("Dune (2021)") for p in dl.iterdir())
    matrix = [p.name for p in dl.iterdir() if "Matrix" in p.name]
    assert matrix == ["The Matrix (1999)"]  # checked elements: the folder and its files changed
    files = {p.name for p in (dl / "The Matrix (1999)").rglob("*") if p.is_file()}
    assert "The Matrix (1999).mkv" in files and "The Matrix (1999).nfo" in files
    assert "Gag Reel.mkv" in files


def test_sidecars_follow_an_unchecked_video(window: MainWindow, dl: Path, qtbot) -> None:
    _set(window, f"{MATRIX}.mkv", False)
    assert _sources(window).isdisjoint({f"{MATRIX}.mkv", f"{MATRIX}.nfo", "English.srt"})
    with wait_worker(qtbot, window.worker.apply_finished):
        window.apply()
    wait_idle(qtbot, window)
    assert (dl / MATRIX / f"{MATRIX}.mkv").exists() and (dl / MATRIX / f"{MATRIX}.nfo").exists()
    assert (dl / MATRIX / "Subs" / "English.srt").exists()
    assert not (dl / MATRIX / "The Matrix (1999).mkv").exists()


def test_a_folder_checked_in_the_folders_view_is_renamed_alone(window: MainWindow, dl: Path, qtbot) -> None:
    window.act_uncheck_all.trigger()
    window.set_view("folders")
    folders = window.folder_model
    row = next(r for r in range(folders.rowCount()) if folders.row_at(r).path.name == BB)
    index = window.folder_proxy.mapFromSource(folders.index(row, 0))
    assert index.data(CHECK) == Qt.CheckState.Unchecked
    assert window.folder_proxy.setData(index, Qt.CheckState.Checked, CHECK)
    assert window.apply_button.text() == "Apply 1 change"
    with wait_worker(qtbot, window.worker.apply_finished):
        window.apply()
    wait_idle(qtbot, window)
    assert not (dl / BB).exists() and (dl / "Breaking Bad" / "Breaking Bad - Saison 2").is_dir()
    assert (dl / MATRIX).is_dir()  # nothing else moved


def test_user_edits_snapshot_is_keyed_by_path(window: MainWindow) -> None:
    _set(window, "Gag Reel.mkv", False)
    snap = window.session.user_edits_snapshot()
    assert any(p.endswith("Gag Reel.mkv") for p in snap["unchecked"])
    assert set(snap) == {"content_types", "names", "unchecked", "checked_dirs"}


def test_apply_tooltip_explains_files_and_folders(window: MainWindow) -> None:
    n = int(window.apply_button.text().split()[1])
    files, folders = window.session.count_breakdown(window.session.accepted_ids(window._item_filter()))
    assert files + folders == n == _real_ops(window) and folders >= 1
    tip = window.apply_button.toolTip()
    assert f"{files} file" in tip and f"{folders} folder" in tip
    window.act_uncheck_all.trigger()
    assert "folder" not in window.apply_button.toolTip()


def test_a_cancelled_plan_keeps_the_conflicts(window: MainWindow, dl: Path) -> None:
    from cleanname.core.planner import PlanCancelled

    (dl / MATRIX / "The Matrix (1999).mkv").write_bytes(b"in the way")
    window.session.refresh_plan()
    blocked = {i.id for i in window.session.items if i.status.value == "conflict"}
    assert blocked
    with pytest.raises(PlanCancelled):
        window.session.refresh_plan(cancel=lambda: True)
    assert {i.id for i in window.session.items if i.status.value == "conflict"} == blocked


def test_count_key_follows_stale_and_offline_origins(window: MainWindow, monkeypatch) -> None:
    base = window._count_key()
    window.session.stale_origins.add("/some/shortcut")
    stale = window._count_key()
    assert stale != base
    window.session.stale_origins.discard("/some/shortcut")
    assert window._count_key() == base
    monkeypatch.setattr(window, "_offline_origins", lambda: {"/some/volume"})
    assert window._count_key() != base
    # The cached count is not reused across that change: it is recomputed on the new key.
    window._apply_count()
    assert window._count_cache is not None and window._count_cache[1] == window._count_key()
