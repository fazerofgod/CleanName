"""Tests of ItemTableModel and ItemFilterProxy."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap

from cleanname.core.models import ItemStatus, Mode
from cleanname.core.session import Session
from cleanname.ui.table_model import (
    COL_CONFIDENCE,
    COL_DESTINATION,
    COL_INCLUDE,
    COL_LINKED,
    COL_ORIGINAL,
    COL_STATUS,
    COL_TRANSFORMED,
    COL_TYPE,
    COL_WARNINGS,
    ItemFilterProxy,
    ItemRole,
    ItemTableModel,
    confidence_label,
)
from helpers import REALISTIC_TREE, make_tree, realistic_settings

EP3 = "Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.mkv"


@pytest.fixture
def session(tmp_path: Path, qapp) -> Session:
    make_tree(tmp_path, REALISTIC_TREE)
    s = Session(realistic_settings(tmp_path), Mode.CLEAN)
    s.add_items(s.scan_paths([tmp_path / "downloads"]).items, [tmp_path / "downloads"])
    assert s.analyze()
    return s


def _row(model: ItemTableModel, name: str) -> int:
    return next(r for r in range(model.rowCount()) if model.item_at(r).source.name == name)


def _idx(model: ItemTableModel, row: int, key: str):
    return model.index(row, model.column_of(key))


def test_rows_are_primary_items(session: Session) -> None:
    model = ItemTableModel(session)
    assert model.rowCount() == len(session.primary_items())
    assert [model.item_at(r) for r in range(model.rowCount())] == session.primary_items()
    item = model.item_at(0)
    assert model.data(model.index(0, 0), ItemRole) is item


def test_display_roles_and_labels(session: Session) -> None:
    model = ItemTableModel(session)
    row = _row(model, EP3)
    item = model.item_at(row)
    assert model.data(_idx(model, row, COL_ORIGINAL)) == EP3
    assert model.data(_idx(model, row, COL_TRANSFORMED)) == item.final_name
    assert model.data(_idx(model, row, COL_TYPE)) == "Episode"
    assert model.data(_idx(model, row, COL_STATUS)) == "Ready"
    assert model.data(_idx(model, row, COL_LINKED)) == "+2"
    tip = model.data(_idx(model, row, COL_LINKED), Qt.ItemDataRole.ToolTipRole)
    assert all(s.source.name in tip for s in session.linked(item))
    assert str(item.source) in model.data(_idx(model, row, COL_ORIGINAL), Qt.ItemDataRole.ToolTipRole)
    assert model.data(_idx(model, row, COL_CONFIDENCE), Qt.ItemDataRole.ToolTipRole).endswith("%")
    assert isinstance(model.data(_idx(model, row, COL_STATUS), Qt.ItemDataRole.DecorationRole), QPixmap)
    assert model.headerData(model.column_of(COL_ORIGINAL), Qt.Orientation.Horizontal) == "Original name"
    assert model.headerData(model.column_of(COL_TRANSFORMED), Qt.Orientation.Horizontal) == "Transformed name"


def test_confidence_thresholds() -> None:
    assert [confidence_label(v) for v in (0.95, 0.8, 0.7, 0.6, 0.59)] == [
        "High", "High", "Medium", "Medium", "Low"]


def test_type_labels(session: Session) -> None:
    model = ItemTableModel(session)
    labels = {model.data(_idx(model, r, COL_TYPE)) for r in range(model.rowCount())}
    assert {"Movie", "Episode", "Sample"} <= labels
    assert any(label.startswith("Extra (") for label in labels)


def test_warnings_column_and_tooltip(session: Session) -> None:
    model = ItemTableModel(session)
    item = model.item_at(_row(model, EP3))
    item.warnings = ["w1"]
    item.errors = ["e1"]
    row = model.row_of(item)
    assert model.data(_idx(model, row, COL_WARNINGS)) == "2"
    tip = model.data(_idx(model, row, COL_WARNINGS), Qt.ItemDataRole.ToolTipRole)
    assert "w1" in tip and "e1" in tip


def test_edit_name_sets_user_name_and_refreshes_sidecars(session: Session) -> None:
    model = ItemTableModel(session)
    row = _row(model, EP3)
    item = model.item_at(row)
    changed_rows: list[int] = []
    model.dataChanged.connect(lambda tl, br, roles=None: changed_rows.append(tl.row()))
    index = _idx(model, row, COL_TRANSFORMED)
    assert model.flags(index) & Qt.ItemFlag.ItemIsEditable
    assert model.setData(index, "Custom Name.mkv", Qt.ItemDataRole.EditRole)
    assert item.user_name == "Custom Name.mkv"
    assert row in changed_rows
    assert all(s.proposed_name.startswith("Custom Name") for s in session.linked(item))
    assert model.data(index, Qt.ItemDataRole.EditRole) == "Custom Name.mkv"
    assert not model.setData(index, "Custom Name.mkv", Qt.ItemDataRole.EditRole)  # no change


def test_reset_user_name(session: Session) -> None:
    model = ItemTableModel(session)
    item = model.item_at(_row(model, EP3))
    proposed = item.final_name
    model.set_user_name(item, "Other.mkv")
    model.set_user_name(item, None)
    assert item.user_name is None and item.final_name == proposed


def test_include_checkbox(session: Session) -> None:
    model = ItemTableModel(session)
    row = _row(model, EP3)
    index = _idx(model, row, COL_INCLUDE)
    assert model.data(index, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked
    assert model.setData(index, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
    item = model.item_at(row)
    assert not item.included and item.status is ItemStatus.EXCLUDED
    assert model.data(index, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Unchecked
    assert model.data(_idx(model, row, COL_STATUS)) == "Excluded"
    font = model.data(_idx(model, row, COL_ORIGINAL), Qt.ItemDataRole.FontRole)
    assert font is not None and font.italic()
    assert model.data(_idx(model, row, COL_ORIGINAL), Qt.ItemDataRole.ForegroundRole) is not None
    model.setData(index, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
    assert item.included


def test_editing_disabled_while_busy(session: Session) -> None:
    model = ItemTableModel(session)
    model.set_editable(False)
    index = _idx(model, 0, COL_TRANSFORMED)
    assert not model.flags(index) & Qt.ItemFlag.ItemIsEditable
    assert not model.setData(index, "x.mkv", Qt.ItemDataRole.EditRole)
    assert not model.flags(_idx(model, 0, COL_INCLUDE)) & Qt.ItemFlag.ItemIsUserCheckable


def test_destination_column_only_in_organize(session: Session) -> None:
    model = ItemTableModel(session)
    assert model.column_of(COL_DESTINATION) == -1
    session.set_mode(Mode.ORGANIZE)
    assert session.analyze()
    model.reset()
    col = model.column_of(COL_DESTINATION)
    assert col != -1
    row = _row(model, EP3)
    assert "Breaking Bad" in model.data(model.index(row, col))
    session.set_mode(Mode.CLEAN)
    model.reset()
    assert model.column_of(COL_DESTINATION) == -1


def test_remove_items_and_reset(session: Session) -> None:
    model = ItemTableModel(session)
    before = model.rowCount()
    model.remove_items([model.item_at(0)])
    assert model.rowCount() == before - 1


def test_filters(session: Session) -> None:
    model = ItemTableModel(session)
    proxy = ItemFilterProxy()
    proxy.setSourceModel(model)
    total = proxy.rowCount()

    def names() -> set[str]:
        return {proxy.index(r, 0).data(ItemRole).source.name for r in range(proxy.rowCount())}

    proxy.set_text_filter("MATRIX")  # case-insensitive, original name
    assert names() and all("matrix" in n.casefold() for n in names())
    proxy.set_text_filter("")
    row = _row(model, EP3)
    model.set_user_name(model.item_at(row), "Zzz Unique.mkv")
    proxy.set_text_filter("zzz unique")  # transformed name
    assert names() == {EP3}
    proxy.set_text_filter("")
    assert proxy.rowCount() == total

    proxy.set_type_filter("episodes")
    assert names() and all(proxy.index(r, 0).data(ItemRole).media_type.value == "episode"
                           for r in range(proxy.rowCount()))
    proxy.set_type_filter("movies")
    assert all(proxy.index(r, 0).data(ItemRole).media_type.value == "movie"
               for r in range(proxy.rowCount()))
    proxy.set_type_filter("other")
    assert all(proxy.index(r, 0).data(ItemRole).media_type.value not in ("movie", "episode")
               for r in range(proxy.rowCount()))
    proxy.set_type_filter("all")

    model.set_included(model.item_at(row), False)
    proxy.set_status_filter("excluded")
    assert EP3 in names()
    proxy.set_status_filter("ready")
    assert EP3 not in names() and names()
    proxy.set_status_filter("all")
    assert proxy.rowCount() == total
