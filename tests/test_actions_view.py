"""Actions view: typed actions (core), pending-actions banner and navigation (UI)."""

from __future__ import annotations

from pathlib import Path

import pytest

from cleanname.core.models import ItemStatus, MediaItem, MediaType, Mode, OperationPlan
from cleanname.core.structural import (
    ALL_SHORTCUTS,
    NOT_STRUCTURAL,
    ActionCategory,
    actions_by_origin,
    alert_actions,
    structural_changes,
)
from cleanname.ui.actions_view import ActionsView
from cleanname.ui.main_window import VIEW_ACTIONS, VIEW_FILES, VIEW_SIZES, VIEWS, MainWindow
from cleanname.ui.structural_banner import pending_text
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
    assert [a.category for a in by["/s"]].count(ActionCategory.REVIEW) == 1  # to review: listed, not an error
    assert len(by["/s"]) == 3 and len(by[ALL_SHORTCUTS]) == 3 and len(by[None]) == 1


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
    tabs = [view.tabs.tabText(i) for i in range(view.tabs.count())]
    assert tabs == ["Errors (1)", "Collections (0)", "Moves into folders (1)"] and view.action_count() == 2
    assert view.category() is ActionCategory.ALERTS and "Fix" in view.banner.label.text()
    view.show_category(ActionCategory.MOVES)
    assert view.tree.topLevelItemCount() == 1 and view.tree.topLevelItem(0).text(0) == "Dune (1)"
    leaf = view.tree.topLevelItem(0).child(0)
    view.tree.setCurrentItem(leaf)
    with qtbot.waitSignal(view.reveal_requested) as reveal:
        view.finder_button.click()
    with qtbot.waitSignal(view.select_requested) as select:
        view.select_button.click()
    assert reveal.args == [Path("/a/x.mkv")] and select.args == [["i1"]]
    with qtbot.waitSignal(view.fix_requested) as one:  # one by one: the Fix cell of the row
        view.tree.itemClicked.emit(leaf, 2)
    assert leaf.text(2) == "Fix" and one.args == [[acts[0]], False]
    with qtbot.waitSignal(view.fix_requested) as every:
        view.fix_all_button.click()
    assert every.args == [[acts[0]], True]
    view.set_grouping(False)
    view.show_category(ActionCategory.COLLECTIONS)
    with qtbot.waitSignal(view.collections_requested):
        view.fix_all_button.click()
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
    moves = lambda slot: [a for a in win.session.actions_by_origin[slot] if a.category not in NOT_STRUCTURAL]  # noqa: E731
    n = len(moves(str(lib)))
    assert n > 0 and win.change_banners.count == n and win.change_banners.isVisibleTo(win)
    assert win.change_banners.label.text() == pending_text(n)
    win.set_view(VIEW_SIZES)
    assert not win.change_banners.isVisibleTo(win)
    win.set_view(VIEW_FILES)
    assert win.change_banners.isVisibleTo(win)
    win.set_view(VIEW_ACTIONS)
    assert not win.change_banners.isVisibleTo(win)
    assert win.actions_view.action_count() == len(win.session.actions_by_origin[str(lib)]) > n
    win.set_view(VIEW_FILES)
    win.shortcuts.select_path(None)  # All shortcuts: same count here (a single shortcut)
    qtbot.waitUntil(lambda: win.change_banners.count == len(moves(ALL_SHORTCUTS)))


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


# -- fixing from the page ------------------------------------------------------------------------
def _files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def saga(tmp_path: Path) -> Path:
    root = tmp_path / "films"
    for name in ("Shrek.2001.1080p.BluRay-GRP", "Shrek.2.2004.1080p.BluRay-GRP", "Heat.1995.1080p.BluRay-GRP"):
        (root / name).mkdir(parents=True)
        (root / name / f"{name}.mkv").write_bytes(b"x")
        (root / name / f"{name}.en.srt").write_bytes(b"s")
    return root


def test_collection_button_proposes_then_groups_and_undo_restores(qtbot, tmp_path: Path, saga: Path, monkeypatch) -> None:
    win = _loaded(qtbot, tmp_path, saga)
    win.show()
    before = _files(saga)
    win.header.collection_button.click()
    view = win.actions_view
    assert win._view == VIEW_ACTIONS and view.category() is ActionCategory.COLLECTIONS
    assert [view.tree.topLevelItem(i).text(0) for i in range(view.tree.topLevelItemCount())] == ["Shrek Collection (2)"]
    assert _files(saga) == before  # only proposed
    asked: list[str] = []
    monkeypatch.setattr(win, "_ask", lambda _t, text, _c="": bool(asked.append(text)))
    view.fix_all_button.click()
    assert asked and _files(saga) == before  # refused: nothing moves
    monkeypatch.setattr(win, "_ask", lambda *_a: True)
    view.fix_all_button.click()
    qtbot.waitUntil(lambda: not win.is_busy and not win._plan_stale and _files(saga) != before, timeout=30000)
    after = _files(saga)
    assert sum(f.startswith("Shrek Collection/") for f in after) == 4 and len(after) == 6  # with their subtitles
    assert "Heat.1995.1080p.BluRay-GRP/Heat.1995.1080p.BluRay-GRP.mkv" in after  # not part of it
    win.undo_last()
    qtbot.waitUntil(lambda: not win.is_busy and _files(saga) == before, timeout=30000)


def test_fix_one_row_runs_only_that_file(qtbot, tmp_path: Path, saga: Path) -> None:
    win = _loaded(qtbot, tmp_path, saga)
    win.show()
    before = _files(saga)
    checked = next(i for i in win.session.items if i.source.name == "Shrek.2001.1080p.BluRay-GRP.mkv")
    win.session.set_checked([checked], True)  # checked in the list, but not what Fix is about
    win.set_view(VIEW_ACTIONS)
    view = win.actions_view
    view.show_category(ActionCategory.RENAMES)
    rows = [view.tree.topLevelItem(i).child(j) for i in range(view.tree.topLevelItemCount())
            for j in range(view.tree.topLevelItem(i).childCount())]
    row = next(r for r in rows if r.text(0).startswith("Heat.1995") and ".mkv" in r.text(0))
    view.tree.itemClicked.emit(row, 2)
    qtbot.waitUntil(lambda: not win.is_busy and _files(saga) != before, timeout=30000)
    changed = _files(saga) - before
    assert changed and all(f.startswith("Heat (1995)/") for f in changed) and len(changed) == 2
    assert win.session.is_checked(checked)  # the selection of the user is untouched


def test_turn_collections_on_from_the_page(qtbot, tmp_path: Path, saga: Path) -> None:
    win = _loaded(qtbot, tmp_path, saga)
    win.settings.collections.mode = "off"
    win.show()
    win.show_collections()
    assert win.actions_view.fix_all_button.text() == "Turn On"
    win.actions_view.fix_all_button.click()
    assert win.settings.collections.mode == "sequels"
    qtbot.waitUntil(lambda: not win.is_busy and not win._plan_stale, timeout=30000)
    assert win.actions_view.fix_all_button.text() == "Fix All"
