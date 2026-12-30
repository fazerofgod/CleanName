"""Progressive listing: the list fills while a shortcut is scanned and analysed (streamed rows)."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QModelIndex, Qt

from cleanname.core.config import Settings
from cleanname.core.models import ItemStatus, MediaItem
from cleanname.core.progressive import pending_items, plan_chunks
from cleanname.core.session import RowNode, Session, count_files, is_pending_batch
from cleanname.ui.main_window import MainWindow

pytestmark = pytest.mark.usefixtures("tick_all")

MOVIES = 27


def _build(root: Path) -> Path:
    """~600 files over 30 top-level folders: 27 movies and one show spread over 3 sibling folders."""
    lib = root / "lib"
    for n in range(MOVIES):
        folder = lib / f"Movie.Title.{n:02d}.{2000 + n}.1080p.BluRay.x264-GRP"
        folder.mkdir(parents=True)
        stem = f"Movie.Title.{n:02d}.{2000 + n}.1080p.BluRay.x264-GRP"
        for name in (f"{stem}.mkv", f"{stem}.nfo", f"{stem}.en.srt"):
            (folder / name).write_bytes(b"x")
        for k in range(17):
            (folder / f"extra-{k:02d}.txt").write_bytes(b"x")
    for season in (1, 2, 3):
        folder = lib / f"Show.Name.S{season:02d}.1080p.WEB-DL-GRP"
        folder.mkdir(parents=True)
        for ep in range(1, 9):
            stem = f"Show.Name.S{season:02d}E{ep:02d}.1080p.WEB-DL-GRP"
            (folder / f"{stem}.mkv").write_bytes(b"x")
            (folder / f"{stem}.en.srt").write_bytes(b"x")
    return lib


def _slow_scandir(monkeypatch, lib: Path, delay: float = 0.04) -> None:
    real = os.scandir

    def slow(path="."):
        if str(path).startswith(str(lib)):
            time.sleep(delay)
        return real(path)

    monkeypatch.setattr(os, "scandir", slow)


def _state(session: Session) -> dict:
    by_id = {i.id: i for i in session.items}
    rows = {}
    for i in session.items:
        rows[str(i.source)] = (
            i.is_dir, i.role, i.media_type, i.status, str(i.target_path), i.proposed_name, i.included,
            i.group_id, i.origin, tuple(i.warnings), tuple(i.errors), i.confidence, i.ignored,
            str(by_id[i.parent_id].source) if i.parent_id else None,
            tuple(sorted(str(by_id[x].source) for x in i.linked_ids)))
    ops = sorted((op.op_type.value, str(op.source), str(op.target)) for op in session.plan.operations)
    return {"order": [str(i.source) for i in session.items], "rows": rows, "ops": ops,
            "pending": session.pending_count}


def _baseline(lib: Path) -> Session:
    """Today's non-progressive verify (no streaming callbacks), plan included, like the worker does."""
    session = Session(Settings(bookmarks=[str(lib)]))
    session.verify()
    session.refresh_plan(use_scan_listing=True)
    return session


class _Spy:
    """Records, from the worker thread, what the streaming emitted and when."""

    def __init__(self, win: MainWindow) -> None:
        self.partials: list[tuple[float, int, bool]] = []  # (time, rows, pending rows?)
        self.finished_after: int | None = None
        self.finished_at = 0.0
        self.items_at_first: int | None = None
        win.worker.partial_rows.connect(self._partial)
        win.worker.finished.connect(self._finished)
        self.win = win

    def _partial(self, _origin, rows) -> None:
        if not self.partials:
            self.items_at_first = len(self.win.session.items)
        self.partials.append((time.monotonic(), count_files(rows), is_pending_batch(rows)))

    def _finished(self, _cancelled) -> None:
        self.finished_after = len(self.partials)
        self.finished_at = time.monotonic()


def _window(qtbot, tmp_path: Path, lib: Path) -> MainWindow:
    win = MainWindow(Settings(bookmarks=[str(lib)]), state_path=tmp_path / "ui.json",
                     shortcut_state_file=tmp_path / "sc.json")
    qtbot.addWidget(win)
    win.show()
    return win


def _stream_window(qtbot, tmp_path: Path, monkeypatch):
    lib = _build(tmp_path)
    _slow_scandir(monkeypatch, lib)
    win = _window(qtbot, tmp_path, lib)
    spy = _Spy(win)
    resets: list[int] = []
    sizes: list[int] = []
    win.model.modelAboutToBeReset.connect(lambda: resets.append(win.model.node_count))
    real = win.model.apply_partial

    def watched(rows):
        out = real(rows)
        sizes.append(win.model.node_count)
        return out

    monkeypatch.setattr(win.model, "apply_partial", watched)
    return lib, win, spy, resets, sizes


def test_streams_rows_then_ends_identical_to_the_plain_verify(qtbot, tmp_path: Path, monkeypatch) -> None:
    lib, win, spy, resets, sizes = _stream_window(qtbot, tmp_path, monkeypatch)
    apply_seen: list[tuple[bool, str]] = []
    win.model.rowsInserted.connect(lambda *_: apply_seen.append((win.apply_button.isEnabled(), win.apply_button.toolTip())))
    win.shortcuts.select_path(str(lib))
    qtbot.waitUntil(lambda: not win.is_busy and str(lib) in win.session.loaded_origins, timeout=60000)

    assert spy.finished_after is not None and spy.finished_after >= 3  # several signals before `finished`
    assert spy.items_at_first == 0  # the first one came while the session was still empty
    assert spy.partials[0][2] is True  # "Analyzing…" rows first
    assert any(not pending for _t, _n, pending in spy.partials)  # then analysed chunks
    assert spy.finished_at - spy.partials[0][0] > 0.3  # the first rows came long before the end
    assert sum(n for _t, n, pending in spy.partials if pending) == sum(
        1 for i in win.session.items if not i.is_dir)

    # the list grew without any reset while streaming (the only reset is the one of the end)
    assert sizes == sorted(sizes) and sizes[-1] > 0
    assert len(resets) <= 1
    if resets:
        assert resets[0] >= sizes[-1]  # it happened after everything was streamed (final swap)

    # Apply stays off while rows stream, and works at the end
    assert apply_seen and all(enabled is False for enabled, _tip in apply_seen)
    assert any(tip == "Analysis in progress" for _e, tip in apply_seen)
    qtbot.waitUntil(lambda: not win._plan_stale and win.apply_button.isEnabled(), timeout=30000)
    assert win._streaming is False

    monkeypatch.undo()  # the plain verify (a later run would find the cache the first one wrote)
    assert _state(win.session) == _state(_baseline(lib))
    ids = {win.model.node_item(win.model.index(r, 0)).id for r in range(win.model.rowCount())
           if win.model.node_item(win.model.index(r, 0)) is not None}
    assert ids <= {i.id for i in win.session.items}  # no snapshot left: rows are the session's items


def test_cancel_midway_rolls_the_streamed_rows_back(qtbot, tmp_path: Path, monkeypatch) -> None:
    lib, win, spy, _resets, _sizes = _stream_window(qtbot, tmp_path, monkeypatch)
    win.shortcuts.select_path(str(lib))
    qtbot.waitUntil(lambda: len(spy.partials) >= 1, timeout=30000)
    qtbot.waitUntil(lambda: win.model.node_count > 0, timeout=30000)
    win.worker.cancel()
    qtbot.waitUntil(lambda: not win.is_busy, timeout=60000)

    assert win._streaming is False and win._streamed is False and not win._partials
    session_rows = sum(1 for i in win.session.items if not i.is_dir)
    assert not win.session.items  # nothing half-added: a cancelled shortcut is not listed
    assert win.model.node_count == session_rows == 0
    assert str(lib) not in win.session.loaded_origins
    assert win.apply_button.isEnabled() is False


def test_chunks_keep_a_show_together_and_movies_apart(tmp_path: Path) -> None:
    lib = _build(tmp_path)
    session = Session(Settings(bookmarks=[str(lib)]))
    from cleanname.core.models import Mode
    from cleanname.core.scanner import scan

    items = scan([lib], session.settings, Mode.PLEX, allow_exceed_limit=True,
                 folder_behavior="contents").items
    chunks = plan_chunks(items, [lib], session.settings, session._context().parser)
    assert len(chunks) == MOVIES + 1  # one chunk per movie folder, one for the whole show
    show = next(c for c in chunks if any("Show.Name.S01" in i.source.name for i in c))
    assert {i.source.parent.name.split(".S0")[1][0] for i in show if i.source.suffix == ".mkv"} == {"1", "2", "3"}
    assert sum(len(c) for c in chunks) == len(items)


def test_stream_analysis_leaves_the_items_untouched(tmp_path: Path) -> None:
    lib = _build(tmp_path)
    session = Session(Settings(bookmarks=[str(lib)]))
    from cleanname.core.models import Mode
    from cleanname.core.scanner import scan

    items = scan([lib], session.settings, Mode.PLEX, allow_exceed_limit=True,
                 folder_behavior="contents").items
    before = [(i.status, i.target_path, i.group_id, i.role) for i in items]
    seen: list[tuple[list[RowNode], bool]] = []
    assert session.stream_analysis(items, [lib], origin=str(lib),
                                   on_partial=lambda _o, rows, flush: seen.append((rows, flush)))
    assert [(i.status, i.target_path, i.group_id, i.role) for i in items] == before
    assert seen[-1] == ([], True)
    originals = {id(i) for i in items}
    assert all(id(n.item) not in originals for rows, _f in seen for n in rows)  # snapshots, not the items


def _fake_rows(n: int, status: ItemStatus) -> list[RowNode]:
    rows = []
    for k in range(n):
        item = MediaItem(source=Path(f"/tmp/fake/folder-{k // 10}/file-{k:04d}.mkv"), id=f"fake-{k}",
                         origin="/tmp/fake", status=status)
        rows.append(RowNode(item))
    return rows


def test_applying_500_streamed_rows_is_fast_and_keeps_the_view(qtbot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, tmp_path)
    win._set_busy(True)
    win.model.set_editable(False)
    resets: list[int] = []
    win.model.modelAboutToBeReset.connect(lambda: resets.append(1))
    first = _fake_rows(500, ItemStatus.ANALYZING)
    t0 = time.perf_counter()
    win.model.apply_partial(first)
    inserted = time.perf_counter() - t0
    assert inserted < 0.05, inserted
    assert win.model.rowCount() == 500 and not resets
    win.model.set_editable(True)  # even then an "Analyzing…" row has no check box
    assert all(not win.model.flags(win.model.index(r, 0)) & Qt.ItemFlag.ItemIsUserCheckable for r in range(5))
    win.model.set_editable(False)

    win.proxy.set_source_filter(None)  # the fake rows belong to no shortcut: show them all
    assert win.proxy.rowCount() == 500  # the filter accepts the streamed rows
    win.tree.setCurrentIndex(win.proxy.index(3, 0))
    win.tree.selectionModel().select(win.proxy.index(3, 0), win.tree.selectionModel().SelectionFlag.Select)
    done = _fake_rows(500, ItemStatus.READY)
    t0 = time.perf_counter()
    win.model.apply_partial(done)
    swapped = time.perf_counter() - t0
    assert swapped < 0.05, swapped
    assert win.model.rowCount() == 500 and not resets
    assert win.model.node_item(win.model.index(0, 0)).status is ItemStatus.READY
    assert win.tree.selectionModel().selectedRows()  # selection survived the in-place update
    # never downgraded by a late "Analyzing…" batch
    win.model.apply_partial(_fake_rows(500, ItemStatus.ANALYZING))
    assert win.model.node_item(win.model.index(0, 0)).status is ItemStatus.READY
    assert win.model.index(0, 0, QModelIndex()).isValid()


def test_streamed_group_rows_join_and_children_replace_pending_rows(qtbot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, tmp_path)
    win._set_busy(True)
    base = Path("/tmp/fake/Show")
    pend = [RowNode(MediaItem(source=base / f"e{k}.mkv", id=f"e{k}", status=ItemStatus.ANALYZING))
            for k in range(4)]
    win.model.apply_partial(pend)

    def group(ids: list[int]) -> RowNode:
        from cleanname.core.session import GroupInfo
        stand = MediaItem(source=base, id="group:folder:/tmp/fake/Show", is_dir=True)
        return RowNode(stand, [RowNode(MediaItem(source=base / f"e{k}.mkv", id=f"e{k}", status=ItemStatus.READY))
                               for k in ids], GroupInfo("folder", len(ids)))

    assert win.model.apply_partial([group([0, 1])]) is True
    assert win.model.new_group_ids == ["group:folder:/tmp/fake/Show"]
    assert win.model.node_count == 2 + 1 + 2  # e2, e3 pending, group, e0, e1 inside it
    win.model.apply_partial([group([2, 3])])  # same folder: joins the existing group row
    assert win.model.new_group_ids == []  # nothing new to open
    assert win.model.rowCount() == 1 and win.model.rowCount(win.model.index(0, 0)) == 4
    assert win.model.node_count == 5


def test_footer_texts(qtbot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, tmp_path)
    win._on_progress(1240, 0, "Scanning")
    assert win.progress_label.text() == "Scanning… 1,240 files"
    win._on_progress(340, 2100, "Analyzing")
    assert win.progress_label.text() == "Analyzing 340 / 2,100…"


def test_pending_items_are_private_copies() -> None:
    src = MediaItem(source=Path("/x/a.mkv"))
    snap = pending_items([src, MediaItem(source=Path("/x/d"), is_dir=True)], "/x")
    assert len(snap) == 1 and snap[0] is not src and snap[0].status is ItemStatus.ANALYZING
    assert snap[0].warnings is not src.warnings
    assert src.status is not ItemStatus.ANALYZING


def test_nothing_streamed_for_tiny_scans(qtbot, tmp_path: Path) -> None:
    lib = tmp_path / "lib"
    (lib / "Dune.2021.2160p.BluRay-GRP").mkdir(parents=True)
    (lib / "Dune.2021.2160p.BluRay-GRP" / "Dune.2021.2160p.BluRay-GRP.mkv").write_bytes(b"x")
    win = _window(qtbot, tmp_path, lib)
    spy = _Spy(win)
    win.shortcuts.select_path(str(lib))
    qtbot.waitUntil(lambda: not win.is_busy and str(lib) in win.session.loaded_origins, timeout=30000)
    assert spy.partials == []
