"""Qt table model over a Session's primary items, and its filter proxy.

The model only presents and forwards edits to the Session: no business logic lives here.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    QSortFilterProxyModel,
    Qt,
)
from PySide6.QtGui import QFont, QGuiApplication

from cleanname.core.models import ExtraCategory, FileRole, ItemStatus, MediaItem, MediaType, Mode
from cleanname.core.session import Session
from cleanname.ui import style

ItemRole = Qt.ItemDataRole.UserRole + 1
SortRole = Qt.ItemDataRole.UserRole + 2

COL_INCLUDE = "include"
COL_ORIGINAL = "original"
COL_TRANSFORMED = "transformed"
COL_TYPE = "type"
COL_STATUS = "status"
COL_CONFIDENCE = "confidence"
COL_DESTINATION = "destination"
COL_LINKED = "linked"
COL_WARNINGS = "warnings"

HEADERS = {
    COL_INCLUDE: "",
    COL_ORIGINAL: "Original name",
    COL_TRANSFORMED: "Transformed name",
    COL_TYPE: "Type",
    COL_STATUS: "Status",
    COL_CONFIDENCE: "Confidence",
    COL_DESTINATION: "Destination",
    COL_LINKED: "Linked",
    COL_WARNINGS: "Warnings",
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
}
_STATUS_ORDER = {s: n for n, s in enumerate(STATUS_LABELS)}

_CATEGORY_LABELS = {
    ExtraCategory.BEHINDTHESCENES: "Behind the scenes",
    ExtraCategory.DELETED: "Deleted scene",
    ExtraCategory.FEATURETTE: "Featurette",
    ExtraCategory.INTERVIEW: "Interview",
    ExtraCategory.SCENE: "Scene",
    ExtraCategory.SHORT: "Short",
    ExtraCategory.TRAILER: "Trailer",
    ExtraCategory.OTHER: "Other",
}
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
    ("All", "all"), ("Movies", "movies"), ("Episodes", "episodes"),
    ("Season packs", "season_packs"), ("Extras", "extras"), ("Subtitles", "subtitles"),
    ("Other", "other"),
]
STATUS_FILTERS = [
    ("All", "all"), ("Ready", "ready"), ("Needs review", "review"),
    ("Conflicts & errors", "problems"), ("Unchanged", "unchanged"), ("Excluded", "excluded"),
]
_STATUS_FILTER_SETS = {
    "ready": {ItemStatus.READY},
    "review": {ItemStatus.REVIEW},
    "problems": {ItemStatus.CONFLICT, ItemStatus.ERROR, ItemStatus.FAILED},
    "unchanged": {ItemStatus.UNCHANGED},
    "excluded": {ItemStatus.EXCLUDED},
}


# -- presentation helpers (pure) -------------------------------------------------------------

def status_label(status: ItemStatus) -> str:
    return STATUS_LABELS.get(status, status.value.capitalize())


def type_label(item: MediaItem) -> str:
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


def confidence_label(value: float) -> str:
    if value >= 0.8:
        return "High"
    return "Medium" if value >= 0.6 else "Low"


def destination_path(item: MediaItem, mode: Mode) -> Path:
    """Full path the item would end up at (its source path when nothing changes)."""
    if mode is Mode.ORGANIZE:
        if item.target_path is None:
            return item.source
        return item.target_path.parent / item.final_name
    return item.source.parent / item.final_name


class ItemTableModel(QAbstractTableModel):
    """Rows are ``session.primary_items()``; sidecars are shown through the Linked column."""

    def __init__(self, session: Session, parent=None) -> None:
        super().__init__(parent)
        self.session = session
        self._rows: list[MediaItem] = []
        self._row_of: dict[str, int] = {}
        self._editable = True
        self._columns: list[str] = []
        self.reset()

    # -- structure ---------------------------------------------------------------------------
    def _compute_columns(self) -> list[str]:
        cols = [COL_INCLUDE, COL_ORIGINAL, COL_TRANSFORMED, COL_TYPE, COL_STATUS, COL_CONFIDENCE]
        if self.session.mode is Mode.ORGANIZE:
            cols.append(COL_DESTINATION)
        return cols + [COL_LINKED, COL_WARNINGS]

    def columns(self) -> list[str]:
        return list(self._columns)

    def column_key(self, column: int) -> str:
        return self._columns[column]

    def column_of(self, key: str) -> int:
        return self._columns.index(key) if key in self._columns else -1

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._columns)

    def item_at(self, row: int) -> MediaItem:
        return self._rows[row]

    def row_of(self, item: MediaItem) -> int:
        """Row of the item, or of its parent when it is a linked sidecar; -1 if absent."""
        return self._row_of.get(item.parent_id or item.id, self._row_of.get(item.id, -1))

    def set_editable(self, editable: bool) -> None:
        """Enable/disable editing and checking (disabled while an analysis runs)."""
        if editable != self._editable:
            self._editable = editable
            if self._rows:
                self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1,
                                      len(self._columns) - 1), [Qt.ItemDataRole.CheckStateRole])

    # -- refresh -----------------------------------------------------------------------------
    def reset(self) -> None:
        """Rebuild rows and columns from the session."""
        self.beginResetModel()
        self._rows = self.session.primary_items()
        self._row_of = {item.id: n for n, item in enumerate(self._rows)}
        self._columns = self._compute_columns()
        self.endResetModel()

    def refresh_items(self, items: list[MediaItem]) -> None:
        """Emit dataChanged for the rows of ``items`` (sidecars map to their video's row)."""
        last = len(self._columns) - 1
        for row in sorted({self.row_of(i) for i in items} - {-1}):
            self.dataChanged.emit(self.index(row, 0), self.index(row, last))

    # -- edits -------------------------------------------------------------------------------
    def set_user_name(self, item: MediaItem, name: str | None) -> bool:
        if not self._editable:
            return False
        self.refresh_items(self.session.set_user_name(item.id, name))
        return True

    def set_included(self, item: MediaItem, value: bool) -> bool:
        if not self._editable:
            return False
        self.session.set_included(item.id, value)
        self.refresh_items([item, *self.session.linked(item)])
        return True

    def remove_items(self, items: list[MediaItem]) -> None:
        self.session.remove([i.id for i in items])
        if not self.session.items:
            self.session.clear()
        self.reset()

    # -- QAbstractItemModel API --------------------------------------------------------------
    def headerData(self, section: int, orientation: Qt.Orientation,
                   role: int = Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return HEADERS[self._columns[section]]
        return None

    def flags(self, index: QModelIndex | QPersistentModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        key = self._columns[index.column()]
        if self._editable and key == COL_INCLUDE:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        elif self._editable and key == COL_TRANSFORMED:
            flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index: QModelIndex | QPersistentModelIndex, value, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if not index.isValid():
            return False
        item = self._rows[index.row()]
        key = self._columns[index.column()]
        if key == COL_TRANSFORMED and role == Qt.ItemDataRole.EditRole:
            text = str(value or "")
            if text.strip() == item.final_name:
                return False
            return self.set_user_name(item, text)
        if key == COL_INCLUDE and role == Qt.ItemDataRole.CheckStateRole:
            checked = getattr(value, "value", value) == Qt.CheckState.Checked.value
            return self.set_included(item, checked)
        return False

    # -- data --------------------------------------------------------------------------------
    def _dimmed(self, item: MediaItem) -> bool:
        return item.status in (ItemStatus.UNCHANGED, ItemStatus.EXCLUDED)

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        item = self._rows[index.row()]
        key = self._columns[index.column()]
        if role == ItemRole:
            return item
        if role == SortRole:
            return self._sort_value(item, key)
        if role == Qt.ItemDataRole.DisplayRole:
            return self._display(item, key)
        if role == Qt.ItemDataRole.EditRole:
            return item.final_name if key == COL_TRANSFORMED else None
        if role == Qt.ItemDataRole.CheckStateRole:
            if key != COL_INCLUDE:
                return None
            return Qt.CheckState.Checked if item.included else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.ToolTipRole:
            return self._tooltip(item, key)
        palette = QGuiApplication.palette()
        if role == Qt.ItemDataRole.ForegroundRole:
            if key == COL_STATUS and item.status in (ItemStatus.REVIEW, ItemStatus.CONFLICT,
                                                     ItemStatus.ERROR, ItemStatus.FAILED):
                return style.status_color(item.status, palette)
            return style.dim_color(palette) if self._dimmed(item) else None
        if role == Qt.ItemDataRole.FontRole:
            if self._dimmed(item):
                font = QFont()
                font.setItalic(True)
                return font
            return None
        if role == Qt.ItemDataRole.DecorationRole and key == COL_STATUS:
            ratio = QGuiApplication.primaryScreen().devicePixelRatio() if QGuiApplication.primaryScreen() else 2.0
            return style.status_pixmap(style.status_color(item.status, palette), ratio)
        return None

    def _display(self, item: MediaItem, key: str) -> str | None:
        if key == COL_ORIGINAL:
            return item.source.name
        if key == COL_TRANSFORMED:
            return item.final_name
        if key == COL_TYPE:
            return type_label(item)
        if key == COL_STATUS:
            return status_label(item.status)
        if key == COL_CONFIDENCE:
            return confidence_label(item.confidence)
        if key == COL_DESTINATION:
            return str(destination_path(item, self.session.mode)) if item.target_path else ""
        if key == COL_LINKED:
            return f"+{len(item.linked_ids)}" if item.linked_ids else ""
        if key == COL_WARNINGS:
            count = len(item.warnings) + len(item.errors)
            return str(count) if count else ""
        return None

    def _tooltip(self, item: MediaItem, key: str) -> str | None:
        if key == COL_CONFIDENCE:
            return f"{round(item.confidence * 100)}%"
        if key == COL_LINKED:
            names = [s.source.name for s in self.session.linked(item)]
            return "\n".join(names) or None
        if key == COL_WARNINGS:
            lines = [f"Error: {e}" for e in item.errors] + [f"Warning: {w}" for w in item.warnings]
            return "\n".join(lines) or None
        if key in (COL_ORIGINAL, COL_TRANSFORMED, COL_DESTINATION):
            return (f"Source: {item.source}\n"
                    f"Target: {destination_path(item, self.session.mode)}")
        return None

    def _sort_value(self, item: MediaItem, key: str):
        if key == COL_INCLUDE:
            return int(item.included)
        if key == COL_ORIGINAL:
            return item.source.name.casefold()
        if key == COL_TRANSFORMED:
            return item.final_name.casefold()
        if key == COL_TYPE:
            return type_label(item).casefold()
        if key == COL_STATUS:
            return _STATUS_ORDER.get(item.status, len(_STATUS_ORDER))
        if key == COL_CONFIDENCE:
            return item.confidence
        if key == COL_DESTINATION:
            return str(destination_path(item, self.session.mode)).casefold() if item.target_path else ""
        if key == COL_LINKED:
            return len(item.linked_ids)
        return len(item.warnings) + len(item.errors)


class ItemFilterProxy(QSortFilterProxyModel):
    """Filters by text (original or transformed name), type bucket and status bucket."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._text = ""
        self._type = "all"
        self._status = "all"
        self.setSortRole(SortRole)
        self.setDynamicSortFilter(True)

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

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex | QPersistentModelIndex) -> bool:
        model = self.sourceModel()
        if not isinstance(model, ItemTableModel) or source_row >= model.rowCount():
            return True
        item = model.item_at(source_row)
        if self._text and self._text not in item.source.name.casefold() \
                and self._text not in item.final_name.casefold():
            return False
        if self._type != "all" and type_filter_key(item) != self._type:
            return False
        if self._status != "all" and item.status not in _STATUS_FILTER_SETS.get(self._status, set()):
            return False
        return True
