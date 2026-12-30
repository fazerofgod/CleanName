"""Lot D/F/B8: "Date Added" column (data, cache backfill, folder rows, sort, state), cache prune,
home isolation, and Apply leaving stale shortcuts alone."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest
from PySide6.QtCore import QModelIndex, Qt

from cleanname.core.analysis_cache import (
    AnalysisCache, CacheRow, _layout, config_fingerprint, item_from_data, item_to_data)
from cleanname.core.config import Settings, app_support_dir
from cleanname.core.models import NO_DATE, MediaItem, Mode, valid_added
from cleanname.core.scanner import added_time_ns, birthtime_ns, scan
from cleanname.core.session import Session
from cleanname.ui.main_window import MainWindow
from cleanname.ui.table_model import (
    COL_ADDED, DEFAULT_VISIBLE_COLUMNS, FILE_COLUMNS, HEADERS, SortRole, FileTreeModel)
from helpers import wait_worker

pytestmark = pytest.mark.usefixtures("tick_all")

NS = 1_000_000_000


def _lib(root: Path) -> Path:
    for rel in ("Dune.2021.2160p.BluRay-GRP/Dune.2021.2160p.BluRay-GRP.mkv",
                "The Matrix (1999)/The Matrix (1999).mkv"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(b"x")
    return root


# -- D1: scanner ----------------------------------------------------------------------------------
def test_scanner_records_the_creation_date_of_files_only(tmp_path: Path) -> None:
    lib = _lib(tmp_path / "lib")
    result = scan([lib], Settings(), Mode.PLEX)
    files = [i for i in result.items if not i.is_dir]
    assert files and all(i.added is not None for i in files)
    # the listing's birth date is exact; Python's float st_birthtime is off by up to ~100 ns
    assert all(abs(i.added - birthtime_ns(os.lstat(i.source))) < 1000 for i in files)
    assert all(i.added is None for i in result.items if i.is_dir)
    top = scan([lib / "The Matrix (1999)" / "The Matrix (1999).mkv"], Settings(), Mode.PLEX).items[0]
    assert top.added is not None


# -- D2: caches stay valid, backfill ------------------------------------------------------------
def test_added_is_not_part_of_the_cache_layout() -> None:
    assert "added" not in _layout()
    assert config_fingerprint(Settings())  # stable string, no rescan forced


def _cached_without_dates(tmp_path: Path) -> tuple[Path, str]:
    lib = _lib(tmp_path / "lib")
    first = Session(Settings(bookmarks=[str(lib)]))
    first.verify()
    first.save_analysis_cache([str(lib)])
    with sqlite3.connect(first.analysis_cache.path) as conn:  # an old cache: no "added" in the items
        for rel, data in conn.execute("SELECT relpath, data FROM entries WHERE data IS NOT NULL").fetchall():
            d = json.loads(data)
            d.pop("added", None)
            conn.execute("UPDATE entries SET data=? WHERE relpath=?", (json.dumps(d), rel))
    return lib, str(lib)


def test_backfill_reads_missing_dates_and_resaves_the_cache(tmp_path: Path) -> None:
    lib, origin = _cached_without_dates(tmp_path)
    session = Session(Settings(bookmarks=[origin]))
    assert session.load_cached([origin]) == [origin]  # layout unchanged: the cache is still valid
    assert origin in session.added_missing
    assert all(i.added is None for i in session.items)
    assert session.backfill_added([origin]) == [origin]
    files = [i for i in session.items if not i.is_dir]
    assert files and all(i.added == added_time_ns(i.source, os.lstat(i.source)) for i in files)
    assert origin not in session.added_missing
    again = Session(Settings(bookmarks=[origin]))
    again.load_cached([origin])
    assert origin not in again.added_missing and all(i.added for i in again.items if not i.is_dir)


def test_backfill_skips_origins_not_known_reachable(tmp_path: Path) -> None:
    lib, origin = _cached_without_dates(tmp_path)
    session = Session(Settings(bookmarks=[origin]))
    session.load_cached([origin])
    session.is_origin_available = lambda _o: False
    assert session.backfill_added([origin]) == []
    assert all(i.added is None for i in session.items) and origin in session.added_missing


# -- D3: folder rows ------------------------------------------------------------------------------
def test_folder_rows_carry_the_newest_date_below(tmp_path: Path) -> None:
    lib = _lib(tmp_path / "lib")
    session = Session(Settings(bookmarks=[str(lib)]))
    session.verify()
    files = [i for i in session.items if not i.is_dir]
    for n, item in enumerate(files):
        item.added = (n + 1) * 1000 * NS
    rows = session.nest_in_folders(session.tree())
    groups = [r for r in rows if r.group is not None]
    assert groups
    expected = {r.item.source.name: max(f.added for f in files if r.item.source in f.source.parents)
                for r in groups}
    assert {r.item.source.name: r.group.added for r in groups} == expected


# -- D4: model ------------------------------------------------------------------------------------
@pytest.fixture
def window(qtbot, tmp_path: Path) -> MainWindow:
    lib = _lib(tmp_path / "lib")
    win = MainWindow(Settings(), state_path=tmp_path / "ui.json")
    qtbot.addWidget(win)
    win.add_shortcuts([lib])
    with wait_worker(qtbot, win.worker.verify_finished):
        win.verify()
    qtbot.waitUntil(lambda: not win.is_busy, timeout=30000)
    return win


def _walk(model, parent=QModelIndex()):
    for r in range(model.rowCount(parent)):
        index = model.index(r, 0, parent)
        yield index
        yield from _walk(model, index)


def test_column_is_last_with_header_tooltip_and_sort_value(window: MainWindow) -> None:
    model: FileTreeModel = window.model
    col = FILE_COLUMNS.index(COL_ADDED)
    assert col == len(FILE_COLUMNS) - 1 and HEADERS[COL_ADDED] == "Date Added"
    assert model.headerData(col, Qt.Orientation.Horizontal) == "Date Added"
    files = [i for i in _walk(model) if model.node_item(i) is not None]
    assert files
    idx = model.index(files[0].row(), col, files[0].parent())
    item = model.node_item(files[0])
    assert idx.data(SortRole) == item.added > 0
    assert idx.data(Qt.ItemDataRole.DisplayRole)
    assert "Date added to this folder" in idx.data(Qt.ItemDataRole.ToolTipRole)
    assert not idx.data(Qt.ItemDataRole.CheckStateRole)  # no check box
    item.added = None
    assert idx.data(SortRole) == -1 and idx.data(Qt.ItemDataRole.DisplayRole) is None
    groups = [i for i in _walk(model) if model.group_id(i) is not None]
    assert groups
    g = model.index(groups[0].row(), col, groups[0].parent())
    assert g.data(SortRole) >= -1


def test_refresh_added_recomputes_folder_rows(window: MainWindow) -> None:
    model: FileTreeModel = window.model
    col = FILE_COLUMNS.index(COL_ADDED)
    for item in window.session.items:
        if not item.is_dir:
            item.added = 5 * NS
    model.refresh_added()
    groups = [i for i in _walk(model) if model.group_id(i) is not None]
    assert groups and all(model.index(g.row(), col, g.parent()).data(SortRole) == 5 * NS for g in groups)


# -- garbage creation dates (NAS placeholders) never reach Qt -------------------------------------
# Seen on the user's NAS: an unset creation date (near 1904) read by macOS as an unsigned 64-bit value.
# Given to Qt it overflowed qint64, and Shiboken left the OverflowError pending, so it resurfaced in
# later index()/data() calls (what looked like an infinite recursion).
GARBAGE_S = 18446744071626707157.0
GARBAGE_NS = 18446744071626707157085323264


class _Stat:
    def __init__(self, **values) -> None:
        self.__dict__.update(values)


@pytest.mark.parametrize("seconds", [GARBAGE_S, -2082844459.0, 0.0, float("inf"), float("nan")])
def test_birthtime_ns_turns_placeholders_into_no_date(seconds: float) -> None:
    assert birthtime_ns(_Stat(st_birthtime=seconds)) == NO_DATE


def test_birthtime_ns_keeps_real_dates_and_none_without_birthtime() -> None:
    assert abs(birthtime_ns(_Stat(st_birthtime=1763502600.25)) - 1763502600 * NS) < NS
    assert birthtime_ns(_Stat(st_birthtime_ns=GARBAGE_NS)) == NO_DATE
    assert birthtime_ns(_Stat()) is None
    assert valid_added(GARBAGE_NS) is None and valid_added(NO_DATE) is None and valid_added(True) is None


def test_cache_load_turns_a_saved_garbage_date_into_no_date(tmp_path: Path) -> None:
    item = MediaItem(source=tmp_path / "a.mkv", added=GARBAGE_NS)
    assert item_from_data(item_to_data(item, tmp_path), tmp_path).added == NO_DATE


def test_folder_date_ignores_garbage_dates(tmp_path: Path) -> None:
    lib = _lib(tmp_path / "lib")
    session = Session(Settings(bookmarks=[str(lib)]))
    session.verify()
    for item in session.items:
        if not item.is_dir:
            item.added = GARBAGE_NS
    groups = [r for r in session.nest_in_folders(session.tree()) if r.group is not None]
    assert groups and all(r.group.added is None for r in groups)


def test_garbage_dates_never_reach_qt(window: MainWindow) -> None:
    model: FileTreeModel = window.model
    col = FILE_COLUMNS.index(COL_ADDED)
    files = [i for i in window.session.items if not i.is_dir]
    files[0].added = GARBAGE_NS
    model.refresh_added()  # folder aggregates + dataChanged: the proxy sorts again on SortRole
    window.proxy.sort(col, Qt.SortOrder.DescendingOrder)
    window.tree.viewport().repaint()  # drawRow -> data() on every visible row
    values = [window.proxy.index(i.row(), col, i.parent()).data(SortRole) for i in _walk(window.proxy)]
    assert values and all(-1 <= v < 2**63 for v in values)
    shown = next(i for i in _walk(model) if model.node_item(i) is files[0])
    idx = model.index(shown.row(), col, shown.parent())
    assert idx.data(SortRole) == -1
    assert idx.data(Qt.ItemDataRole.DisplayRole) is None
    assert idx.data(Qt.ItemDataRole.ToolTipRole) is None
    assert window.proxy.rowCount() > 0  # a failed conversion would leave an OverflowError pending here


# -- D5: default sort and persistence ------------------------------------------------------------
def test_files_view_sorts_newest_first_by_default_at_every_level(window: MainWindow) -> None:
    header = window.tree.header()
    assert header.sortIndicatorSection() == FILE_COLUMNS.index(COL_ADDED)
    assert header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
    assert window.folder_view.header().sortIndicatorSection() == -1  # Folders view unchanged
    files = [i for i in window.session.items if not i.is_dir]
    for n, item in enumerate(files):
        item.added = (n + 1) * NS
    window.model.refresh_added()
    top = [window.proxy.index(r, 0).data(SortRole) for r in range(window.proxy.rowCount())]
    col = FILE_COLUMNS.index(COL_ADDED)
    values = [window.proxy.index(r, col).data(SortRole) for r in range(window.proxy.rowCount())]
    assert top and values == sorted(values, reverse=True)


def test_sort_choice_is_saved_and_restored(qtbot, window: MainWindow, tmp_path: Path) -> None:
    window.tree.sortByColumn(0, Qt.SortOrder.AscendingOrder)
    window.close()
    saved = json.loads((tmp_path / "ui.json").read_text())
    assert saved["sort"] == ["original", "asc"] and saved["columns_known"] == FILE_COLUMNS
    again = MainWindow(Settings(), state_path=tmp_path / "ui.json")
    qtbot.addWidget(again)
    assert again.tree.header().sortIndicatorSection() == 0
    assert again.tree.header().sortIndicatorOrder() == Qt.SortOrder.AscendingOrder


def test_bad_saved_sort_falls_back_to_the_default(qtbot, tmp_path: Path) -> None:
    (tmp_path / "ui.json").write_text(json.dumps({"sort": ["nope", "up"]}))
    win = MainWindow(Settings(), state_path=tmp_path / "ui.json")
    qtbot.addWidget(win)
    assert win.tree.header().sortIndicatorSection() == FILE_COLUMNS.index(COL_ADDED)


# -- D6: visibility for existing users ------------------------------------------------------------
def _visible(qtbot, tmp_path: Path, state: dict) -> list[str]:
    (tmp_path / "ui.json").write_text(json.dumps(state))
    win = MainWindow(Settings(), state_path=tmp_path / "ui.json")
    qtbot.addWidget(win)
    return win._visible_columns


def test_new_column_gets_its_default_for_old_states(qtbot, tmp_path: Path) -> None:
    assert COL_ADDED in DEFAULT_VISIBLE_COLUMNS
    keys = _visible(qtbot, tmp_path, {"columns_visible": ["original", "transformed", "content"]})
    assert keys == ["original", "transformed", "content", COL_ADDED]  # old keys still hidden


def test_a_known_column_left_hidden_stays_hidden(qtbot, tmp_path: Path) -> None:
    keys = _visible(qtbot, tmp_path, {"columns_visible": ["original", "transformed"],
                                      "columns_known": list(FILE_COLUMNS)})
    assert keys == ["original", "transformed"]


# -- F2: prune ---------------------------------------------------------------------------------------
def test_prune_keeps_only_the_exact_keys(tmp_path: Path) -> None:
    cache = AnalysisCache(tmp_path / "c.sqlite")
    for key in ("/keep", "/keep/sub", "/gone"):
        cache.save(key, "fp", [CacheRow("a", False, 1, 2, "{}")])
    assert cache.prune(["/keep"]) == 2
    assert cache.has("/keep", "fp") and not cache.has("/keep/sub", "fp") and not cache.has("/gone", "fp")
    assert cache.load("/keep/sub", "fp", allow_stale=True) is None
    assert cache.prune(["/keep"]) == 0


# -- F1: home isolation ------------------------------------------------------------------------------
def test_home_stays_isolated_after_monkeypatch_undo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: tests calling ``monkeypatch.undo()`` used to drop the CLEANNAME_HOME of the autouse
    fixture, so what ran after it wrote into the real ~/Library/Application Support/CleanName."""
    monkeypatch.undo()
    assert tmp_path in app_support_dir().parents
    assert tmp_path in AnalysisCache().path.parents
    assert tmp_path in Session(Settings()).analysis_cache.path.parents


# -- B8: stale shortcuts are left alone by Apply ------------------------------------------------------
def test_apply_leaves_items_of_stale_shortcuts_alone(qtbot, window: MainWindow) -> None:
    origin = window.session.bookmarks[0]
    window.session.refresh_plan()
    window._count_cache = window._accepted_cache = None
    keep = window._item_filter()
    assert any(window._online_filter()(i) for i in window.session.items)
    window.session.stale_origins.add(origin)
    assert not any(window._online_filter()(i) for i in window.session.items)
    assert any(keep(i) for i in window.session.items)
    assert window._stale_count() > 0
    assert "wait for their shortcut to be refreshed" in window._apply_tooltip(0)
    window.session.stale_origins.clear()
    assert window._stale_count() == 0
    assert "refreshed" not in window._apply_tooltip(0)


def test_launch_prunes_the_cache_to_the_current_shortcuts(qtbot, tmp_path: Path) -> None:
    keep, gone = _lib(tmp_path / "keep"), _lib(tmp_path / "gone")
    seed = Session(Settings(bookmarks=[str(keep), str(gone)]))
    seed.verify()
    seed.save_analysis_cache([str(keep), str(gone)])
    win = MainWindow(Settings(bookmarks=[str(keep)]), state_path=tmp_path / "ui.json")
    qtbot.addWidget(win)
    qtbot.waitUntil(lambda: not win.session.has_cache(str(gone), allow_stale=True), timeout=10000)
    assert win.session.has_cache(str(keep), allow_stale=True)
