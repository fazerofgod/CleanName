"""The « Sizes » view: sunburst of the shortcut sizes, breadcrumb, list of the biggest items.

It follows the shortcut selected in the sidebar (None: « All », every shortcut is a part of the first
ring). Sizes come from the library index (``LibraryIndex.tree_sizes``); the SQLite read runs in a
worker thread and the last result of each shortcut is kept, so coming back is immediate.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QSlider, QStackedWidget, QVBoxLayout, QWidget

from cleanname.core.cleanup_view import human_size
from cleanname.core.library_index import IndexSummary, LibraryIndex, SizeNode
from cleanname.core.sunburst_layout import all_root
from cleanname.ui import style
from cleanname.ui.sunburst import BreadcrumbBar, SizeList, SizeRow, SunburstChart, percent_text
from cleanname.ui.widgets import ControlButton

log = logging.getLogger(__name__)

TREE_DEPTH = 64  # the whole tree is loaded once, zooming never queries the index

STATE_OK = "ok"
STATE_UNCHANGED = "unchanged"
STATE_UNINDEXED = "unindexed"
STATE_MISSING = "missing"
STATE_ERROR = "error"


@dataclass(slots=True)
class SizeResult:
    state: str
    summary: IndexSummary | None = None
    root: SizeNode | None = None
    error: str = ""


def _signature(summary: IndexSummary) -> tuple:
    """What identifies a scan (the date alone has a one-second resolution)."""
    return (summary.scanned_at, summary.entries, summary.total_size, summary.errors)


def _absolutize(root: SizeNode, base: str) -> None:
    """Make every ``relpath`` of the tree absolute (``base`` + relative path)."""
    todo = [root]
    while todo:
        node = todo.pop()
        node.relpath = base if not node.relpath else f"{base}/{node.relpath}"
        todo.extend(node.children)


class SizesWorker(QObject):
    """Reads the sizes of shortcuts from the index, on its own thread (see :class:`WorkerThread`)."""

    loaded = Signal(int, object)  # request id, {shortcut: SizeResult}
    _request = Signal(int, object, object)

    def __init__(self, index_provider: Callable[[], LibraryIndex], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._index_provider = index_provider
        self._stopped = threading.Event()
        self._latest = 0
        self._request.connect(self._run)

    def load(self, request_id: int, paths: list[str], known: dict[str, tuple]) -> None:
        self._latest = request_id
        self._request.emit(request_id, list(paths), dict(known))

    def cancel(self) -> None:
        self._stopped.set()

    @Slot(int, object, object)
    def _run(self, request_id: int, paths: list[str], known: dict[str, tuple]) -> None:
        results: dict[str, SizeResult] = {}
        index = self._index_provider()
        for path in paths:
            if self._stopped.is_set() or request_id != self._latest:
                return  # a newer request replaced this one
            results[path] = self._load_one(index, path, known.get(path))
        self.loaded.emit(request_id, results)

    @staticmethod
    def _load_one(index: LibraryIndex, path: str, known: tuple | None) -> SizeResult:
        try:
            if not Path(path).is_dir():
                return SizeResult(STATE_MISSING)
            summary = index.summary(path)
            if summary is None:
                return SizeResult(STATE_UNINDEXED)
            if known == _signature(summary):
                return SizeResult(STATE_UNCHANGED, summary)
            root = index.tree_sizes(path, depth=TREE_DEPTH)
            _absolutize(root, path)
            return SizeResult(STATE_OK, summary, root)
        except (sqlite3.Error, OSError) as exc:
            log.warning("Sizes of %s: %s", path, exc)
            return SizeResult(STATE_ERROR, error=f"{type(exc).__name__}: {exc}")


def indexed_text(summaries: list[IndexSummary]) -> str:
    """« Indexed Nov 19, 14:02 · 12,345 items · 1.2 TiB » (oldest scan date of the shown shortcuts)."""
    dates = [d for d in (s.scanned_datetime() for s in summaries) if d is not None]
    parts = []
    if dates:
        oldest = min(dates)
        stamp = f"{oldest:%b} {oldest.day}, "
        stamp += f"{oldest:%Y}, " if oldest.year != datetime.now().year else ""
        parts.append(f"Indexed {stamp}{oldest:%H:%M}")
    items = sum(s.entries for s in summaries)
    parts.append(f"{items:,} item{'' if items == 1 else 's'}")
    parts.append(human_size(sum(s.total_size for s in summaries)))
    return " · ".join(parts)


class SizesView(QWidget):
    """Header (indexing info, Rescan), breadcrumb, sunburst and list; or a short state message."""

    rescan_requested = Signal(list)  # shortcut paths to walk again
    reveal_requested = Signal(str)
    clean_requested = Signal(str)
    scale_changed = Signal(float)  # ring size 0.4 - 1.0 (saved by the window)

    PAGE_CONTENT = 0
    PAGE_MESSAGE = 1

    def set_scale(self, scale: float) -> None:
        """Ring size (0.4 - 1.0), rounded to steps of 5 %; moves the slider and the chart."""
        self.size_slider.setValue(int(round(min(1.0, max(0.4, float(scale))) * 20)) * 5)

    def _on_size_slider(self, value: int) -> None:
        self.chart.scale = value / 100
        self.scale_changed.emit(self.chart.scale)

    def __init__(self, index_provider: Callable[[], LibraryIndex],
                 bookmarks_provider: Callable[[], list[str]], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._index_provider = index_provider
        self._bookmarks_provider = bookmarks_provider
        self._target: str | None = None
        self._active = False
        self._dirty = True
        self._cache: dict[str, SizeResult] = {}
        self._pending: set[str] = set()
        self._request_id = 0
        self._shown_key: object = object()
        self._indexing = False
        self._clean_enabled = True
        self._worker: SizesWorker | None = None
        self._runner = None
        self.state = "empty"  # content | not_indexed | missing | error | loading | no_shortcuts

        self.info_label = QLabel("")
        self.indexing_label = QLabel("Indexing…")
        self.indexing_label.setVisible(False)
        self.rescan_button = ControlButton("Rescan")
        self.rescan_button.setToolTip("Walk the shortcut folders again")
        self.rescan_button.clicked.connect(lambda: self.rescan_requested.emit(self.shortcuts()))
        header = QHBoxLayout()
        header.setSpacing(10)
        header.addWidget(self.info_label)
        header.addWidget(self.indexing_label)
        header.addStretch(1)
        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setRange(40, 100)
        self.size_slider.setSingleStep(5)
        self.size_slider.setPageStep(5)
        self.size_slider.setValue(100)
        self.size_slider.setFixedWidth(90)
        self.size_slider.setToolTip("Size of the rings")
        header.addWidget(QLabel("Size"))
        header.addWidget(self.size_slider)
        header.addWidget(self.rescan_button)

        self.breadcrumb = BreadcrumbBar()
        self.chart = SunburstChart()
        self.size_slider.valueChanged.connect(self._on_size_slider)
        self.list = SizeList()
        left = QVBoxLayout()
        left.setSpacing(4)
        left.addWidget(self.breadcrumb)
        left.addWidget(self.chart, 1)
        content = QWidget()
        body = QHBoxLayout(content)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(16)
        body.addLayout(left, 1)
        body.addWidget(self.list)

        self.message_title = QLabel("")
        self.message_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message_detail = QLabel("")
        self.message_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message_detail.setWordWrap(True)
        self.scan_button = ControlButton("Scan now")
        self.scan_button.clicked.connect(lambda: self.rescan_requested.emit(self.shortcuts()))
        message = QWidget()
        box = QVBoxLayout(message)
        box.addStretch(1)
        box.addWidget(self.message_title)
        box.addWidget(self.message_detail)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.scan_button)
        row.addStretch(1)
        box.addLayout(row)
        box.addStretch(2)

        self.pages = QStackedWidget()
        self.pages.addWidget(content)
        self.pages.addWidget(message)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(style.PAGE_MARGIN, 12, style.PAGE_MARGIN, 14)
        outer.setSpacing(8)
        outer.addLayout(header)
        outer.addWidget(self.pages, 1)

        self.chart.zoom_changed.connect(self._on_zoom_changed)
        self.chart.hovered_row.connect(lambda row: self.list.set_highlight(row, scroll=True))
        self.chart.context_requested.connect(lambda node, pos: self._exec_menu(node, pos))
        self.breadcrumb.clicked.connect(self.chart.go_to)
        self.list.row_hovered.connect(self.chart.set_highlight_row)
        self.list.row_clicked.connect(self._on_row_clicked)
        self.list.row_context.connect(self._on_row_context)
        style.ThemeHook(self, self._recolor)
        self._update_header()

    # -- theme -------------------------------------------------------------------------------
    def _recolor(self, t: style.Theme) -> None:
        style.apply_window_background(self, t)
        dim = f"color: {style.css(t.dim)};"
        self.info_label.setStyleSheet(dim)
        self.indexing_label.setStyleSheet(dim)
        self.message_detail.setStyleSheet(dim + " font-size: 12px;")
        self.message_title.setStyleSheet(f"color: {style.css(t.text)}; font-size: 16px; font-weight: 600;")

    # -- following the window ----------------------------------------------------------------
    @staticmethod
    def _normal(path: str) -> str:
        return str(Path(path).expanduser().absolute())

    def shortcuts(self) -> list[str]:
        """Shortcuts shown now: the selected one, or all of them."""
        if self._target:
            return [self._target]
        return [self._normal(p) for p in self._bookmarks_provider()]

    @property
    def target(self) -> str | None:
        return self._target

    def set_target(self, path: str | None) -> None:
        """Follow the shortcut selected in the sidebar (None: All shortcuts)."""
        self._target = self._normal(path) if path else None
        self._dirty = True
        if self._active:
            self.refresh()

    def set_active(self, active: bool) -> None:
        """The view is on screen: load what changed since it was hidden."""
        self._active = active
        if active and self._dirty:
            self.refresh()

    def set_indexing(self, running: bool) -> None:
        self._indexing = running
        self.indexing_label.setVisible(running)
        self._update_header()

    def set_clean_enabled(self, enabled: bool) -> None:
        self._clean_enabled = enabled

    def refresh(self) -> None:
        """Show the cached sizes at once, then read the index again in the background."""
        if not self._active:
            self._dirty = True
            return
        self._dirty = False
        paths = self.shortcuts()
        if not paths:
            self._show_message("no_shortcuts", "No shortcuts yet",
                               "Add a folder in the sidebar to see what takes room.")
            self._update_header()
            return
        self._pending = set(paths)
        known = {p: _signature(r.summary) for p, r in self._cache.items()
                 if p in paths and r.state == STATE_OK and r.summary is not None}
        self._present()
        worker = self._ensure_worker()
        self._request_id += 1
        worker.load(self._request_id, paths, known)

    def _ensure_worker(self) -> SizesWorker:
        if self._worker is None:
            from cleanname.ui.workers import WorkerThread  # noqa: PLC0415 - thread only when used

            self._worker = SizesWorker(self._index_provider)
            self._runner = WorkerThread(self._worker, self, "cleanname-sizes")
            self._worker.loaded.connect(self._on_loaded)
        return self._worker

    def shutdown(self, timeout_ms: int = 2000) -> bool:
        """Stop the sizes thread; False when it is stuck (kept alive, see ``abandon_if_running``)."""
        stopped = True
        if self._runner is not None:
            stopped = self._runner.stop(timeout_ms)
            self._runner = None
            self._worker = None
        return stopped

    @Slot(int, object)
    def _on_loaded(self, request_id: int, results: dict[str, SizeResult]) -> None:
        if request_id != self._request_id:
            return
        for path, result in results.items():
            if result.state != STATE_UNCHANGED:
                self._cache[path] = result
        self._pending.clear()
        self._present()

    # -- presentation ------------------------------------------------------------------------
    def _results(self) -> dict[str, SizeResult]:
        return {p: self._cache[p] for p in self.shortcuts() if p in self._cache}

    def _present(self) -> None:
        paths = self.shortcuts()
        results = self._results()
        oks = [results[p] for p in paths if p in results and results[p].state == STATE_OK]
        if not oks:
            self._present_without_data(paths, results)
            return
        if self._target:
            root = oks[0].root
        else:
            root = all_root([r.root for r in oks if r.root is not None])
        key = self._target
        self.chart.set_root(root, keep_zoom=key == self._shown_key)
        self._shown_key = key
        self.state = "content"
        self.pages.setCurrentIndex(self.PAGE_CONTENT)
        self._update_header(oks, results)

    def _present_without_data(self, paths: list[str], results: dict[str, SizeResult]) -> None:
        self._shown_key = object()
        states = {results[p].state if p in results else None for p in paths}
        if None in states and self._pending:
            self._show_message("loading", "Loading sizes…", "")
        elif states == {STATE_MISSING}:
            self._show_message("missing", "Volume not available",
                               "The folder cannot be reached: is its disk connected?"
                               if self._target else "None of the shortcuts can be reached.")
        elif states <= {STATE_UNINDEXED, STATE_MISSING}:
            self._show_message("not_indexed", "Not indexed yet",
                               "Scan the folder once to see what takes room.", scan=True)
        else:
            errors = [r.error for r in results.values() if r.state == STATE_ERROR]
            self._show_message("error", "Could not read the sizes", errors[0] if errors else "Unknown error")
        self._update_header()

    def _show_message(self, state: str, title: str, detail: str, *, scan: bool = False) -> None:
        self.state = state
        self.message_title.setText(title)
        self.message_detail.setText(detail)
        self.scan_button.setVisible(scan)
        self.pages.setCurrentIndex(self.PAGE_MESSAGE)
        self.chart.set_root(None)

    def _update_header(self, oks: list[SizeResult] | None = None,
                       results: dict[str, SizeResult] | None = None) -> None:
        text = ""
        if oks:
            summaries = [r.summary for r in oks if r.summary is not None]
            text = indexed_text(summaries)
            if not self._target and results:
                skipped = {STATE_UNINDEXED: "not indexed", STATE_MISSING: "unavailable"}
                for state, label in skipped.items():
                    count = sum(1 for r in results.values() if r.state == state)
                    if count:
                        text += f" · {count} {label}"
        self.info_label.setText(text)
        self.rescan_button.setEnabled(not self._indexing and bool(self.shortcuts()))

    # -- list and zoom -----------------------------------------------------------------------
    def _on_zoom_changed(self) -> None:
        stack = self.chart.stack
        self.breadcrumb.set_names([n.name for n in stack])
        current = self.chart.current
        rows: list[SizeRow] = []
        arcs = self.chart.top_arcs()
        biggest = max((a.size for a in arcs), default=0)
        for arc in arcs:
            node = self.chart.node_of(arc)
            rows.append(SizeRow(
                name=arc.name, size=arc.size, fraction=arc.size / biggest if biggest else 0.0,
                percent=percent_text(arc.size, current.size if current else 0),
                color=self.chart.color_of(arc), path=node.relpath if node is not None else "",
                is_dir=arc.is_dir, is_other=arc.is_other, node=node))
        self.list.set_rows(rows)

    def _on_row_clicked(self, row: int) -> None:
        data = self.list.rows[row]
        if data.node is not None and not data.is_other:
            self.chart.zoom_into(data.node)

    # -- context menu ------------------------------------------------------------------------
    def build_menu(self, node: SizeNode) -> QMenu | None:
        """« Reveal in Finder » and, for a folder, « Clean This Folder… » (None: nothing to act on)."""
        if not node.relpath:
            return None
        menu = QMenu(self)
        reveal = menu.addAction("Reveal in Finder")
        reveal.triggered.connect(lambda: self.reveal_requested.emit(node.relpath))
        clean = menu.addAction("Clean This Folder…")
        clean.setEnabled(node.is_dir and self._clean_enabled)
        clean.triggered.connect(lambda: self.clean_requested.emit(node.relpath))
        return menu

    def _exec_menu(self, node: SizeNode, pos) -> None:
        menu = self.build_menu(node)
        if menu is not None:
            menu.exec(pos)

    def _on_row_context(self, row: int, pos) -> None:
        node = self.list.rows[row].node
        if node is not None and not self.list.rows[row].is_other:
            self._exec_menu(node, pos)
