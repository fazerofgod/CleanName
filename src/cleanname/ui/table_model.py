"""Qt models over a Session (files tree, folders list) and their filter proxies.

The models only present the Session and forward edits to it: no business logic lives here.
"""

from __future__ import annotations

import logging
import time
from functools import lru_cache
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path

from PySide6.QtCore import (
    QFileInfo,
    QObject,
    QAbstractItemModel,
    QAbstractTableModel,
    QDateTime,
    QLocale,
    QModelIndex,
    QPersistentModelIndex,
    QSortFilterProxyModel,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QFont, QGuiApplication, QIcon
from PySide6.QtWidgets import QFileIconProvider

from cleanname.core.inplace import CONTENT_TYPES
from cleanname.core.models import ExtraCategory, FileRole, ItemStatus, MediaItem, MediaType, valid_added
from cleanname.core.session import FolderRow, GroupInfo, RowNode, Session, file_rows, is_group_item
from cleanname.ui import style

log = logging.getLogger(__name__)

ItemRole = Qt.ItemDataRole.UserRole + 1
SortRole = Qt.ItemDataRole.UserRole + 2
LinkedCountRole = Qt.ItemDataRole.UserRole + 20  # files linked under a parent row (Original column)
ContentKeyRole = Qt.ItemDataRole.UserRole + 3  # content-type key of a video (None otherwise)
EditableTypeRole = Qt.ItemDataRole.UserRole + 4  # True when the content type can be chosen
ExtraScopeRole = Qt.ItemDataRole.UserRole + 5  # True for an extra of a series (scope can be chosen)

COL_ORIGINAL = "original"
COL_TRANSFORMED = "transformed"
COL_CONTENT = "content"
COL_STATUS = "status"
COL_CONFIDENCE = "confidence"
COL_WARNINGS = "warnings"
COL_ADDED = "added"

FILE_COLUMNS = [COL_ORIGINAL, COL_TRANSFORMED, COL_CONTENT, COL_STATUS, COL_CONFIDENCE, COL_WARNINGS,
                COL_ADDED]
#: columns shown by default (the others are enabled through View > Columns)
DEFAULT_VISIBLE_COLUMNS = [COL_ORIGINAL, COL_TRANSFORMED, COL_CONTENT, COL_ADDED]

HEADERS = {
    COL_ORIGINAL: "Original name",
    COL_TRANSFORMED: "Transformed name",
    COL_CONTENT: "Content type",
    COL_STATUS: "Status",
    COL_CONFIDENCE: "Confidence",
    COL_WARNINGS: "Warnings",
    COL_ADDED: "Date Added",
}

STATUS_LABELS = {
    ItemStatus.READY: "Ready",
    ItemStatus.REVIEW: "Needs review",
    ItemStatus.CONFLICT: "Conflict",
    ItemStatus.ERROR: "Error",
    ItemStatus.UNCHANGED: "Unchanged",
    ItemStatus.EXCLUDED: "Excluded",
    ItemStatus.PENDING: "Pending",
    ItemStatus.DONE: "Done",
    ItemStatus.FAILED: "Failed",
    ItemStatus.ANALYZING: "Analyzing…",
}
_STATUS_ORDER = {s: n for n, s in enumerate(STATUS_LABELS)}
_PROBLEMS = (ItemStatus.REVIEW, ItemStatus.CONFLICT, ItemStatus.ERROR, ItemStatus.FAILED)

#: (key, label) of the content types offered for a video, in display order
CONTENT_CHOICES: list[tuple[str, str]] = [
    ("movie", "Movie"),
    ("episode", "Episode"),
    ("movie_version", "Movie version"),
    ("personal", "Personal / Home video"),
    ("special", "Special"),
    ("trailer", "Trailer"),
    ("behindthescenes", "Behind The Scenes"),
    ("deleted", "Deleted Scene"),
    ("featurette", "Featurette"),
    ("interview", "Interview"),
    ("scene", "Scene"),
    ("short", "Short"),
    ("other", "Other"),
    ("ignore", "Ignore"),
]
CONTENT_LABELS = dict(CONTENT_CHOICES)
#: scope of a series extra (applied to its current category and stored as ``trailer@season``)
SCOPE_CHOICES: list[tuple[str, str]] = [
    ("@show", "Scope: Show"),
    ("@season", "Scope: Season"),
    ("@episode", "Scope: Episode"),
]
SCOPE_LABELS = dict(SCOPE_CHOICES)
assert set(CONTENT_LABELS) == set(CONTENT_TYPES)  # keep in step with inplace.CONTENT_TYPES

_CATEGORY_LABELS = {c: CONTENT_LABELS[c.value] for c in ExtraCategory}
_MEDIA_LABELS = {
    MediaType.MOVIE: "Movie",
    MediaType.EPISODE: "Episode",
    MediaType.SEASON_PACK: "Season pack",
    MediaType.SAMPLE: "Sample",
}
_ROLE_LABELS = {
    FileRole.SUBTITLE: "Subtitle",
    FileRole.METADATA: "Metadata",
    FileRole.IMAGE: "Image",
    FileRole.FOLDER: "Folder",
}

TYPE_FILTERS = [
    ("All types", "all"), ("Movies", "movies"), ("Episodes", "episodes"),
    ("Season packs", "season_packs"), ("Extras", "extras"), ("Subtitles", "subtitles"),
    ("Other", "other"), ("With extras / linked files", "linked"),
]
STATUS_FILTERS = [
    ("All statuses", "all"), ("To rename", "to_rename"), ("Ready", "ready"), ("Needs review", "review"),
    ("Conflicts & errors", "problems"), ("Unchanged", "unchanged"), ("Excluded", "excluded"),
    ("Ignored", "ignored"),
]
_STATUS_FILTER_SETS = {
    "to_rename": {ItemStatus.READY, ItemStatus.REVIEW, ItemStatus.CONFLICT},
    "ready": {ItemStatus.READY},
    "review": {ItemStatus.REVIEW},
    "problems": {ItemStatus.CONFLICT, ItemStatus.ERROR, ItemStatus.FAILED},
    "unchanged": {ItemStatus.UNCHANGED},
    "excluded": {ItemStatus.EXCLUDED},
}


IGNORED_LABEL = "Ignored"
IGNORED_TOOLTIP = "Ignored by you"
PENDING_CHECK_LABEL = "Checking…"  # disk conflicts of a group changed since the last plan: not known yet


# -- presentation helpers (pure) -------------------------------------------------------------

def status_label(status: ItemStatus) -> str:
    return STATUS_LABELS.get(status, status.value.capitalize())


_provider: QFileIconProvider | None = None
_file_icons: dict[str, QIcon] = {}


def file_icon(path: Path, is_dir: bool) -> QIcon:
    """Native icon of a folder or of a file type (cached by extension, no disk access)."""
    global _provider
    if _provider is None:
        _provider = QFileIconProvider()
    key = "/" if is_dir else path.suffix.lower()
    icon = _file_icons.get(key)
    if icon is None:
        if is_dir:
            icon = _provider.icon(QFileIconProvider.IconType.Folder)
        elif key:
            icon = _provider.icon(QFileInfo(f"/nonexistent/file{key}"))
        else:
            icon = _provider.icon(QFileIconProvider.IconType.File)
        _file_icons[key] = icon
    return icon


def state_kind(item: MediaItem) -> str | None:
    """Kind of status icon of an item: ready (name changes), review, error; None when unchanged."""
    if item.status in (ItemStatus.CONFLICT, ItemStatus.ERROR, ItemStatus.FAILED):
        return style.STATE_ERROR
    if item.target_path is None or item.target_path == item.source:
        return None
    if item.status is ItemStatus.REVIEW:
        return style.STATE_REVIEW
    if item.status is ItemStatus.READY:
        return style.STATE_READY
    return None


def state_icon_for(item: MediaItem) -> QIcon | None:
    kind = state_kind(item)
    if kind is None:
        return None
    return style.state_icon(kind, style.is_dark(QGuiApplication.palette()))


def type_label(item: MediaItem) -> str:
    """Descriptive kind of an item (details panel)."""
    if item.media_type is MediaType.EXTRA:
        category = item.extra.category if item.extra is not None else ExtraCategory.OTHER
        return f"Extra ({_CATEGORY_LABELS[category]})"
    if item.media_type in _MEDIA_LABELS:
        return _MEDIA_LABELS[item.media_type]
    if item.is_dir:
        return "Folder"
    return _ROLE_LABELS.get(item.role, "Other")


def type_filter_key(item: MediaItem) -> str:
    """Filter bucket of an item: movies, episodes, season_packs, extras, subtitles or other."""
    mapping = {MediaType.MOVIE: "movies", MediaType.EPISODE: "episodes",
               MediaType.SEASON_PACK: "season_packs", MediaType.EXTRA: "extras"}
    if item.media_type in mapping:
        return mapping[item.media_type]
    return "subtitles" if item.role is FileRole.SUBTITLE else "other"


_BUCKET_NAMES = {"extras": ("extra", "extras"), "subtitles": ("subtitle", "subtitles"),
                 "episodes": ("episode", "episodes"), "movies": ("movie", "movies"),
                 "season_packs": ("season pack", "season packs"), "other": ("other file", "other files")}


def linked_summary(node: _Node) -> str:
    """Breakdown of the files linked to a parent row, e.g. ``2 extras · 1 subtitle``."""
    counts: dict[str, int] = {}

    def walk(n: _Node) -> None:
        for child in n.children:
            key = type_filter_key(child.item)
            counts[key] = counts.get(key, 0) + 1
            walk(child)

    walk(node)
    return " · ".join(f"{c} {_BUCKET_NAMES[k][c != 1]}" for k, c in counts.items())


def linked_count(node: _Node) -> int:
    """Number of files linked (all levels) under a row."""
    return sum(1 + linked_count(c) for c in node.children)


def problem_lines(item: MediaItem) -> list[str]:
    """Human-readable problems of an item: title, then one bullet per error / conflict / warning."""
    if item.status is ItemStatus.CONFLICT:
        title = "Conflict"
    elif item.errors or item.status in (ItemStatus.ERROR, ItemStatus.FAILED):
        title = "Error"
    elif item.warnings or item.status is ItemStatus.REVIEW:
        title = "Needs review"
    else:
        return []
    lines = [title]
    seen = []
    for message in [*item.errors, *item.warnings]:
        if message not in seen:
            seen.append(message)
    if not seen:
        seen.append(derived_reason(item))
    lines += [f"• {m}" for m in seen]
    return lines


def derived_reason(item: MediaItem) -> str:
    """Why an item is in review / conflict when no warning or error says so."""
    if item.status is ItemStatus.CONFLICT:
        return "Conflict: the target name is already taken or clashes with another file"
    if item.status in (ItemStatus.ERROR, ItemStatus.FAILED):
        return "Error: the operation cannot be done"
    pct = round(item.confidence * 100)
    if item.confidence < 0.6:
        return f"Low confidence: {pct} %"
    if is_video(item) and content_key(item) is None:
        return "Ambiguous content type: unknown, please choose Movie or Episode"
    return f"Please check the proposed name (confidence {pct} %)"


def confidence_label(value: float) -> str:
    if value >= 0.8:
        return "High"
    return "Medium" if value >= 0.6 else "Low"


def is_video(item: MediaItem) -> bool:
    return item.role is FileRole.VIDEO and not item.is_dir


def content_key(item: MediaItem) -> str | None:
    """Current content type of a video: the user's choice, else the analysed one."""
    if not is_video(item):
        return None
    base = (item.content_override or "").partition("@")[0]
    if base in CONTENT_LABELS:
        return base
    if item.media_type is MediaType.MOVIE:
        return "movie"
    if item.media_type is MediaType.EPISODE:
        return "episode"
    if item.media_type is MediaType.EXTRA:
        return (item.extra.category if item.extra is not None else ExtraCategory.OTHER).value
    return None


def content_label(item: MediaItem) -> str:
    """Text of the Content type column: the type of a video, or a fixed label otherwise."""
    if is_video(item):
        key = content_key(item)
        if key is not None:
            return CONTENT_LABELS[key]
        return "Sample" if item.media_type is MediaType.SAMPLE else "Unknown"
    if item.is_dir:
        return "Folder"
    if item.role is FileRole.SUBTITLE:
        lang = item.sidecar.lang if item.sidecar is not None else None
        return f"Subtitle ({lang})" if lang else "Subtitle"
    return _ROLE_LABELS.get(item.role, "File")


def target_path_of(item: MediaItem) -> Path:
    """Full path the item ends up at (its source path when nothing changes)."""
    return item.target_path or item.source


def relative_label(path: Path, base: Path) -> str:
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return path.as_posix()


ADDED_TOOLTIP = "Date added to this folder, as in the Finder (creation date when the volume does not record it)"


def _added_datetime(ns: int) -> QDateTime:
    return QDateTime.fromMSecsSinceEpoch(ns // 1_000_000)


@lru_cache(maxsize=4096)  # painting asks for the same few dates again and again (QLocale is slow)
def added_text(ns: int | None, *, long: bool = False) -> str | None:
    """A creation date (ns) in the system locale's short (or long) format; None when unknown or not a
    real date (an out-of-range value would overflow ``QDateTime``)."""
    ns = valid_added(ns)
    if ns is None:
        return None
    fmt = QLocale.FormatType.LongFormat if long else QLocale.FormatType.ShortFormat
    return QLocale().toString(_added_datetime(ns), fmt)


# -- files tree ------------------------------------------------------------------------------

class _Node:
    __slots__ = ("item", "parent", "children", "row", "group")

    def __init__(self, item: MediaItem, parent: _Node | None, row: int,
                 group: GroupInfo | None = None) -> None:
        self.item = item
        self.group = group  # set on a folder row (its item is a stand-in)
        self.parent = parent
        self.children: list[_Node] = []
        self.row = row


class ResetCoalescer(QObject):
    """One shared zero-delay timer: every model asking for a reset in the same event-loop turn is reset once."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._pending: dict[int, Callable[[], None]] = {}
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._flush)

    def request(self, key: object, callback: Callable[[], None]) -> None:
        self._pending[id(key)] = callback
        if not self._timer.isActive():
            self._timer.start()

    def _flush(self) -> None:
        pending, self._pending = list(self._pending.values()), {}
        for callback in pending:
            callback()


class _NodeItems(Mapping):
    """Read-only ``id -> MediaItem`` view over the rows of a FileTreeModel (no copy)."""

    def __init__(self, nodes: Callable[[], dict[str, _Node]]) -> None:
        self._nodes = nodes

    def __getitem__(self, key: str) -> MediaItem:
        return self._nodes()[key].item

    def __iter__(self) -> Iterator[str]:
        return iter(self._nodes())

    def __len__(self) -> int:
        return len(self._nodes())


def to_check_state(states: list[bool]) -> Qt.CheckState | None:
    """Tri-state of several check flags (None when there is nothing to check)."""
    if not states:
        return None
    if all(states):
        return Qt.CheckState.Checked
    return Qt.CheckState.Unchecked if not any(states) else Qt.CheckState.PartiallyChecked


def is_checked_value(value) -> bool:
    """Is the value given to ``setData`` for the CheckStateRole the Checked state?"""
    return int(getattr(value, "value", value)) == Qt.CheckState.Checked.value


class FileTreeModel(QAbstractItemModel):
    """One parent row per movie, episode or orphan file; extras and sidecars are its children."""

    #: emitted after a manual edit was applied to the session and the plan recomputed
    edited = Signal()
    #: deferred mode: the content type of ``(item ids, key)`` is to be set by a background task
    content_type_requested = Signal(object, object)
    #: deferred mode: (item id, name) typed by the user, re-analysed by the worker
    name_requested = Signal(str, object)
    #: the selection (check boxes) changed: the Apply count must be recomputed
    checks_changed = Signal()

    def __init__(self, session: Session, parent=None) -> None:
        super().__init__(parent)
        self.session = session
        self._roots: list[_Node] = []
        self._by_id: dict[str, _Node] = {}
        self._signature: tuple = ()
        self._editable = True
        self._deferred = False
        self._pending = False
        self._check_overlay: dict[Path, bool] = {}  # source path -> displayed check while a task runs
        self._check_sink: Callable[[list[Path], bool, bool], None] | None = None
        self._coalescer = ResetCoalescer(self)
        self._pending_rows: list[RowNode] | None = None
        self._moves: dict[Path, Path] | None = None  # renamed folders (cache, cleared on refresh)
        self.new_group_ids: list[str] = []
        self._items = _NodeItems(lambda: self._by_id)
        self.reset()

    def set_deferred(self, deferred: bool) -> None:
        """Deferred mode: content-type edits are requested through a signal instead of run here."""
        self._deferred = deferred

    def set_pending(self, pending: bool) -> None:
        """A short background edit is running: content types can still be chosen (they are queued)."""
        self._pending = pending

    def set_check_queue(self, overlay: dict[Path, bool],
                        sink: Callable[[list[Path], bool, bool], None] | None) -> None:
        """``overlay`` is shown before the session's checks. While a task runs ``sink(paths, value,
        linked)`` receives the toggles instead of the session (None: they go straight to it)."""
        self._check_overlay = overlay
        self._check_sink = sink

    def set_coalescer(self, coalescer: ResetCoalescer) -> None:
        self._coalescer = coalescer

    # -- structure ---------------------------------------------------------------------------
    @staticmethod
    def columns() -> list[str]:
        return list(FILE_COLUMNS)

    @staticmethod
    def column_key(column: int) -> str:
        return FILE_COLUMNS[column]

    @staticmethod
    def column_of(key: str) -> int:
        return FILE_COLUMNS.index(key) if key in FILE_COLUMNS else -1

    def reset(self, rows: list[RowNode] | None = None) -> None:
        """Rebuild the tree from ``session.tree()`` (or from ``rows`` already computed)."""
        started = time.perf_counter()
        self._moves = None
        if rows is None:
            rows = self.session.tree()
        built = time.perf_counter()
        self.beginResetModel()
        self._by_id = {}
        self._roots = [self._build(n, None, r) for r, n in enumerate(rows)]
        self._signature = self._compute_signature(rows)
        self.endResetModel()
        log.debug("tree %.1f ms, reset %.1f ms (%d rows)", (built - started) * 1000,
                  (time.perf_counter() - built) * 1000, len(self._by_id))

    def schedule_reset(self, rows: list[RowNode] | None = None) -> None:
        """Reset once the event loop is idle (requests of the same turn share one reset)."""
        self._pending_rows = rows
        self._coalescer.request(self, self._flush_reset)

    def _flush_reset(self) -> None:
        rows, self._pending_rows = self._pending_rows, None
        self.reset(rows)

    def _build(self, row_node: RowNode, parent: _Node | None, row: int) -> _Node:
        node = _Node(row_node.item, parent, row, row_node.group)
        self._by_id[row_node.item.id] = node
        node.children = [self._build(c, node, r) for r, c in enumerate(row_node.children)]
        return node

    def _collect_groups(self, node: _Node) -> None:
        if node.group is not None:
            self.new_group_ids.append(node.item.id)
        for child in node.children:
            self._collect_groups(child)

    @staticmethod
    def _compute_signature(rows: list[RowNode]) -> tuple:
        def sig(n: RowNode) -> tuple:
            group = n.group.files if n.group is not None else None
            return (n.item.id, group, tuple(sig(c) for c in n.children))

        return tuple(sig(n) for n in rows)

    # -- streaming (progressive listing) ---------------------------------------------------------
    @property
    def node_count(self) -> int:
        """Rows of every level (virtual group rows included)."""
        return len(self._by_id)

    @staticmethod
    def _shape(rows: Iterable) -> tuple:
        """Structure of RowNodes or _Nodes (ids and nesting only, group figures ignored)."""
        return tuple((n.item.id, FileTreeModel._shape(n.children)) for n in rows)

    def _renumber(self, nodes: list[_Node]) -> None:
        for row, node in enumerate(nodes):
            node.row = row

    def _drop_ids(self, node: _Node) -> None:
        self._by_id.pop(node.item.id, None)
        for child in node.children:
            self._drop_ids(child)

    @staticmethod
    def _coalesce(rows: list[RowNode]) -> list[RowNode]:
        """Folder rows of the same folder (several streamed chunks) become one, children joined."""
        out: list[RowNode] = []
        known: dict[str, RowNode] = {}
        for row in rows:
            if row.group is None:
                out.append(row)
                continue
            first = known.get(row.item.id)
            if first is None:
                known[row.item.id] = row = RowNode(row.item, list(row.children), row.group)
                out.append(row)
            else:
                first.children.extend(row.children)
        for row in known.values():
            row.children = FileTreeModel._coalesce(row.children)
        return out

    def apply_partial(self, rows: list[RowNode]) -> bool:
        """Show streamed rows without a reset: new rows are inserted, "Analyzing…" rows are replaced.

        Rows come inside their folder rows. A folder row already listed takes the new rows into it.
        An analysed row replaces its "Analyzing…" row in place (``dataChanged``); one that became a
        child of a main video (same folder) replaces it by removing that row and inserting the new
        structure. Never downgrades a row already analysed. True when a folder row was added (the
        view opens it).
        """
        touched: list[_Node] = []
        self._moves = None
        self.new_group_ids = []  # folder rows inserted by this call, parents first (the view opens them)
        added = self._merge_level(None, self._coalesce(rows), touched)
        for node in {id(n): n for n in touched if n.group is not None}.values():  # file counts
            node.group.files, node.group.added = self._aggregate(node)  # type: ignore[union-attr]
            index = self.createIndex(node.row, 0, node)
            self.dataChanged.emit(index, self.createIndex(node.row, len(FILE_COLUMNS) - 1, node))
        return added

    def _aggregate(self, node: _Node) -> tuple[int, int | None]:
        """(file rows, most recent ``added``) of a row's descendants (a file row counts itself)."""
        count, newest = (1, valid_added(node.item.added)) if node.group is None else (0, None)
        for child in node.children:
            n, a = self._aggregate(child)
            count += n
            if a is not None and (newest is None or a > newest):
                newest = a
        return count, newest

    def refresh_added(self) -> None:
        """The ``added`` dates changed (background backfill): recompute the folder rows' newest
        date and repaint the column, at every level."""
        for root in self._roots:
            self._refresh_group_added(root)
        column = FILE_COLUMNS.index(COL_ADDED)
        self._emit_levels_range(column, column, [Qt.ItemDataRole.DisplayRole, SortRole])

    def _refresh_group_added(self, node: _Node) -> int | None:
        newest = valid_added(node.item.added) if node.group is None else None
        for child in node.children:
            a = self._refresh_group_added(child)
            if a is not None and (newest is None or a > newest):
                newest = a
        if node.group is not None:
            node.group.added = newest
        return newest

    def _emit_levels_range(self, first: int, last: int, roles: list) -> None:
        stack: list[_Node | None] = [None]
        while stack:
            node = stack.pop()
            kids = self._roots if node is None else node.children
            if not kids:
                continue
            parent = QModelIndex() if node is None else self.createIndex(node.row, 0, node)
            self.dataChanged.emit(self.index(0, first, parent), self.index(len(kids) - 1, last, parent), roles)
            stack.extend(kids)

    def _remove_node(self, node: _Node) -> None:
        siblings = self._roots if node.parent is None else node.parent.children
        where = QModelIndex() if node.parent is None else self.createIndex(node.parent.row, 0, node.parent)
        self.beginRemoveRows(where, node.row, node.row)
        self._drop_ids(node)
        del siblings[node.row]
        self._renumber(siblings)
        self.endRemoveRows()

    def _merge_level(self, parent: _Node | None, rows: list[RowNode], touched: list[_Node]) -> bool:
        siblings = self._roots if parent is None else parent.children
        by_group = {n.item.id: n for n in siblings if n.group is not None}
        swapped: list[_Node] = []
        fresh: list[RowNode] = []
        stale: list[_Node] = []
        added = False
        deeper: list[tuple[_Node, list[RowNode]]] = []
        for row in rows:
            if row.group is not None:
                known = by_group.get(row.item.id)
                if known is None:
                    fresh.append(row)
                    added = True
                else:
                    touched.append(known)
                    deeper.append((known, row.children))
                continue
            node = self._by_id.get(row.item.id)
            if node is None:
                fresh.append(row)
            elif node.item.status is ItemStatus.ANALYZING and row.item.status is not ItemStatus.ANALYZING:
                if node.parent is parent and not row.children:
                    node.item = row.item
                    swapped.append(node)
                else:  # it became a parent or a child: the "Analyzing…" row leaves, the structure comes
                    stale.append(node)
                    fresh.append(row)
            # else: already listed (analysed, or still analysing): never twice, never downgraded
        for row in fresh:  # "Analyzing…" rows whose files come back inside this new structure leave
            for sub in file_rows([row]):
                old = self._by_id.get(sub.item.id)
                if old is not None and old.item.status is ItemStatus.ANALYZING:
                    stale.append(old)
        unique = {id(n): n for n in stale}.values()
        for node in sorted(unique, key=lambda n: (n.parent is not None, -n.row)):
            self._remove_node(node)
        if swapped:  # one dataChanged per run of neighbouring rows
            last = len(FILE_COLUMNS) - 1
            where = QModelIndex() if parent is None else self.createIndex(parent.row, 0, parent)
            ordered = sorted(node.row for node in swapped)
            start = prev = ordered[0]
            for row_no in (*ordered[1:], None):
                if row_no is not None and row_no == prev + 1:
                    prev = row_no
                    continue
                self.dataChanged.emit(self.index(start, 0, where), self.index(prev, last, where))
                if row_no is not None:
                    start = prev = row_no
        if fresh:
            where = QModelIndex() if parent is None else self.createIndex(parent.row, 0, parent)
            first = len(siblings)
            self.beginInsertRows(where, first, first + len(fresh) - 1)
            for offset, row in enumerate(fresh):
                siblings.append(self._build(row, parent, first + offset))
                self._collect_groups(siblings[-1])
            self.endInsertRows()
            if parent is not None:
                touched.append(parent)
        for known, children in deeper:
            added = self._merge_level(known, children, touched) or added
        return added

    def apply_final(self, rows: list[RowNode]) -> bool:
        """End of a streamed task: show the session's own rows. Same structure as what was streamed:
        the rows are swapped in place (no reset); else one reset. True when the model was reset."""
        if self._shape(rows) != self._shape(self._roots):
            self.reset(rows)
            return True
        stack = list(zip(self._roots, rows, strict=True))
        while stack:
            node, row = stack.pop()
            node.item = row.item
            node.group = row.group
            self._by_id[row.item.id] = node
            stack.extend(zip(node.children, row.children, strict=True))
        self._signature = self._compute_signature(rows)
        self.refresh_all()
        return False

    def set_editable(self, editable: bool) -> None:
        """Enable/disable editing (disabled while a task runs)."""
        self._editable = editable

    def node_item(self, index: QModelIndex | QPersistentModelIndex) -> MediaItem | None:
        """The item of a row; None for a virtual group row (it is not an item of the session)."""
        node = index.internalPointer() if index.isValid() else None
        return node.item if node is not None and node.group is None else None

    def group_id(self, index: QModelIndex | QPersistentModelIndex) -> str | None:
        """Id of a virtual group row, None for any other row."""
        node = index.internalPointer() if index.isValid() else None
        return node.item.id if node is not None and node.group is not None else None

    def index_of(self, item: MediaItem, column: int = 0) -> QModelIndex:
        node = self._by_id.get(item.id)
        return self.createIndex(node.row, column, node) if node is not None else QModelIndex()

    def index_of_id(self, item_id: str, column: int = 0) -> QModelIndex:
        node = self._by_id.get(item_id)
        return self.createIndex(node.row, column, node) if node is not None else QModelIndex()

    def top_level_items(self) -> list[MediaItem]:
        return [n.item for n in self._roots if n.group is None]

    def problem_roots(self) -> list[MediaItem]:
        """Parent rows (any level) that must be shown expanded: a child or itself needs review."""
        def problem(node: _Node) -> bool:
            return node.item.status in _PROBLEMS or any(problem(c) for c in node.children)

        return [n.item for n in self._by_id.values()
                if n.group is None and n.children and problem(n)]

    def counts(self, source: tuple[str | None, str | None] = (None, None)) -> dict[str, int]:
        """Rows per status; ``source`` (kind, path) restricts them to one source (see origin_matches)."""
        pins = self.session.drop_pins
        items = [n.item for n in self._by_id.values()  # every row, children included (not groups)
                 if n.group is None and origin_matches(*source, n.item.origin, n.item.id in pins)]
        count = lambda *s: sum(1 for i in items if i.status in s)  # noqa: E731
        return {"total": len(items), "ready": count(ItemStatus.READY),
                "review": count(ItemStatus.REVIEW),
                "error": count(ItemStatus.ERROR, ItemStatus.CONFLICT),
                "unchanged": count(ItemStatus.UNCHANGED), "excluded": count(ItemStatus.EXCLUDED)}

    def subtree_items(self, items: list[MediaItem]) -> list[MediaItem]:
        """``items`` with the rows nested below them, without duplicates."""
        out: dict[str, MediaItem] = {}

        def walk(node: _Node) -> None:
            if node.group is None:
                out[node.item.id] = node.item
            for child in node.children:
                walk(child)

        for item in items:
            node = self._by_id.get(item.id)
            if node is not None:
                walk(node)
        return list(out.values())

    # -- refresh -----------------------------------------------------------------------------
    def refresh_items(self, items: list[MediaItem]) -> None:
        """Emit dataChanged for the rows of ``items`` (a sidecar of an item is not a row of its own)."""
        self.refresh_ids([i.id for i in items])

    def refresh_ids(self, ids: list[str]) -> None:
        self._moves = None
        last = len(FILE_COLUMNS) - 1
        for item_id in ids:
            node = self._by_id.get(item_id)
            if node is None:
                continue
            parent = self.createIndex(node.parent.row, 0, node.parent) if node.parent else QModelIndex()
            self.dataChanged.emit(self.index(node.row, 0, parent), self.index(node.row, last, parent))

    def _emit_levels(self, last_column: int, roles: list | None = None) -> None:
        """One dataChanged per sibling group, at every level (cheap, whatever the number of rows)."""
        self._moves = None
        extra = [roles] if roles else []
        if self._roots:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._roots) - 1, last_column), *extra)
        stack = list(self._roots)
        while stack:
            node = stack.pop()
            if node.children:
                parent = self.createIndex(node.row, 0, node)
                self.dataChanged.emit(self.index(0, 0, parent),
                                      self.index(len(node.children) - 1, last_column, parent), *extra)
                stack.extend(node.children)

    def refresh_all(self) -> None:
        """One dataChanged per sibling group (cheap, whatever the number of rows)."""
        self._emit_levels(len(FILE_COLUMNS) - 1)

    # -- selection (check boxes) ---------------------------------------------------------------
    def _owners(self, nodes: list[_Node], include_children: bool = True) -> list[MediaItem]:
        """Items that carry the check of ``nodes`` and their descendants (checkable ones only)."""
        found: dict[str, MediaItem] = {}
        stack = list(nodes)
        while stack:
            node = stack.pop()
            if node.group is not None:  # a group row only carries its episodes' checks
                stack.extend(node.children)
                continue
            if node.item.status is ItemStatus.ANALYZING:  # not analysed yet: nothing to check
                continue
            owner = self.session.check_owner(node.item, self._items)
            if owner.id not in found and self.session.is_checkable(owner, self._items):
                found[owner.id] = owner
            if include_children:
                stack.extend(node.children)
        return list(found.values())

    def check_state_of_items(self, items: list[MediaItem], *,
                             include_children: bool = True) -> Qt.CheckState | None:
        """Tri-state of the rows of ``items`` (and their children); None when nothing is checkable."""
        nodes = [n for n in (self._by_id.get(i.id) for i in items) if n is not None]
        return self._check_state_of_nodes(nodes, include_children)

    def _check_state_of_nodes(self, nodes: list[_Node], include_children: bool = True) -> Qt.CheckState | None:
        owners = self._owners(nodes, include_children)
        overlay = self._check_overlay
        return to_check_state([overlay[o.source] if o.source in overlay
                               else self.session.is_checked(o, self._items) for o in owners])

    def set_items_checked(self, items: list[MediaItem], value: bool, *,
                          include_children: bool = True) -> None:
        """Check or uncheck the rows of ``items`` and their children (a parent acts on its children)."""
        grouped = [i for i in items if is_group_item(i)]
        plain = [i for i in items if not is_group_item(i)]
        chosen = self.subtree_items(items) if include_children else [*plain, *self.subtree_items(grouped)]
        if self._check_sink is not None:  # a task runs: shown now, given to the session when it ends
            owners = {self.session.check_owner(i, self._items).source
                      for i in chosen if not is_group_item(i) and i.status is not ItemStatus.ANALYZING}
            if owners:
                self._check_overlay.update(dict.fromkeys(owners, value))
                self._check_sink(sorted(owners), value, include_children)
                self.refresh_checks()
                self.checks_changed.emit()
            return
        if include_children:  # the files linked to a video follow it, even from another folder
            chosen = self.session.linked_to(chosen)
        self.session.set_checked([i for i in chosen if not is_group_item(i)], value)
        self.refresh_checks()
        self.checks_changed.emit()

    def refresh_checks(self) -> None:
        """Repaint every check box (one dataChanged per sibling group)."""
        self._emit_levels(0, [Qt.ItemDataRole.CheckStateRole])

    def _after_edit(self, changed: list[MediaItem]) -> None:
        self.session.refresh_plan()
        self.refresh_all()
        rows = self.session.tree()
        if self._compute_signature(rows) != self._signature:
            self.schedule_reset(rows)  # structure changed: rebuild once the editor is closed
        self.edited.emit()

    def apply_edit_result(self, ids: list[str], rows: list[RowNode]) -> bool:
        """Show the outcome of a background edit; True when the structure changed (reset scheduled)."""
        if len(ids) > 300:
            self.refresh_all()
        else:
            self.refresh_ids(ids)
        if self._compute_signature(rows) != self._signature:
            self.schedule_reset(rows)
            return True
        return False

    # -- edits -------------------------------------------------------------------------------
    def set_user_name(self, item: MediaItem, name: str | None) -> bool:
        if not self._editable:
            return False
        if self._deferred:  # the row shows the name now; the group is re-analysed by the worker
            self.refresh_items(self.session.preview_user_name(item.id, name))
            self.name_requested.emit(item.id, name)
            self.edited.emit()
            return True
        self._after_edit(self.session.set_user_name(item.id, name))
        return True

    def set_content_type(self, item: MediaItem, key: str | None) -> bool:
        current = item.content_override if item.content_override is not None else content_key(item)
        if not is_video(item) or key == current:
            return False
        if not self._editable and not self._pending:
            return False
        if self._deferred:
            self.content_type_requested.emit([item.id], key)
            return True
        self._after_edit(self.session.set_content_type(item.id, key))
        return True

    def remove_items(self, items: list[MediaItem]) -> None:
        self.session.remove([i.id for i in self.session.linked_to(self.subtree_items(items))])
        if not self.session.items:
            self.session.clear()
        self.session.refresh_plan()
        self.reset()
        self.edited.emit()

    # -- QAbstractItemModel API --------------------------------------------------------------
    def index(self, row: int, column: int, parent: QModelIndex | QPersistentModelIndex = QModelIndex()  # noqa: B008
              ) -> QModelIndex:
        siblings = self._roots if not parent.isValid() else parent.internalPointer().children
        if row < 0 or column < 0 or column >= len(FILE_COLUMNS) or row >= len(siblings):
            return QModelIndex()
        return self.createIndex(row, column, siblings[row])

    def parent(self, index: QModelIndex | QPersistentModelIndex = QModelIndex()) -> QModelIndex:  # noqa: B008
        node = index.internalPointer() if index.isValid() else None
        if node is None or node.parent is None:
            return QModelIndex()
        return self.createIndex(node.parent.row, 0, node.parent)

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008
        if not parent.isValid():
            return len(self._roots)
        return len(parent.internalPointer().children) if parent.column() == 0 else 0

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008
        return len(FILE_COLUMNS)

    def headerData(self, section: int, orientation: Qt.Orientation,
                   role: int = Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return HEADERS[FILE_COLUMNS[section]]
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.TextAlignmentRole:
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return None

    def flags(self, index: QModelIndex | QPersistentModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        key = FILE_COLUMNS[index.column()]
        if index.internalPointer().group is not None:  # folder row: only its check box
            if self._checks_open() and key == COL_ORIGINAL and self._owners([index.internalPointer()]):
                flags |= Qt.ItemFlag.ItemIsUserCheckable
            return flags
        item = index.internalPointer().item
        if (self._editable and key == COL_TRANSFORMED) or (
                (self._editable or self._pending) and key == COL_CONTENT and is_video(item)):
            flags |= Qt.ItemFlag.ItemIsEditable
        if self._checks_open() and key == COL_ORIGINAL and self._owners([index.internalPointer()]):
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def _checks_open(self) -> bool:
        """Check boxes work: directly, or (while a task runs) through the queue."""
        return self._editable or self._check_sink is not None

    def setData(self, index: QModelIndex | QPersistentModelIndex, value,
                role: int = Qt.ItemDataRole.EditRole) -> bool:
        if not index.isValid():
            return False
        if role == Qt.ItemDataRole.CheckStateRole:
            if FILE_COLUMNS[index.column()] != COL_ORIGINAL or not self._checks_open():
                return False
            self.set_items_checked([index.internalPointer().item], is_checked_value(value))
            return True
        if role != Qt.ItemDataRole.EditRole:
            return False
        if index.internalPointer().group is not None:
            return False
        item = index.internalPointer().item
        key = FILE_COLUMNS[index.column()]
        if key == COL_TRANSFORMED:
            text = str(value or "")
            if text.strip() == item.final_name:
                return False
            return self.set_user_name(item, text)
        if key == COL_CONTENT:
            return self.set_content_type(
                item, value if value in CONTENT_LABELS or value in SCOPE_LABELS else None)
        return False

    # -- data --------------------------------------------------------------------------------
    @staticmethod
    def _dimmed(item: MediaItem) -> bool:
        return item.ignored or item.status in (ItemStatus.UNCHANGED, ItemStatus.EXCLUDED, ItemStatus.ANALYZING)

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        item: MediaItem = index.internalPointer().item
        key = FILE_COLUMNS[index.column()]
        if index.internalPointer().group is not None:
            return self._group_data(index.internalPointer(), key, role)
        if role == ItemRole:
            return item
        if role == SortRole:
            return self._sort_value(item, key)
        if role == ContentKeyRole:
            return content_key(item) if key == COL_CONTENT else None
        if role == ExtraScopeRole:
            return (key == COL_CONTENT and is_video(item) and item.media_type is MediaType.EXTRA
                    and (item.group_id or "").startswith("show:"))
        if role == EditableTypeRole:
            return key == COL_CONTENT and is_video(item) and (self._editable or self._pending)
        if role == Qt.ItemDataRole.CheckStateRole:
            if key != COL_ORIGINAL:
                return None
            return self.check_state_of_items([item])
        if role == Qt.ItemDataRole.AccessibleTextRole and key == COL_STATUS:  # status is colour + text
            return self.data(index, Qt.ItemDataRole.DisplayRole)
        if role == Qt.ItemDataRole.DisplayRole:
            if key == COL_STATUS and item.id in self.session.pending_check:
                return PENDING_CHECK_LABEL
            if key == COL_TRANSFORMED:
                return self.transformed_text(item)
            return self._display(item, key)
        if role == Qt.ItemDataRole.EditRole:
            return item.final_name if key == COL_TRANSFORMED else None
        if role == Qt.ItemDataRole.ToolTipRole:
            return self._tooltip(item, key, index.internalPointer())
        node: _Node = index.internalPointer()
        if role == LinkedCountRole:
            return len(node.children) and linked_count(node) if key == COL_ORIGINAL else 0
        if role == Qt.ItemDataRole.BackgroundRole:
            return style.parent_tint(style.current_theme()) if node.children else None
        palette = QGuiApplication.palette()
        if role == Qt.ItemDataRole.ForegroundRole:
            if key == COL_STATUS and item.status in _PROBLEMS:
                return style.status_color(item.status, palette)
            return style.dim_color(palette) if self._dimmed(item) else None
        if role == Qt.ItemDataRole.FontRole:
            parent_name = bool(node.children) and key in (COL_ORIGINAL, COL_TRANSFORMED)
            if self._dimmed(item) or parent_name:
                font = QFont()
                if parent_name:
                    font.setWeight(QFont.Weight.DemiBold)
                if self._dimmed(item):
                    font.setItalic(True)
                    font.setStrikeOut(item.ignored and key in (COL_ORIGINAL, COL_TRANSFORMED))
                return font
            return None
        if role == Qt.ItemDataRole.DecorationRole and key == COL_ORIGINAL:
            return file_icon(item.source, item.is_dir)
        if role == Qt.ItemDataRole.DecorationRole and key == COL_TRANSFORMED:
            return state_icon_for(item)
        if role == Qt.ItemDataRole.DecorationRole and key == COL_STATUS:
            screen = QGuiApplication.primaryScreen()
            ratio = screen.devicePixelRatio() if screen else 2.0
            return style.status_pixmap(style.status_color(item.status, palette), ratio)
        return None

    def _group_data(self, node: _Node, key: str, role: int):
        """Cells of a folder row: folder name (and the name it takes when renamed), file badge."""
        group = node.group
        assert group is not None
        name = node.item.source.name
        target = node.item.target_path
        renamed = target.name if target is not None and target != node.item.source else name
        if role == SortRole:
            if key == COL_ADDED:  # never an int Qt cannot hold (it would leave an OverflowError pending)
                added = valid_added(group.added)
                return -1 if added is None else added
            return name.casefold() if key in (COL_ORIGINAL, COL_TRANSFORMED) else ""
        if role == Qt.ItemDataRole.DisplayRole:
            if key == COL_ORIGINAL:
                return name
            if key == COL_TRANSFORMED:
                return renamed
            if key == COL_ADDED:
                return added_text(group.added)
            return None
        if role == Qt.ItemDataRole.CheckStateRole:
            return self._check_state_of_nodes([node]) if key == COL_ORIGINAL else None
        if role == LinkedCountRole:
            return group.files if key == COL_ORIGINAL else 0
        if role == Qt.ItemDataRole.ToolTipRole:
            text = added_text(group.added, long=True) if key == COL_ADDED else None
            if text is not None:
                return f"{text}\n{ADDED_TOOLTIP}"
            return "\n".join([f"Folder: {node.item.source}",
                              f"{group.files} file{'s' if group.files != 1 else ''}"])
        if role == Qt.ItemDataRole.BackgroundRole:
            return style.parent_tint(style.current_theme())
        if role == Qt.ItemDataRole.FontRole and key in (COL_ORIGINAL, COL_TRANSFORMED):
            font = QFont()
            font.setWeight(QFont.Weight.Bold)
            return font
        if role == Qt.ItemDataRole.DecorationRole and key == COL_ORIGINAL:
            return file_icon(node.item.source, True)
        if role == ItemRole:
            return node.item
        return None

    # -- transformed name: where the file goes, relative to the folder row it sits in ---------------
    def _dir_moves(self) -> dict[Path, Path]:
        if self._moves is None:
            self._moves = {i.source: i.target_path for i in self.session.items  # type: ignore[misc]
                           if i.is_dir and i.target_path is not None and i.target_path != i.source}
        return self._moves

    def _carried(self, path: Path) -> Path:
        """``path`` after the folders renamed or moved above it."""
        moves = self._dir_moves()
        out = path
        if moves:
            for ancestor in path.parents:
                new = moves.get(ancestor)
                if new is not None:
                    out = new / path.relative_to(ancestor)
        return out

    def transformed_text(self, item: MediaItem) -> str:
        """Final name, with the sub-folders it goes into (``Show - Saison 1/Show - S01E06.mkv``)."""
        target = item.target_path
        if target is None:
            return item.final_name
        base = self._carried(item.source.parent)
        try:
            return self._carried(target).relative_to(base).as_posix()
        except ValueError:
            return item.final_name

    @staticmethod
    def _display(item: MediaItem, key: str) -> str | None:
        if key == COL_ORIGINAL:
            return item.source.name
        if key == COL_TRANSFORMED:
            return item.final_name
        if key == COL_CONTENT:
            return content_label(item)
        if key == COL_STATUS:
            return IGNORED_LABEL if item.ignored else status_label(item.status)
        if key == COL_CONFIDENCE:
            return confidence_label(item.confidence)
        if key == COL_WARNINGS:
            count = len(item.warnings) + len(item.errors)
            return str(count) if count else ""
        if key == COL_ADDED:
            return added_text(item.added)
        return None

    @staticmethod
    def _tooltip(item: MediaItem, key: str, node: _Node | None = None) -> str | None:
        """Same tooltip on the whole row: problems first, then full source and target names."""
        if key == COL_ADDED:
            text = added_text(item.added, long=True)
            return None if text is None else f"{text}\n{ADDED_TOOLTIP}"
        if item.ignored and key in (COL_ORIGINAL, COL_TRANSFORMED, COL_STATUS):
            return IGNORED_TOOLTIP
        if key == COL_CONFIDENCE:
            return f"{round(item.confidence * 100)}%"
        lines = problem_lines(item)
        if lines and key == COL_TRANSFORMED:
            lines = lines[1:]  # the reasons come first under the warning icon
        if lines:
            lines.append("")
        lines += [f"Source: {item.source}", f"Target: {target_path_of(item)}"]
        if node is not None and node.children:
            lines.append(f"Linked: {linked_summary(node)}")
        return "\n".join(lines)

    @staticmethod
    def _sort_value(item: MediaItem, key: str):
        if key == COL_ORIGINAL:
            return item.source.name.casefold()
        if key == COL_TRANSFORMED:
            return item.final_name.casefold()
        if key == COL_CONTENT:
            return content_label(item).casefold()
        if key == COL_STATUS:
            return _STATUS_ORDER.get(item.status, len(_STATUS_ORDER))
        if key == COL_CONFIDENCE:
            return item.confidence
        if key == COL_ADDED:  # never an int Qt cannot hold (it would leave an OverflowError pending)
            added = valid_added(item.added)
            return -1 if added is None else added
        return len(item.warnings) + len(item.errors)


SOURCE_DROPS = "drops"
SOURCE_ALL = "all"
SOURCE_SHORTCUT = "shortcut"


def origin_matches(kind: str | None, path: str | None, origin: str | None, pinned: bool = False) -> bool:
    """Is an item of origin ``origin`` part of the source ``(kind, path)``? (``kind`` None: everything)

    ``drops``: dropped or added items (no origin); ``all``: every item that came from a shortcut;
    ``shortcut``: the items of that shortcut only. ``pinned``: a shortcut item that a drop re-listed
    (``Session.drop_pins``): Drops shows it too.
    """
    if kind == SOURCE_DROPS:
        return origin is None or pinned
    if kind == SOURCE_ALL:
        return origin is not None
    if kind == SOURCE_SHORTCUT:
        return origin is not None and origin == path
    return True


def path_is_under(path: Path, base: Path) -> bool:
    """``path`` is ``base`` or inside it (both made absolute)."""
    path = Path(path).expanduser().absolute()
    return path == base or base in path.parents


class ItemFilterProxy(QSortFilterProxyModel):
    """Filters the tree by text (own or an ancestor's name), type bucket and status bucket."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._text = ""
        self._type = "all"
        self._status = "all"
        self._path: Path | None = None
        self._source: tuple[str | None, str | None] = (None, None)
        self.setSortRole(SortRole)
        self.setDynamicSortFilter(True)
        self.setRecursiveFilteringEnabled(True)  # a parent stays when one of its children matches

    def set_text_filter(self, text: str) -> None:
        self.beginFilterChange()
        self._text = text.strip().casefold()
        self.endFilterChange()

    def set_type_filter(self, key: str) -> None:
        self.beginFilterChange()
        self._type = key
        self.endFilterChange()

    def set_status_filter(self, key: str) -> None:
        self.beginFilterChange()
        self._status = key
        self.endFilterChange()

    def set_path_filter(self, path: Path | None) -> None:
        """Keep only the items at or under ``path`` (absolute comparison); None: no restriction."""
        self.beginFilterChange()
        self._path = None if path is None else Path(path).expanduser().absolute()
        self.endFilterChange()

    def set_source_filter(self, kind: str | None, path: str | None = None) -> None:
        """Keep only the items of a source (``drops``, ``all`` or one ``shortcut``); None: no restriction."""
        self.beginFilterChange()
        self._source = (kind, str(Path(path)) if path else None)
        self.endFilterChange()

    def _pins(self) -> set[str]:
        model = self.sourceModel()
        session = getattr(model, "session", None)
        return session.drop_pins if session is not None else set()

    def _text_matches(self, item: MediaItem) -> bool:
        return self._text in item.source.name.casefold() or self._text in item.final_name.casefold()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex | QPersistentModelIndex) -> bool:
        model = self.sourceModel()
        index = model.index(source_row, 0, source_parent)
        if isinstance(model, FileTreeModel) and model.group_id(index) is not None:
            # a virtual show/season row stays while one of its rows is accepted
            return any(self.filterAcceptsRow(r, index) for r in range(model.rowCount(index)))
        item = model.node_item(index) if isinstance(model, FileTreeModel) else None
        if item is None:
            return True
        if self._text:
            chain, probe = [item], source_parent
            while probe.isValid():
                chain.append(model.node_item(probe) or probe.data(ItemRole))  # a group row: its folder name
                probe = probe.parent()
            if not any(self._text_matches(i) for i in chain):
                return False
        if self._source[0] is not None and not origin_matches(*self._source, item.origin, item.id in self._pins()):
            return False
        if self._path is not None and not path_is_under(item.source, self._path):
            return False
        if self._type == "linked":
            in_folder = isinstance(model, FileTreeModel) and model.group_id(source_parent) is not None
            if not (model.rowCount(index) or (source_parent.isValid() and not in_folder)):
                return False
        elif self._type != "all" and type_filter_key(item) != self._type:
            return False
        if self._status == "ignored":
            return item.ignored
        if self._status == "excluded" and item.ignored:
            return False
        return not (self._status != "all"
                    and item.status not in _STATUS_FILTER_SETS.get(self._status, set()))


# -- folders list ----------------------------------------------------------------------------

FOLDER_COLUMNS = [COL_ORIGINAL, COL_TRANSFORMED]
_DASH = "—"


class FolderTableModel(QAbstractTableModel):
    """Folders that will be renamed, then the folders that will be created (virtual rows)."""

    edited = Signal()
    #: the selection (check boxes) changed: the Apply count must be recomputed
    checks_changed = Signal()
    #: deferred mode: (item id, name) typed by the user, re-analysed by the worker
    name_requested = Signal(str, object)

    def __init__(self, session: Session, parent=None) -> None:
        super().__init__(parent)
        self.session = session
        self._deferred = False
        self._rows: list[FolderRow] = []
        self._editable = True
        self._checks: dict[str, bool] = {}  # folder item id -> checked (checkable folders only)
        self._check_overlay: dict[Path, bool] = {}  # source path -> displayed check while a task runs
        self._check_sink: Callable[[list[Path], bool, bool], None] | None = None
        self._bases: dict[Path, Path] = {}  # created folder -> nearest folder that already exists
        self.reset()

    def set_deferred(self, deferred: bool) -> None:
        """Deferred mode: name edits are requested through a signal; the plan is never run here."""
        self._deferred = deferred

    @staticmethod
    def columns() -> list[str]:
        return list(FOLDER_COLUMNS)

    def reset(self) -> None:
        self.beginResetModel()
        self._rows = self.session.folder_rows()
        self._bases = self._existing_bases(self._rows)
        self._load_checks()
        self.endResetModel()

    @staticmethod
    def _existing_bases(rows: list[FolderRow]) -> dict[Path, Path]:
        """Nearest existing ancestor of each folder to create, without touching the disk.

        The plan lists every missing folder, so the first ancestor that is not among them exists.
        """
        created = {r.path for r in rows if r.virtual}
        bases: dict[Path, Path] = {}
        for path in created:
            base = path.parent
            while base in created and base != base.parent:
                base = base.parent
            bases[path] = base
        return bases

    def _load_checks(self) -> None:
        session = self.session
        by_id = session.item_map()
        dependents = session.dependents_by_folder(by_id)
        self._checks = {
            row.item.id: session.is_checked(row.item, by_id, dependents=dependents)
            for row in self._rows
            if row.item is not None and not row.virtual and session.is_checkable(row.item, by_id)}

    def check_state_of_rows(self, rows: list[FolderRow]) -> Qt.CheckState | None:
        """Tri-state of ``rows`` (None when none of them has a check box)."""
        return to_check_state([self._shown_check(r) for r in rows
                               if r.item is not None and r.item.id in self._checks])

    def _shown_check(self, row: FolderRow) -> bool:
        assert row.item is not None
        return self._check_overlay.get(row.item.source, self._checks[row.item.id])

    def set_check_queue(self, overlay: dict[Path, bool],
                        sink: Callable[[list[Path], bool, bool], None] | None) -> None:
        """Same contract as ``FileTreeModel.set_check_queue``."""
        self._check_overlay = overlay
        self._check_sink = sink

    def set_rows_checked(self, rows: list[FolderRow], value: bool) -> None:
        if self._check_sink is not None:  # a task runs: shown now, given to the session when it ends
            hit = [r for r in rows if r.item is not None and r.item.id in self._checks]
            if hit:
                paths = [r.item.source for r in hit if r.item is not None]
                self._check_overlay.update(dict.fromkeys(paths, value))
                self._check_sink(paths, value, True)
                self.refresh_checks()
                self.checks_changed.emit()
            return
        self.session.set_checked([r.item for r in rows if r.item is not None], value)
        self.refresh_checks()
        self.checks_changed.emit()

    def refresh_checks(self) -> None:
        if self._check_sink is None:  # while a task runs the session is the worker's: the overlay shows
            self._load_checks()
        if self._rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, 0),
                                  [Qt.ItemDataRole.CheckStateRole])

    def set_editable(self, editable: bool) -> None:
        self._editable = editable

    def row_at(self, row: int) -> FolderRow:
        return self._rows[row]

    def transformed_text(self, row: FolderRow) -> str:
        """Target path relative to the parent folder (virtual rows: below the nearest existing folder)."""
        if row.virtual:
            return relative_label(row.path, self._bases.get(row.path, row.path.parent))
        return relative_label(row.target or row.path, row.path.parent)

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(FOLDER_COLUMNS)

    def headerData(self, section: int, orientation: Qt.Orientation,
                   role: int = Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return HEADERS[FOLDER_COLUMNS[section]]
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.TextAlignmentRole:
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return None

    def flags(self, index: QModelIndex | QPersistentModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        row = self._rows[index.row()]
        if self._editable and FOLDER_COLUMNS[index.column()] == COL_TRANSFORMED and not row.virtual \
                and row.item is not None:
            flags |= Qt.ItemFlag.ItemIsEditable
        if (self._editable or self._check_sink is not None) and FOLDER_COLUMNS[index.column()] == COL_ORIGINAL \
                and row.item is not None and row.item.id in self._checks:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def setData(self, index: QModelIndex | QPersistentModelIndex, value,
                role: int = Qt.ItemDataRole.EditRole) -> bool:
        if not index.isValid():
            return False
        if role == Qt.ItemDataRole.CheckStateRole:
            if not self.flags(index) & Qt.ItemFlag.ItemIsUserCheckable:
                return False
            self.set_rows_checked([self._rows[index.row()]], is_checked_value(value))
            return True
        if role != Qt.ItemDataRole.EditRole:
            return False
        if not self.flags(index) & Qt.ItemFlag.ItemIsEditable:
            return False
        row = self._rows[index.row()]
        text = str(value or "").strip()
        if text == self.transformed_text(row):
            return False
        self.set_user_name(row.item, text or None)
        return True

    def set_user_name(self, item: MediaItem, name: str | None) -> bool:
        if not self._editable:
            return False
        if self._deferred:  # shown now; the worker re-analyses, the list is rebuilt when it is done
            self.session.preview_user_name(item.id, name)
            if self._rows:
                self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, len(FOLDER_COLUMNS) - 1))
            self.name_requested.emit(item.id, name)
            self.edited.emit()
            return True
        self.session.set_user_name(item.id, name)
        self.session.refresh_plan()
        QTimer.singleShot(0, self.reset)  # the list of folders may have changed
        self.edited.emit()
        return True

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        key = FOLDER_COLUMNS[index.column()]
        if role == ItemRole:
            return row
        if role == Qt.ItemDataRole.CheckStateRole:
            if key != COL_ORIGINAL or row.item is None or row.item.id not in self._checks:
                return None
            return Qt.CheckState.Checked if self._shown_check(row) else Qt.CheckState.Unchecked
        if role in (Qt.ItemDataRole.DisplayRole, SortRole):
            text = (row.path.name if not row.virtual else _DASH) if key == COL_ORIGINAL \
                else self.transformed_text(row)
            return text.casefold() if role == SortRole else text
        if role == Qt.ItemDataRole.EditRole and key == COL_TRANSFORMED:
            return self.transformed_text(row)
        if role == Qt.ItemDataRole.DecorationRole:
            if key == COL_ORIGINAL:
                return file_icon(row.path, True)
            if row.item is not None:
                return state_icon_for(row.item)
            return None
        if role == Qt.ItemDataRole.ToolTipRole:
            if row.virtual:
                return f"New folder: {row.path}"
            return f"Source: {row.path}\nTarget: {row.target}"
        if role == Qt.ItemDataRole.ForegroundRole and row.virtual:
            return style.dim_color(QGuiApplication.palette())
        return None


class FolderFilterProxy(QSortFilterProxyModel):
    """Text and path filters over the folders list."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._text = ""
        self._path: Path | None = None
        self._source: tuple[str | None, str | None] = (None, None)
        self.setSortRole(SortRole)
        self.setDynamicSortFilter(True)

    def set_text_filter(self, text: str) -> None:
        self.beginFilterChange()
        self._text = text.strip().casefold()
        self.endFilterChange()

    def set_source_filter(self, kind: str | None, path: str | None = None) -> None:
        self.beginFilterChange()
        self._source = (kind, str(Path(path)) if path else None)
        self.endFilterChange()

    def set_path_filter(self, path: Path | None) -> None:
        self.beginFilterChange()
        self._path = None if path is None else Path(path).expanduser().absolute()
        self.endFilterChange()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex | QPersistentModelIndex) -> bool:
        model = self.sourceModel()
        if self._source[0] is not None and isinstance(model, FolderTableModel):
            row = model.row_at(source_row)
            pinned = row.item is not None and row.item.id in model.session.drop_pins
            if not origin_matches(*self._source, row.origin, pinned):
                return False
        if self._path is not None and isinstance(model, FolderTableModel):
            row = model.row_at(source_row)
            if not any(p is not None and path_is_under(p, self._path) for p in (row.path, row.target)):
                return False
        if not self._text:
            return True
        return any(self._text in str(model.index(source_row, c).data(SortRole) or "")
                   for c in range(model.columnCount()))
