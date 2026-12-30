"""Persistent user edits (names, content types, unchecked, Ignore) and the Ignore mechanism."""

from __future__ import annotations

from pathlib import Path

from cleanname.core.history import HistoryStore
from cleanname.core.session import Session
from cleanname.core.user_edits import SavedEdit, UserEditsStore
from test_inplace import BB, MATRIX, build, item_of, make_session, verified


def _fresh(tmp_path: Path, dl: Path) -> Session:
    """A new Session (a new launch) on the same settings and the same persistence files."""
    session = make_session(tmp_path, dl)
    session.verify()
    return session


def test_store_roundtrip_remap_purge(tmp_path: Path) -> None:
    store = UserEditsStore(tmp_path / "e.json", delay=0.05)
    store.update(tmp_path / "a" / "x.mkv", SavedEdit(name="X", checked=True))
    store.update(tmp_path / "gone.mkv", SavedEdit(content="ignore"))
    store.flush()
    again = UserEditsStore(tmp_path / "e.json")
    assert again.get(tmp_path / "a" / "x.mkv").name == "X"
    assert not again.get(tmp_path / "a" / "x.mkv").checked  # nothing is checked at launch
    again.remap([(tmp_path / "a", tmp_path / "b")])
    assert again.get(tmp_path / "b" / "x.mkv") is not None and again.get(tmp_path / "a" / "x.mkv") is None
    assert again.purge_under(tmp_path) == 2  # nothing of it exists on disk
    store.update(tmp_path / "gone.mkv", SavedEdit())  # empty edit: removed
    assert store.get(tmp_path / "gone.mkv") is None


def test_edits_persist_between_launches(tmp_path: Path) -> None:
    dl = build(tmp_path / "root")
    session = verified(tmp_path, dl)
    bloopers = item_of(session, dl / MATRIX / "Bloopers.mkv")
    session.set_content_type(bloopers.id, "behindthescenes")
    dune = next(i for i in session.items if i.source.name.startswith("Dune"))
    session.set_user_name(dune.id, "My Dune (2024).mkv")
    session.set_checked([item_of(session, dl / MATRIX / f"{MATRIX}.mkv")], True)
    session.edits_store.flush()
    other = _fresh(tmp_path, dl)
    assert item_of(other, dl / MATRIX / "Bloopers.mkv").content_override == "behindthescenes"
    assert item_of(other, dl / MATRIX / "Bloopers.mkv").target_path.name == "Bloopers-behindthescenes.mkv"
    assert next(i for i in other.items if i.source.name.startswith("Dune")).final_name == "My Dune (2024).mkv"
    assert not other.user_edits.checked  # a check is not kept between launches


def test_edits_follow_apply_and_undo_and_are_purged(tmp_path: Path) -> None:
    dl = build(tmp_path / "root")
    session = verified(tmp_path, dl)
    house = next(i for i in session.items if i.source.name.startswith("House"))
    old = house.source
    session.set_user_name(house.id, "House Custom.mkv")
    history = HistoryStore(tmp_path / "history")
    report = session.apply(history)
    assert not (dl / old.name).exists()
    store = session.edits_store
    assert store.get(dl / "House Custom.mkv") is not None or store.get(old) is None
    session.undo_last(history)
    assert store.get(old) is not None  # followed the undo back to the original path
    old.unlink()
    session.verify()
    assert store.get(old) is None  # purged: the file is gone
    assert report is not None


def test_ignore_removes_from_plan_and_persists(tmp_path: Path) -> None:
    dl = build(tmp_path / "root")
    session = verified(tmp_path, dl)
    session.refresh_plan()
    before = session.pending_count
    dune = next(i for i in session.items if i.source.name.startswith("Dune"))
    assert dune.target_path is not None
    session.set_ignored([dune.id], True)
    session.refresh_plan()
    assert dune.ignored and dune.target_path is None
    assert session.pending_count == before - 1
    assert session.origin_counts(str(dl))[0] < len({i.group_id for i in session.items if i.origin})
    session.edits_store.flush()
    other = _fresh(tmp_path, dl)
    again = next(i for i in other.items if i.source.name.startswith("Dune"))
    assert again.ignored and again.target_path is None
    other.set_ignored([again.id], False)  # Stop Ignoring
    assert not again.ignored and again.target_path is not None


def test_ignoring_a_folder_ignores_its_children(tmp_path: Path) -> None:
    dl = build(tmp_path / "root")
    session = verified(tmp_path, dl)
    folder = item_of(session, dl / BB)
    kids = [i for i in session.items if folder.source in i.source.parents]
    assert kids
    session.set_ignored([folder.id], True)
    assert folder.ignored and all(k.ignored and k.target_path is None for k in kids)
    session.refresh_plan()
    assert not any(op.source == folder.source or folder.source in op.source.parents
                   for op in session.plan.operations)


def test_ignored_row_presentation_and_filter(tmp_path: Path) -> None:
    from PySide6.QtCore import Qt

    from cleanname.ui.table_model import (
        COL_ORIGINAL, COL_STATUS, IGNORED_TOOLTIP, STATUS_FILTERS, FileTreeModel, ItemFilterProxy)

    dl = build(tmp_path / "root")
    session = verified(tmp_path, dl)
    dune = next(i for i in session.items if i.source.name.startswith("Dune"))
    session.set_ignored([dune.id], True)
    model = FileTreeModel(session)
    model.reset()
    index = model.index_of(dune, model.column_of(COL_ORIGINAL))
    assert model.data(index, Qt.ItemDataRole.ToolTipRole) == IGNORED_TOOLTIP
    assert model.data(index.siblingAtColumn(model.column_of(COL_STATUS))) == "Ignored"
    assert model.data(index, Qt.ItemDataRole.FontRole).strikeOut()
    assert ("Ignored", "ignored") in STATUS_FILTERS
    proxy = ItemFilterProxy()
    proxy.setSourceModel(model)
    proxy.set_status_filter("ignored")
    names = {proxy.index(r, 0).data() for r in range(proxy.rowCount())}
    assert names == {dune.source.name}
