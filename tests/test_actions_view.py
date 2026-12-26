"""Actions view: typed actions (core), pending-actions banner and navigation (UI)."""

from __future__ import annotations

from pathlib import Path

import pytest

from cleanname.core.models import ItemStatus, MediaItem, MediaType, Mode, OperationPlan, OpType
from cleanname.core.structural import (
    ALL_SHORTCUTS,
    ActionCategory,
    actions_by_origin,
    alert_actions,
    structural_changes,
)
from cleanname.ui.actions_view import ActionsView
from cleanname.ui.main_window import VIEW_ACTIONS, VIEW_FILES, VIEW_SIZES, VIEWS, MainWindow
from cleanname.ui.structural_banner import pending_text
from helpers import wait_worker
from test_source_navigation import HEAT, _select, _window, lib  # noqa: F401
from test_structural import R, op


def _cats(plan: OperationPlan) -> dict[ActionCategory, list]:
    out: dict[ActionCategory, list] = {}
    for change in structural_changes(plan):
        for action in change.items:
            out.setdefault(action.category, []).append(action)
    return out


# -- core ---------------------------------------------------------------------------------------
def test_categories_pack_move_merge_folder() -> None:
    plan = OperationPlan(Mode.PLEX, operations=[
        op("Breaking.Bad.S02.1080p-GRP", "Breaking Bad (2008)/Season 02"),
        op("Dune.mkv", "Dune (2024)/Dune (2024).mkv")],
        dirs_to_create=[R / "Breaking Bad (2008)"])
    cats = _cats(plan)
    (pack,) = cats[ActionCategory.SEASON_PACKS]
    assert pack.reveal == R / "Breaking.Bad.S02.1080p-GRP" and pack.item_ids == ["Breaking.Bad.S02.1080p-GRP"]
    (move,) = cats[ActionCategory.MOVES]
    assert move.reveal == R / "Dune.mkv" and move.item_ids == ["Dune.mkv"]
    (folder,) = cats[ActionCategory.FOLDERS]
    assert folder.reveal == R / "Breaking Bad (2008)"
    (merge,) = cats[ActionCategory.MERGES]
    assert merge.reveal == R / "Dune (2024)" and merge.text.startswith("merge into existing")


def test_categories_extras_and_subtitles() -> None:
    plan = OperationPlan(Mode.PLEX, operations=[
        op("Dune.en.srt", "Dune (2024)/Dune (2024).en.srt"),
        op("Dune (2024)/Trailers/t.mkv", "Dune (2024)/t-trailer.mkv", media_type=MediaType.EXTRA)])
    cats = _cats(plan)
    assert cats[ActionCategory.SUBTITLES][0].reveal == R / "Dune.en.srt"
    assert cats[ActionCategory.EXTRAS][0].reveal == R / "Dune (2024)/Trailers/t.mkv"


def test_alerts_from_conflicts_failures_and_apply_alerts_not_review(tmp_path: Path) -> None:
    conflict = MediaItem(tmp_path / "a.mkv", status=ItemStatus.CONFLICT, errors=["target exists"], origin="/s")
    failed = MediaItem(tmp_path / "b.mkv", status=ItemStatus.FAILED, origin="/s")
    review = MediaItem(tmp_path / "c.mkv", status=ItemStatus.REVIEW, origin="/s")
    flagged = MediaItem(tmp_path / "d.mkv", status=ItemStatus.READY, origin=None)
    alerts = alert_actions([conflict, failed, review, flagged], {str(flagged.source): (ItemStatus.CONFLICT, "gone")})
    assert [(a.text, a.reveal) for a in alerts] == [
        ("target exists", conflict.source), ("The operation failed", failed.source), ("gone", flagged.source)]
    assert all(a.category is ActionCategory.ALERTS for a in alerts)
    by = actions_by_origin(OperationPlan(Mode.PLEX), [conflict, failed, review, flagged],
                           {str(flagged.source): (ItemStatus.CONFLICT, "gone")})
    assert len(by["/s"]) == 2 and len(by[ALL_SHORTCUTS]) == 2 and len(by[None]) == 1


# -- view ---------------------------------------------------------------------------------------
def test_view_groups_by_category_and_signals(qtbot) -> None:
    from cleanname.core.structural import StructuralAction
    view = ActionsView()
    qtbot.addWidget(view)
    view.show()
    view.set_shortcuts(["/a/Movies", "/b/Series"])
    assert [view.filter_combo.itemText(i) for i in range(3)] == ["All shortcuts", "Movies", "Series"]
    view.set_actions([])
    assert view.empty_label.isVisibleTo(view)
    acts = [StructuralAction(ActionCategory.MOVES, "Dune", "move x", Path("/a/x.mkv"), ["i1"]),
            StructuralAction(ActionCategory.ALERTS, "d", "boom", Path("/a/y.mkv"), ["i2"])]
    view.set_actions(acts)
    assert view.tree.topLevelItem(0).text(0) == "Moves into folders (1)" and view.action_count() == 2
    leaf = view.tree.topLevelItem(0).child(0).child(0)
    view.tree.setCurrentItem(leaf)
    with qtbot.waitSignal(view.reveal_requested) as reveal:
        view.finder_button.click()
    with qtbot.waitSignal(view.select_requested) as select:
        view.select_button.click()
    assert reveal.args == [Path("/a/x.mkv")] and select.args == [["i1"]]
    with qtbot.assertNotEmitted(view.filter_changed):
        view.set_filter("/b/Series")
    assert view.filter_path() == "/b/Series"


@pytest.fixture
def loose(lib: Path) -> Path:  # noqa: F811
    """``lib`` plus a movie lying loose at the root: it must move into its own folder."""
    (lib / f"{HEAT}.mkv").write_bytes(b"x")
    return lib


# -- main window --------------------------------------------------------------------------------
def test_actions_view_is_the_fourth_view(qtbot, tmp_path: Path, lib: Path) -> None:  # noqa: F811
    win = _window(qtbot, tmp_path, [lib])
    assert VIEWS[3] == VIEW_ACTIONS and len(win.segmented.buttons) == 4
    win.view_actions[VIEW_ACTIONS].trigger()
    assert win._view == VIEW_ACTIONS and win.central.currentWidget() is win.actions_view
    assert win.segmented.current() == 3 and win.view_actions[VIEW_ACTIONS].shortcut().toString() == "Ctrl+4"
    win.segmented.buttons[0].click()
    assert win._view == VIEW_FILES
    win.segmented.buttons[3].click()
    assert win._view == VIEW_ACTIONS


def _loaded(qtbot, tmp_path: Path, lib: Path) -> MainWindow:
    win = _window(qtbot, tmp_path, [lib])
    _select(win, qtbot, lib)
    qtbot.waitUntil(lambda: not win._plan_stale and win.session.actions_by_origin is not None, timeout=30000)
    return win


def test_banner_counts_and_hides_on_pages(qtbot, tmp_path: Path, loose: Path) -> None:
    lib = loose
    win = _loaded(qtbot, tmp_path, lib)
    win.show()
    n = len(win.session.actions_by_origin[str(lib)])
    assert n > 0 and win.change_banners.count == n and win.change_banners.isVisibleTo(win)
    assert win.change_banners.label.text() == pending_text(n)
    win.set_view(VIEW_SIZES)
    assert not win.change_banners.isVisibleTo(win)
    win.set_view(VIEW_FILES)
    assert win.change_banners.isVisibleTo(win)
    win.set_view(VIEW_ACTIONS)
    assert not win.change_banners.isVisibleTo(win)
    assert win.actions_view.action_count() == n
    win.set_view(VIEW_FILES)
    win.shortcuts.select_path(None)  # All shortcuts: same count here (a single shortcut)
    qtbot.waitUntil(lambda: win.change_banners.count == len(win.session.actions_by_origin[ALL_SHORTCUTS]))


def test_review_opens_actions_with_filter_and_filter_selects_shortcut(qtbot, tmp_path: Path, loose: Path) -> None:
    lib = loose
    win = _loaded(qtbot, tmp_path, lib)
    win.show()
    win.change_banners.review_button.click()
    assert win._view == VIEW_ACTIONS and win.actions_view.filter_path() == str(lib)
    combo = win.actions_view.filter_combo
    combo.setCurrentIndex(0)
    combo.activated.emit(0)  # the user picks "All shortcuts"
    assert win._source == ("all", None) and win.actions_view.filter_path() is None
    assert win._view == VIEW_ACTIONS
    combo.setCurrentIndex(1)
    combo.activated.emit(1)
    assert win._source == ("shortcut", str(lib)) and win.shortcuts.selected_path() == str(lib)
    win.shortcuts.select_path(None)  # from the sidebar: the filter follows
    assert win.actions_view.filter_path() is None


def test_select_switches_to_files_and_reveal_uses_path(qtbot, tmp_path: Path, loose: Path, monkeypatch) -> None:
    lib = loose
    win = _loaded(qtbot, tmp_path, lib)
    win.set_view(VIEW_ACTIONS)
    action = next(a for a in win._pending_actions if a.item_ids)
    calls: list = []
    monkeypatch.setattr("cleanname.ui.main_window.QProcess.startDetached", lambda *a: calls.append(a))
    win.actions_view.reveal_requested.emit(action.reveal)
    assert calls and calls[0][1][0] == "-R" and calls[0][1][1] == str(action.reveal)
    win.actions_view.select_requested.emit(action.item_ids)
    assert win._view == VIEW_FILES and win.central.currentWidget() is win.views
    ids = {win.model.node_item(win.proxy.mapToSource(i)).id for i in win.tree.selectionModel().selectedRows()}
    assert set(action.item_ids) <= ids
