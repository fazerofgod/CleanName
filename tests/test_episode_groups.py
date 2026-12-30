"""Files list: rows follow the CURRENT folders (a folder row per directory); the transformed name
column tells where each file goes."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QModelIndex, Qt

from cleanname.core.config import Settings
from cleanname.core.history import HistoryStore
from cleanname.core.models import Mode
from cleanname.core.session import Session, file_rows, walk_rows
from cleanname.ui.table_model import (
    COL_TRANSFORMED,
    FileTreeModel,
    ItemFilterProxy,
    LinkedCountRole,
)

HE = "HE, OUA-OUA"
MIXED = [
    # a movie with extras sub-folders, a sample and subtitles
    "Movie.One.2001.1080p.BluRay-GRP/Movie.One.2001.1080p.BluRay-GRP.mkv",
    "Movie.One.2001.1080p.BluRay-GRP/Movie.One.2001.1080p.BluRay-GRP.nfo",
    "Movie.One.2001.1080p.BluRay-GRP/Subs/English.srt",
    "Movie.One.2001.1080p.BluRay-GRP/Featurettes/Making.Of.mkv",
    "Movie.One.2001.1080p.BluRay-GRP/Sample/movie.one.2001.sample.mkv",
    # a flat series folder with several seasons and subtitles
    *[f"{HE}/{HE} S01-0{n}.mkv" for n in (1, 2, 3)],
    f"{HE}/{HE} S02-01.mkv", f"{HE}/{HE} S01-01.fr.srt", f"{HE}/{HE} S02-01.fr.srt",
    # a season pack with a subtitle folder
    "Breaking.Bad.S02.1080p-GRP/Breaking.Bad.S02E03.1080p-GRP.mkv",
    "Breaking.Bad.S02.1080p-GRP/Breaking.Bad.S02E03.1080p-GRP.fr.srt",
    "Breaking.Bad.S02.1080p-GRP/Subs/Breaking.Bad.S02E04.1080p-GRP.en.srt",
    "Breaking.Bad.S02.1080p-GRP/Breaking.Bad.S02E04.1080p-GRP.mkv",
    # loose files at the root of the shortcut
    "Alpha.Show.S01E01.1080p.WEB-DL-GRP.mkv", "Alpha.Show.S01E01.1080p.WEB-DL-GRP.fr.srt",
]


def _make(tmp_path: Path, files: list[str]) -> tuple[Session, Path]:
    dl = tmp_path / "dl"
    dl.mkdir()
    for rel in files:
        p = dl / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"e")
    session = Session(Settings(), Mode.PLEX, settings_file=tmp_path / "settings.json")
    session.set_bookmarks([dl])
    session.verify()
    session.refresh_plan()
    return session, dl


@pytest.fixture
def mixed(tmp_path: Path, qapp) -> tuple[Session, Path]:
    return _make(tmp_path, MIXED)


def _check_structure(session: Session, base: Path) -> None:
    """Every row sits in the row of its real parent directory (or under a main video of that folder)."""
    nodes = session.tree()

    def check(row, parent_dir: Path, parent_file) -> None:
        if row.group is not None:
            assert row.item.source.parent == parent_dir, (row.item.source, parent_dir)
            assert parent_file is None  # a folder row never hangs under a file
            for child in row.children:
                check(child, row.item.source, None)
            return
        assert row.item.source.parent == parent_dir, (row.item.source, parent_dir)  # never crosses folders
        for child in row.children:
            check(child, parent_dir, row)

    for top in nodes:
        check(top, base, None)
    ids = [r.item.id for r in file_rows(nodes)]
    assert len(ids) == len(set(ids)) == len([i for i in session.items if not i.is_dir])
    assert all(r.group.files == len(file_rows(r.children)) for r in walk_rows(nodes) if r.group)


def test_every_row_sits_in_its_real_folder(mixed) -> None:
    session, dl = mixed
    _check_structure(session, dl)
    tops = {n.item.source.name for n in session.tree()}
    assert "Movie.One.2001.1080p.BluRay-GRP" in tops and HE in tops
    assert "Alpha.Show.S01E01.1080p.WEB-DL-GRP.mkv" in tops  # loose at the shortcut root: no folder
    folder = {n.item.source.name: n for n in walk_rows(session.tree()) if n.group}
    assert {"Subs", "Featurettes", "Sample"} <= set(folder)
    he = folder[HE]
    srt = [r for r in file_rows(he.children) if r.item.source.suffix == ".srt"]
    assert len(srt) == 2


def test_linked_files_nest_only_inside_their_folder(mixed) -> None:
    session, dl = mixed
    nodes = {n.item.source.name: n for n in walk_rows(session.tree())}
    s01 = nodes[f"{HE} S01-01.mkv"]
    assert [c.item.source.suffix for c in s01.children] == [".srt"]  # the subtitle next to it nests under it
    assert nodes["English.srt"].group is None  # the subtitle of Subs/ is a row of the Subs folder
    movie_row = nodes["Movie.One.2001.1080p.BluRay-GRP.mkv"]
    assert {c.item.source.name for c in movie_row.children} <= {"Movie.One.2001.1080p.BluRay-GRP.nfo"}


def test_transformed_name_shows_where_the_file_goes(mixed) -> None:
    session, dl = mixed
    model = FileTreeModel(session)
    wanted = f"{HE} - Saison 1/{HE} - S01E03.mkv"
    seen = {}
    stack = [QModelIndex()]
    while stack:
        parent = stack.pop()
        for r in range(model.rowCount(parent)):
            index = model.index(r, model.column_of(COL_TRANSFORMED), parent)
            item = model.node_item(model.index(r, 0, parent))
            if item is not None:
                seen[item.source.name] = model.data(index)
            stack.append(model.index(r, 0, parent))
    assert seen[f"{HE} S01-03.mkv"] == wanted
    assert seen[f"{HE} S02-01.mkv"] == f"{HE} - Saison 2/{HE} - S02E01.mkv"
    assert seen["Alpha.Show.S01E01.1080p.WEB-DL-GRP.mkv"] == (
        "Alpha Show/Alpha Show - Saison 1/Alpha Show - S01E01.mkv")


def test_virtual_target_groups_are_gone(mixed) -> None:
    session, dl = mixed
    names = {n.item.source for n in walk_rows(session.tree()) if n.group}
    assert all(p.exists() and p.is_dir() for p in names)  # only real, current folders
    assert not any("Saison" in p.name for p in names)


def test_apply_moves_loose_files_into_show_season_folders(tmp_path: Path, qapp) -> None:
    files = ["Alpha.Show.S01E01.1080p.WEB-DL-GRP.mkv", "Alpha.Show.S01E02.1080p.WEB-DL-GRP.mkv",
             "Beta.Show.S02E05.1080p.WEB-DL-GRP.mkv"]
    session, dl = _make(tmp_path, files)
    assert [n.group for n in session.tree()] == [None, None, None]  # all at the shortcut root
    session.apply(HistoryStore(tmp_path / "history"))
    names = {p.relative_to(dl).as_posix() for p in dl.rglob("*") if p.is_file()}
    assert names == {
        "Alpha Show/Alpha Show - Saison 1/Alpha Show - S01E01.mkv",
        "Alpha Show/Alpha Show - Saison 1/Alpha Show - S01E02.mkv",
        "Beta Show/Beta Show - Saison 2/Beta Show - S02E05.mkv"}


def test_the_drop_root_is_not_a_row_its_sub_folders_are(tmp_path: Path, qapp) -> None:
    dl = tmp_path / "dl"
    (dl / "Show.S01.1080p-GRP").mkdir(parents=True)
    (dl / "Show.S01.1080p-GRP" / "Show.S01E01.1080p-GRP.mkv").write_bytes(b"e")
    (dl / "Loose.Movie.2010.1080p-GRP.mkv").write_bytes(b"e")
    session = Session(Settings(), Mode.PLEX, settings_file=tmp_path / "settings.json")
    session.add_paths([dl])
    assert session.analyze()
    tops = session.tree()
    group = next(n for n in tops if n.group is not None)
    assert group.item.source == dl / "Show.S01.1080p-GRP"
    assert [c.item.source.name for c in group.children] == ["Show.S01E01.1080p-GRP.mkv"]
    assert any(n.group is None and n.item.source.name == "Loose.Movie.2010.1080p-GRP.mkv" for n in tops)
    _check_structure(session, dl)
    # a dropped file or a dropped release folder: its files are at the top of the list
    other = Session(Settings(), Mode.PLEX, settings_file=tmp_path / "s2.json")
    other.add_paths([dl / "Show.S01.1080p-GRP", dl / "Loose.Movie.2010.1080p-GRP.mkv"])
    assert other.analyze() and all(n.group is None for n in other.tree())


def test_group_rows_in_the_model(mixed) -> None:
    session, _dl = mixed
    model = FileTreeModel(session)
    tops = [model.index(r, 0) for r in range(model.rowCount())]
    folders = [i for i in tops if model.node_item(i) is None]
    he = next(i for i in folders if model.data(i) == HE)
    assert model.data(he, Qt.ItemDataRole.FontRole).weight() == 500  # medium
    assert model.data(he, Qt.ItemDataRole.DecorationRole) is not None  # folder icon
    assert model.data(he, LinkedCountRole) == 6
    assert model.flags(he) & Qt.ItemFlag.ItemIsUserCheckable
    assert not model.flags(model.index(he.row(), model.column_of(COL_TRANSFORMED))) & Qt.ItemFlag.ItemIsEditable
    assert model.data(he, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Unchecked  # the default
    assert model.setData(he, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
    assert model.data(he, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked
    assert model.setData(he, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
    videos = [model.node_item(model.index(r, 0, he)) for r in range(model.rowCount(he))
              if model.node_item(model.index(r, 0, he)) is not None]
    assert videos and all(not session.is_checked(v) for v in videos)
    assert model.data(he, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Unchecked
    assert model.counts()["total"] == len([i for i in session.items if not i.is_dir])


def _visible(proxy: ItemFilterProxy, parent: QModelIndex = QModelIndex()) -> list[tuple[str, str]]:  # noqa: B008
    """(row name, name of the folder row above it) for every visible row."""
    out = []
    for r in range(proxy.rowCount(parent)):
        index = proxy.index(r, 0, parent)
        out.append((proxy.data(index), proxy.data(parent) if parent.isValid() else ""))
        out.extend(_visible(proxy, index))
    return out


def test_filters_keep_children_inside_their_folder(mixed) -> None:
    session, dl = mixed
    model = FileTreeModel(session)
    proxy = ItemFilterProxy()
    proxy.setSourceModel(model)
    folder_of = {i.source.name: i.source.parent.name for i in session.items if not i.is_dir}
    proxy.set_text_filter("S02-01")
    shown = _visible(proxy)
    assert shown and any(name == f"{HE} S02-01.mkv" for name, _ in shown)
    for name, above in shown:
        if name in folder_of and folder_of[name] != dl.name:
            assert above == folder_of[name] or above in folder_of  # in its folder, or under its video
        assert above != dl.name
    assert not any(name == f"{HE} S01-02.mkv" for name, _ in shown)
    proxy.set_text_filter("")
    proxy.set_status_filter("ignored")
    assert proxy.rowCount() == 0  # no file accepted: no folder row left empty
    proxy.set_status_filter("all")
    proxy.set_type_filter("linked")
    shown = _visible(proxy)
    assert any(name == f"{HE} S01-01.mkv" for name, _ in shown)  # has a subtitle nested
    assert not any(name == f"{HE} S01-02.mkv" for name, _ in shown)  # nothing linked: not "linked"
    proxy.set_type_filter("all")
    proxy.set_source_filter("drops")
    assert proxy.rowCount() == 0  # everything comes from the shortcut
    proxy.set_source_filter("all")


def test_folder_rows_are_open_in_the_window_until_the_user_closes_them(tmp_path: Path, qtbot) -> None:
    from cleanname.ui.main_window import MainWindow
    from helpers import wait_worker

    dl = tmp_path / "dl"
    for rel in MIXED:
        p = dl / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"e")
    win = MainWindow(Settings())
    qtbot.addWidget(win)
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([dl])
    qtbot.waitUntil(lambda: not win.is_busy, timeout=30000)
    folders = [win.proxy.index(r, 0) for r in range(win.proxy.rowCount())
               if win.model.group_id(win.proxy.mapToSource(win.proxy.index(r, 0))) is not None]
    assert len(folders) == 3 and all(win.tree.isExpanded(f) for f in folders)
    win.tree.collapse(folders[0])
    key = win.model.group_id(win.proxy.mapToSource(folders[0]))
    assert key in win._collapsed_groups
    assert win.selected_items() == []  # a folder row is not an item
