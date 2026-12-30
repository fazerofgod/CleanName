"""Tests of the files tree model, the folders model and the filter proxies."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QModelIndex, Qt

from cleanname.core.config import Settings
from cleanname.core.models import FileRole, ItemStatus, MediaItem
from cleanname.core.session import Session
from cleanname.ui.table_model import (
    CONTENT_CHOICES,
    CONTENT_LABELS,
    COL_CONTENT,
    FILE_COLUMNS,
    COL_ORIGINAL,
    COL_TRANSFORMED,
    ContentKeyRole,
    EditableTypeRole,
    FileTreeModel,
    FolderTableModel,
    ItemFilterProxy,
    ItemRole,
    confidence_label,
    content_label,
)
from helpers import BB, MATRIX, build_plex_tree


@pytest.fixture
def session(tmp_path: Path, qapp) -> Session:
    dl = build_plex_tree(tmp_path)
    s = Session(Settings(), settings_file=tmp_path / "settings.json")
    result = s.verify([dl])
    assert result.added
    s.refresh_plan()
    return s


def _find(model: FileTreeModel, name: str) -> QModelIndex:
    def walk(parent: QModelIndex):
        for row in range(model.rowCount(parent)):
            index = model.index(row, 0, parent)
            yield index
            yield from walk(index)

    return next(i for i in walk(QModelIndex())
                if model.node_item(i) is not None and model.node_item(i).source.name == name)


def _col(model: FileTreeModel, index: QModelIndex, key: str) -> QModelIndex:
    return model.index(index.row(), model.column_of(key), index.parent())


def test_columns_have_no_include_column_and_expose_content_type(session: Session) -> None:
    model = FileTreeModel(session)
    assert model.columns() == ["original", "transformed", "content", "status", "confidence", "warnings", "added"]
    assert "include" not in FILE_COLUMNS
    assert [model.headerData(c, Qt.Orientation.Horizontal) for c in range(3)] == [
        "Original name", "Transformed name", "Content type"]
    index = model.index(0, 0)  # the selection check box lives on the first column only
    assert model.data(index, Qt.ItemDataRole.CheckStateRole) is not None
    assert model.flags(index) & Qt.ItemFlag.ItemIsUserCheckable
    assert model.data(model.index(0, 1), Qt.ItemDataRole.CheckStateRole) is None
    assert not model.flags(model.index(0, 1)) & Qt.ItemFlag.ItemIsUserCheckable


def test_tree_parents_children_and_sample_is_a_child(session: Session) -> None:
    model = FileTreeModel(session)
    # folder rows (node_item is None) hold the files that really are in the folder
    folders = {model.data(model.index(r, 0)): model.index(r, 0) for r in range(model.rowCount())
               if model.node_item(model.index(r, 0)) is None}
    assert MATRIX in folders
    movie = _find(model, f"{MATRIX}.mkv")
    assert model.parent(movie) == folders[MATRIX]
    kids = {model.node_item(model.index(r, 0, movie)).source.name for r in range(model.rowCount(movie))}
    assert kids == {f"{MATRIX}.nfo", "Gag Reel.mkv"}  # only linked files of the same folder
    for name, folder in (("English.srt", "Subs"), ("Visual.Effects.mkv", "Featurettes"),
                         ("the.matrix.1999.sample.mkv", "Sample")):
        row = _find(model, name)
        assert model.data(model.parent(row)) == folder and model.data(model.parent(model.parent(row))) == MATRIX
    child = model.index(0, 0, movie)
    assert model.parent(child) == movie and model.rowCount(child) == 0
    episode = _find(model, "Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.mkv")
    assert model.rowCount(episode) == 1  # the .fr.srt
    assert model.data(movie, ItemRole) is model.node_item(movie)


def test_content_type_column_labels_and_editability(session: Session) -> None:
    model = FileTreeModel(session)
    movie = _find(model, f"{MATRIX}.mkv")
    assert model.data(_col(model, movie, COL_CONTENT)) == "Movie"
    assert model.data(_col(model, movie, COL_CONTENT), ContentKeyRole) == "movie"
    assert model.data(_col(model, movie, COL_CONTENT), EditableTypeRole) is True
    assert model.flags(_col(model, movie, COL_CONTENT)) & Qt.ItemFlag.ItemIsEditable
    sub = _find(model, "English.srt")
    assert model.data(_col(model, sub, COL_CONTENT)) == "Subtitle (en)"
    assert model.data(_col(model, sub, COL_CONTENT), EditableTypeRole) is False
    assert not model.flags(_col(model, sub, COL_CONTENT)) & Qt.ItemFlag.ItemIsEditable
    assert model.data(_col(model, _find(model, f"{MATRIX}.nfo"), COL_CONTENT)) == "Metadata"
    assert [label for _k, label in CONTENT_CHOICES] == [
        "Movie", "Episode", "Movie version", "Personal / Home video", "Special", "Trailer",
        "Behind The Scenes", "Deleted Scene", "Featurette",
        "Interview", "Scene", "Short", "Other", "Ignore"]
    assert len(CONTENT_LABELS) == 14
    assert content_label(MediaItem(source=Path("/x/a.png"), role=FileRole.IMAGE)) == "Image"


def test_set_content_type_through_setdata_recomputes_the_name(session: Session, qtbot) -> None:
    model = FileTreeModel(session)
    reel = _find(model, "Gag Reel.mkv")
    assert model.data(_col(model, reel, COL_TRANSFORMED)) == "Gag Reel-other.mkv"
    pending = session.pending_count
    assert model.setData(_col(model, reel, COL_CONTENT), "behindthescenes", Qt.ItemDataRole.EditRole)
    item = model.node_item(reel)
    assert model.data(_col(model, reel, COL_TRANSFORMED)) == "Gag Reel-behindthescenes.mkv"
    assert model.data(_col(model, reel, COL_CONTENT)) == "Behind The Scenes"
    assert item.target_path.name == "Gag Reel-behindthescenes.mkv"
    assert session.pending_count == pending  # plan recomputed
    assert not model.setData(_col(model, reel, COL_CONTENT), "behindthescenes")  # no change
    assert not model.setData(_col(model, _find(model, "English.srt"), COL_CONTENT), "movie")


def test_ignore_removes_the_target_and_restructures_later(session: Session, qtbot) -> None:
    model = FileTreeModel(session)
    reel = _find(model, "Gag Reel.mkv")
    assert model.setData(_col(model, reel, COL_CONTENT), "ignore")
    item = model.node_item(reel)
    assert item.status is ItemStatus.EXCLUDED and item.target_path is None
    with qtbot.waitSignal(model.modelReset, timeout=2000):  # structure change: deferred rebuild
        pass
    reel = _find(model, "Gag Reel.mkv")  # no longer nested under the movie: a row of the folder
    assert model.data(model.parent(reel)) == MATRIX


def test_manual_transformed_name(session: Session, qtbot) -> None:
    model = FileTreeModel(session)
    movie = _find(model, f"{MATRIX}.mkv")
    edited = []
    model.edited.connect(lambda: edited.append(1))
    assert model.setData(_col(model, movie, COL_TRANSFORMED), "Neo Cut.mkv")
    assert model.data(_col(model, movie, COL_TRANSFORMED)) == "Neo Cut.mkv" and edited
    sub = _find(model, "English.srt")
    assert model.data(_col(model, sub, COL_TRANSFORMED)).startswith("Neo Cut")
    assert model.data(_col(model, movie, COL_ORIGINAL)) == f"{MATRIX}.mkv"
    tip = model.data(_col(model, movie, COL_ORIGINAL), Qt.ItemDataRole.ToolTipRole)
    assert "Source:" in tip and "Target:" in tip and "Neo Cut.mkv" in tip


def test_not_editable_when_disabled(session: Session) -> None:
    model = FileTreeModel(session)
    model.set_editable(False)
    movie = _find(model, f"{MATRIX}.mkv")
    assert not model.flags(_col(model, movie, COL_TRANSFORMED)) & Qt.ItemFlag.ItemIsEditable
    assert not model.setData(_col(model, movie, COL_TRANSFORMED), "X.mkv")


def test_problem_roots_are_the_groups_to_open(session: Session) -> None:
    model = FileTreeModel(session)
    names = {i.source.name for i in model.problem_roots()}
    assert f"{MATRIX}.mkv" in names  # "Gag Reel-other" needs review
    assert "Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.mkv" not in names


def test_remove_items_drops_the_whole_group(session: Session) -> None:
    model = FileTreeModel(session)
    movie = model.node_item(_find(model, f"{MATRIX}.mkv"))
    model.remove_items([movie])
    assert all(MATRIX not in str(i.source) for i in session.items if not i.is_dir)
    assert all(MATRIX not in str(op.source) for op in session.plan.operations)


def test_filter_proxy_text_type_status(session: Session) -> None:
    model = FileTreeModel(session)
    proxy = ItemFilterProxy()
    proxy.setSourceModel(model)
    total = proxy.rowCount()
    proxy.set_text_filter("visual")  # a child matches: its parent stays
    assert proxy.rowCount() == 1
    parent = proxy.index(0, 0)
    assert proxy.rowCount(parent) == 1
    proxy.set_text_filter(MATRIX.lower())  # the parent matches: everything below stays
    assert proxy.rowCount(proxy.index(0, 0)) == 4  # the movie, Subs, Featurettes, Sample
    proxy.set_text_filter("")
    proxy.set_status_filter("review")
    assert 0 < proxy.rowCount() < total
    proxy.set_status_filter("all")
    proxy.set_type_filter("episodes")
    assert proxy.rowCount() >= 1
    for r in range(proxy.rowCount()):
        source = proxy.mapToSource(proxy.index(r, 0))
        item = model.node_item(source)  # None: a virtual show group (kept for the episodes below it)
        assert item is None or item.media_type.value == "episode" or proxy.rowCount(proxy.index(r, 0)) > 0


def test_folder_rows_including_virtual(session: Session) -> None:
    model = FolderTableModel(session)
    assert model.columns() == ["original", "transformed"]
    rows = {model.row_at(r).path.name: r for r in range(model.rowCount())}
    real = rows[BB]
    assert model.data(model.index(real, 0)) == BB
    assert model.data(model.index(real, 1)) == "Breaking Bad/Breaking Bad - Saison 2"
    assert model.flags(model.index(real, 1)) & Qt.ItemFlag.ItemIsEditable
    virtual = [r for r in range(model.rowCount()) if model.row_at(r).virtual]
    assert virtual
    for r in virtual:
        assert model.data(model.index(r, 0)) == "—"
        assert not model.flags(model.index(r, 1)) & Qt.ItemFlag.ItemIsEditable
    tip = model.data(model.index(real, 1), Qt.ItemDataRole.ToolTipRole)
    assert "Source:" in tip and "Target:" in tip


def test_folder_rename_through_setdata(session: Session, qtbot) -> None:
    model = FolderTableModel(session)
    real = next(r for r in range(model.rowCount()) if model.row_at(r).path.name == BB)
    assert model.setData(model.index(real, 1), "Breaking Bad/S2")
    folder = next(i for i in session.items if i.is_dir and i.source.name == BB)
    assert folder.target_path == folder.source.parent / "Breaking Bad" / "S2"
    qtbot.waitUntil(lambda: any(model.transformed_text(model.row_at(r)) == "Breaking Bad/S2"
                                for r in range(model.rowCount())), timeout=2000)


def test_confidence_label() -> None:
    assert [confidence_label(v) for v in (0.9, 0.7, 0.1)] == ["High", "Medium", "Low"]


def test_parent_rows_are_medium_and_tooltip_lists_problems(session: Session) -> None:
    from PySide6.QtGui import QFont

    from cleanname.ui.table_model import LinkedCountRole, linked_summary, problem_lines

    model = FileTreeModel(session)
    movie = _find(model, f"{MATRIX}.mkv")
    name = _col(model, movie, "original")
    assert model.data(name, Qt.ItemDataRole.BackgroundRole) is None  # must not look selected
    assert model.data(name, Qt.ItemDataRole.FontRole).weight() == QFont.Weight.Medium
    assert model.data(name, LinkedCountRole) == 2
    assert "extra" in linked_summary(movie.internalPointer())
    child = _find(model, "English.srt")
    assert model.data(_col(model, child, "original"), Qt.ItemDataRole.BackgroundRole) is None
    item = model.node_item(child)
    item.errors, item.warnings = ["bad thing"], ["odd thing"]
    item.status = ItemStatus.CONFLICT
    lines = problem_lines(item)
    assert lines[:2] == ["Conflict", "• bad thing"] and "→ Refresh" in lines[2] and lines[3:] == ["• odd thing"]
    for key in ("original", "status", "warnings"):
        tip = model.data(_col(model, child, key), Qt.ItemDataRole.ToolTipRole)
        assert tip.startswith("Conflict\n• bad thing") and "Source:" in tip and "Target:" in tip


def test_filter_with_linked_files_keeps_parents_and_children(session: Session) -> None:
    model = FileTreeModel(session)
    proxy = ItemFilterProxy()
    proxy.setSourceModel(model)
    total = proxy.rowCount()
    proxy.set_type_filter("linked")
    assert 0 < proxy.rowCount() < total
    shown: list[str] = []

    def walk(parent: QModelIndex) -> None:
        for r in range(proxy.rowCount(parent)):
            index = proxy.index(r, 0, parent)
            shown.append(proxy.data(index))
            walk(index)

    walk(QModelIndex())
    assert f"{MATRIX}.mkv" in shown and "Gag Reel.mkv" in shown  # a parent and its linked file
    assert "English.srt" not in shown  # alone in its Subs folder: not a linked row


def test_review_and_conflict_tooltips_start_with_a_reason(tmp_path: Path) -> None:
    from cleanname.core.models import ItemStatus, MediaItem
    from cleanname.ui.table_model import COL_TRANSFORMED, FileTreeModel

    def item(status, **kw) -> MediaItem:
        src = tmp_path / "a.mkv"
        return MediaItem(source=src, status=status, proposed_name="B.mkv", target_path=tmp_path / "B.mkv", **kw)

    for it, expected in [
        (item(ItemStatus.REVIEW, confidence=0.42), "• Low confidence: 42 %"),
        (item(ItemStatus.REVIEW, confidence=0.9), "• "),
        (item(ItemStatus.REVIEW, confidence=0.9, warnings=["Year missing"]), "• Year missing"),
        (item(ItemStatus.CONFLICT), "• Conflict"),
    ]:
        tip = FileTreeModel._tooltip(it, COL_TRANSFORMED)
        assert tip and tip.startswith(expected), tip
