"""Files list: episodes are shown under virtual show / season rows, by their target folder."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QModelIndex, Qt

from cleanname.core.config import Settings
from cleanname.core.history import HistoryStore
from cleanname.core.models import Mode
from cleanname.core.session import Session, is_group_item
from cleanname.ui.table_model import (
    COL_ORIGINAL,
    COL_TRANSFORMED,
    GROUP_NEW_NOTE,
    FileTreeModel,
    ItemFilterProxy,
    LinkedCountRole,
)

FILES = [
    "Alpha.Show.S01E01.1080p.WEB-DL-GRP.mkv",
    "Alpha.Show.S01E02.1080p.WEB-DL-GRP.mkv",
    "Alpha.Show.S01E03.1080p.WEB-DL-GRP.mkv",
    "Beta.Show.S02E05.1080p.WEB-DL-GRP.mkv",
]


@pytest.fixture
def loose(tmp_path: Path, qapp) -> tuple[Session, Path]:
    """Four loose episodes of two shows in a flat download folder, dropped one by one."""
    dl = tmp_path / "dl"
    dl.mkdir()
    for name in FILES:
        (dl / name).write_bytes(b"e")
    session = Session(Settings(), Mode.PLEX, settings_file=tmp_path / "settings.json")
    session.add_paths([dl / n for n in FILES])
    assert session.analyze()
    session.refresh_plan()
    return session, dl


def _groups(session: Session):
    return [n for n in session.tree() if n.group is not None]


def test_loose_episodes_are_grouped_by_show_and_season(loose) -> None:
    session, dl = loose
    groups = _groups(session)
    assert len(groups) == 2 and all(g.group.kind == "show" for g in groups)
    assert sorted(g.group.episodes for g in groups) == [1, 3]
    assert sorted(g.item.source.name for g in groups) == ["Alpha Show", "Beta Show"]
    alpha = next(g for g in groups if g.group.episodes == 3)
    assert is_group_item(alpha.item) and all(is_group_item(g.item) for g in groups)
    (season,) = alpha.children
    assert season.group.kind == "season" and season.item.source.name == "Season 01"
    assert season.group.episodes == 3 and len(season.children) == 3
    assert season.item.source.parent == alpha.item.source
    assert alpha.group.will_create and season.group.will_create  # nothing exists yet
    assert not any(n.group is None for n in session.tree())  # no loose episode left at the root
    assert not any(is_group_item(i) for i in session.items)


def test_apply_moves_the_files_into_show_season_folders(loose) -> None:
    session, dl = loose
    session.apply(HistoryStore(dl.parent / "history"))
    names = {p.relative_to(dl).as_posix() for p in dl.rglob("*") if p.is_file()}
    assert names == {
        "Alpha Show/Season 01/Alpha Show - S01E01.mkv", "Alpha Show/Season 01/Alpha Show - S01E02.mkv",
        "Alpha Show/Season 01/Alpha Show - S01E03.mkv", "Beta Show/Season 02/Beta Show - S02E05.mkv"}


def test_group_rows_in_the_model(loose) -> None:
    session, _dl = loose
    model = FileTreeModel(session)
    top = [model.index(r, 0) for r in range(model.rowCount())]
    assert len(top) == 2 and all(model.node_item(i) is None for i in top)
    alpha = next(i for i in top if model.data(i, LinkedCountRole) == 3)
    assert model.data(alpha, Qt.ItemDataRole.FontRole).weight() == 700  # bold
    assert model.data(alpha, Qt.ItemDataRole.DecorationRole) is not None  # folder icon
    shown = model.data(model.index(alpha.row(), model.column_of(COL_TRANSFORMED)), Qt.ItemDataRole.DisplayRole)
    assert GROUP_NEW_NOTE in shown and model.data(alpha) == shown.split("  ·  ")[0]
    assert model.flags(alpha) & Qt.ItemFlag.ItemIsUserCheckable
    assert not model.flags(model.index(alpha.row(), model.column_of(COL_TRANSFORMED))) & Qt.ItemFlag.ItemIsEditable
    season = model.index(0, 0, alpha)
    assert model.data(season, LinkedCountRole) == 3 and model.rowCount(season) == 3
    episodes = [model.node_item(model.index(r, 0, season)) for r in range(3)]
    # the group box acts on every episode below it
    assert model.data(alpha, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked
    assert model.setData(alpha, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
    assert all(not session.is_checked(e) for e in episodes)
    assert model.data(alpha, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Unchecked
    beta = next(i for i in top if i != alpha)
    assert model.data(beta, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked  # untouched
    model.setData(season, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
    assert model.data(alpha, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked
    counts = model.counts()
    assert counts["total"] == 4  # the virtual rows are not items


def _visible(proxy: ItemFilterProxy, parent: QModelIndex = QModelIndex()) -> list[str]:
    out = []
    for r in range(proxy.rowCount(parent)):
        index = proxy.index(r, 0, parent)
        out.append(proxy.data(index))
        out.extend(_visible(proxy, index))
    return out


def test_filters_keep_a_group_while_a_child_is_accepted(loose) -> None:
    session, _dl = loose
    model = FileTreeModel(session)
    proxy = ItemFilterProxy()
    proxy.setSourceModel(model)
    assert proxy.rowCount() == 2
    proxy.set_status_filter("ignored")
    assert proxy.rowCount() == 0  # no child accepted: the groups disappear
    proxy.set_status_filter("all")
    proxy.set_text_filter("beta")
    assert proxy.rowCount() == 1
    assert any("Beta" in n for n in _visible(proxy))
    proxy.set_text_filter("S01E02")
    assert proxy.rowCount() == 1 and sum(1 for n in _visible(proxy) if n.endswith(".mkv")) == 1
    proxy.set_text_filter("")
    proxy.set_source_filter("drops")
    assert proxy.rowCount() == 2  # dropped files
    proxy.set_source_filter("all")
    assert proxy.rowCount() == 0


def test_groups_are_open_in_the_window_until_the_user_closes_them(tmp_path: Path, qtbot) -> None:
    from cleanname.ui.main_window import MainWindow
    from helpers import wait_worker

    dl = tmp_path / "dl"
    dl.mkdir()
    for name in FILES:
        (dl / name).write_bytes(b"e")
    win = MainWindow(Settings())
    qtbot.addWidget(win)
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([dl])
    qtbot.waitUntil(lambda: not win.is_busy, timeout=30000)
    shows = [win.proxy.index(r, 0) for r in range(win.proxy.rowCount())]
    assert len(shows) == 2
    for show in shows:
        assert win.tree.isExpanded(show) and win.tree.isExpanded(win.proxy.index(0, 0, show))
    win.tree.collapse(shows[0])
    key = win.model.group_id(win.proxy.mapToSource(shows[0]))
    assert key in win._collapsed_groups
    assert win.selected_items() == []  # a group row is not an item
