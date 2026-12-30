"""Central data model of CleanName: items, release info, operations and plans."""

from __future__ import annotations

import dataclasses
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any


class Mode(str, Enum):
    CLEAN = "clean"
    RENAME = "rename"
    ORGANIZE = "organize"
    PLEX = "plex"  # in-place Plex organisation: nothing leaves the analysed folder
    CLEANUP = "cleanup"  # junk-file cleanup: quarantine moves or permanent deletes


class FileRole(str, Enum):
    VIDEO = "video"
    SUBTITLE = "subtitle"
    METADATA = "metadata"
    IMAGE = "image"
    FOLDER = "folder"
    OTHER = "other"


class MediaType(str, Enum):
    MOVIE = "movie"
    EPISODE = "episode"
    SEASON_PACK = "season_pack"
    EXTRA = "extra"
    SAMPLE = "sample"
    UNKNOWN = "unknown"


class ExtraCategory(str, Enum):
    BEHINDTHESCENES = "behindthescenes"
    DELETED = "deleted"
    FEATURETTE = "featurette"
    INTERVIEW = "interview"
    SCENE = "scene"
    SHORT = "short"
    TRAILER = "trailer"
    OTHER = "other"

    @property
    def folder_name(self) -> str:
        """Plex folder name for this extra category."""
        return _EXTRA_FOLDERS[self]

    @property
    def suffix(self) -> str:
        """Plex file-name suffix for this extra category."""
        return _EXTRA_SUFFIXES[self]


_EXTRA_FOLDERS: dict[ExtraCategory, str] = {
    ExtraCategory.BEHINDTHESCENES: "Behind The Scenes",
    ExtraCategory.DELETED: "Deleted Scenes",
    ExtraCategory.FEATURETTE: "Featurettes",
    ExtraCategory.INTERVIEW: "Interviews",
    ExtraCategory.SCENE: "Scenes",
    ExtraCategory.SHORT: "Shorts",
    ExtraCategory.TRAILER: "Trailers",
    ExtraCategory.OTHER: "Other",
}

_EXTRA_SUFFIXES: dict[ExtraCategory, str] = {
    ExtraCategory.BEHINDTHESCENES: "-behindthescenes",
    ExtraCategory.DELETED: "-deleted",
    ExtraCategory.FEATURETTE: "-featurette",
    ExtraCategory.INTERVIEW: "-interview",
    ExtraCategory.SCENE: "-scene",
    ExtraCategory.SHORT: "-short",
    ExtraCategory.TRAILER: "-trailer",
    ExtraCategory.OTHER: "-other",
}


class ExtraScope(str, Enum):
    MOVIE = "movie"
    SHOW = "show"
    SEASON = "season"
    EPISODE = "episode"


class ItemStatus(str, Enum):
    PENDING = "pending"
    READY = "ready"
    UNCHANGED = "unchanged"
    REVIEW = "review"
    CONFLICT = "conflict"
    ERROR = "error"
    EXCLUDED = "excluded"
    DONE = "done"
    FAILED = "failed"
    ANALYZING = "analyzing"  # transient: listed while streaming, not analysed yet (never in a session)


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


class OpType(str, Enum):
    RENAME = "rename"
    MOVE = "move"
    MKDIR = "mkdir"
    DELETE = "delete"  # permanent removal of a file (``target`` equals ``source``); never undoable


class OpState(str, Enum):
    PENDING = "pending"
    VALID = "valid"
    BLOCKED = "blocked"
    SKIPPED = "skipped"
    DONE = "done"
    FAILED = "failed"


class ConflictKind(str, Enum):
    TARGET_EXISTS = "target_exists"
    DUPLICATE_TARGET = "duplicate_target"
    SOURCE_MISSING = "source_missing"
    PERMISSION = "permission"
    OUTSIDE_ROOT = "outside_root"
    INVALID_NAME = "invalid_name"
    NAME_TOO_LONG = "name_too_long"
    SYMLINK = "symlink"
    CHANGED_SINCE_PLAN = "changed_since_plan"


def _new_id() -> str:
    return uuid.uuid4().hex


@dataclass(slots=True)
class RuleTrace:
    """One step of the cleaning pipeline: which rule changed what."""

    rule: str
    before: str
    after: str
    detail: str = ""


@dataclass(slots=True)
class ReleaseInfo:
    """Normalised information extracted from a release name."""

    title: str | None = None
    year: int | None = None
    alternative_title: str | None = None
    season: int | None = None
    episodes: list[int] = field(default_factory=list)
    episode_title: str | None = None
    air_date: date | None = None
    is_special: bool = False
    is_complete: bool = False
    part: str | None = None
    edition: str | None = None
    resolution: str | None = None
    source: str | None = None
    video_codec: str | None = None
    hdr: list[str] = field(default_factory=list)
    audio_codecs: list[str] = field(default_factory=list)
    audio_channels: str | None = None
    languages: list[str] = field(default_factory=list)
    subtitle_languages: list[str] = field(default_factory=list)
    release_group: str | None = None
    streaming_service: str | None = None
    country: str | None = None
    other_tags: list[str] = field(default_factory=list)
    provider_ids: dict[str, str] = field(default_factory=dict)
    media_type: MediaType = MediaType.UNKNOWN
    parser: str = ""
    confidence: float = 0.0
    warnings: list[str] = field(default_factory=list)
    traces: list[RuleTrace] = field(default_factory=list)


@dataclass(slots=True)
class SidecarInfo:
    """Language and flags of a subtitle sidecar (flags: forced, sdh, cc)."""

    lang: str | None = None
    flags: list[str] = field(default_factory=list)
    #: artwork suffix kept between the video stem and the extension (``-poster``, ``-fanart-2``)
    suffix: str = ""


@dataclass(slots=True)
class ExtraInfo:
    """Classification of an extra (bonus) file."""

    category: ExtraCategory
    scope: ExtraScope
    confidence: float
    reason: str
    needs_review: bool = False


#: ``MediaItem.added`` of a file whose creation date was read but is no real date (placeholder or garbage):
#: shown as unknown, and not read again by the backfill
NO_DATE = 0
_ADDED_MAX_NS = 4_102_444_800 * 10**9  # 2100-01-01: far inside Qt's signed 64-bit milliseconds


def valid_added(ns: object) -> int | None:
    """``ns`` when it is a plausible creation date in nanoseconds (after 1970, before 2100), else None
    (unknown, NO_DATE or garbage).

    A NAS can report an unset creation date as a value near 1904: negative, or, as macOS hands it over,
    a huge unsigned number (~1.8e19 s). Given to Qt as such, it overflows its signed 64-bit integers.
    Every value that reaches Qt (display, sort, folder aggregate) goes through here.
    """
    if isinstance(ns, bool) or not isinstance(ns, int):
        return None
    return ns if 0 < ns < _ADDED_MAX_NS else None


@dataclass(slots=True)
class MediaItem:
    """A scanned file or folder together with its proposed new name."""

    source: Path
    id: str = field(default_factory=_new_id)
    is_dir: bool = False
    role: FileRole = FileRole.OTHER
    media_type: MediaType = MediaType.UNKNOWN
    release: ReleaseInfo | None = None
    extra: ExtraInfo | None = None
    sidecar: SidecarInfo | None = None
    parent_id: str | None = None
    linked_ids: list[str] = field(default_factory=list)
    proposed_name: str | None = None
    user_name: str | None = None
    target_path: Path | None = None
    included: bool = True
    status: ItemStatus = ItemStatus.PENDING
    confidence: float = 0.0
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    traces: list[RuleTrace] = field(default_factory=list)
    #: analysis boundary (PLEX mode): no target may leave this folder
    scope_root: Path | None = None
    #: user-chosen content type: movie, episode, a Plex extra category or "ignore"
    content_override: str | None = None
    #: media group (a movie or a series) the item belongs to (PLEX mode)
    group_id: str | None = None
    #: size in bytes of a file, read with lstat by the scanner
    size: int | None = None
    #: modification time (ns) of a file, read with lstat by the scanner (None: unknown)
    mtime: int | None = None
    #: creation date (ns, ``st_birthtime``) of a file on its volume: on a NAS, when it arrived in the
    #: folder. Read by the scanner from its own lstat (None: unknown, or a folder)
    added: int | None = None
    #: where the item comes from: None for a dropped or added file/folder, else the path of the
    #: shortcut whose verification listed it
    origin: str | None = None
    #: set by the session: the user ignores this item (or a folder above it): never proposed
    ignored: bool = False
    #: last collection choice of a film, on its main video (plain strings, kept in the analysis cache):
    #: [what it depended on, folder, review, prefix, source, place]
    film: list | None = field(default=None, repr=False, compare=False)

    @property
    def final_name(self) -> str:
        return self.user_name or self.proposed_name or self.source.name


@dataclass(slots=True)
class Conflict:
    kind: ConflictKind
    message: str
    other_op_id: str | None = None
    blocking: bool = True


@dataclass(slots=True)
class Operation:
    """A single filesystem operation (rename, move or mkdir)."""

    source: Path
    target: Path
    op_type: OpType
    id: str = field(default_factory=_new_id)
    media_type: MediaType = MediaType.UNKNOWN
    proposed_name: str = ""
    dirs_to_create: list[Path] = field(default_factory=list)
    associated_op_ids: list[str] = field(default_factory=list)
    depends_on: str | None = None
    item_id: str | None = None
    confidence: float = 0.0
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)
    state: OpState = OpState.PENDING
    selected: bool = True
    reason: str = ""
    #: PLEX mode: the target must stay under this folder (checked on real paths)
    scope_root: Path | None = None
    #: free-form journal metadata (cleanup: level, category, rule, date)
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def is_blocked(self) -> bool:
        return bool(self.errors) or any(c.blocking for c in self.conflicts)


@dataclass(slots=True)
class OperationPlan:
    """An ordered set of operations produced for one mode."""

    mode: Mode
    id: str = field(default_factory=_new_id)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    operations: list[Operation] = field(default_factory=list)
    dirs_to_create: list[Path] = field(default_factory=list)
    #: directories removed with ``rmdir`` when empty after execution, deepest first
    cleanup_dirs: list[Path] = field(default_factory=list)
    #: folders (and their ancestors) that must never be removed: user inputs, library roots
    protected_dirs: list[Path] = field(default_factory=list)
    #: plan-level notes (e.g. operations an undo plan cannot reverse)
    warnings: list[str] = field(default_factory=list)

    def selected_ops(self) -> list[Operation]:
        return [op for op in self.operations if op.selected]

    def blocking_ops(self) -> list[Operation]:
        """Selected operations that are blocked by an error or a blocking conflict."""
        return [op for op in self.selected_ops() if op.is_blocked]

    def summary(self) -> dict[str, int]:
        selected = self.selected_ops()
        return {
            "total": len(self.operations),
            "selected": len(selected),
            "renames": sum(1 for op in selected if op.op_type is OpType.RENAME),
            "moves": sum(1 for op in selected if op.op_type is OpType.MOVE),
            "dirs_to_create": len(self.dirs_to_create),
            "conflicts": sum(len(op.conflicts) for op in selected),
            "warnings": sum(len(op.warnings) for op in selected),
            "blocked": len(self.blocking_ops()),
        }


def to_jsonable(obj: Any) -> Any:
    """Recursively convert models to JSON-serialisable structures."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {str(k.value if isinstance(k, Enum) else k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in obj]
    return obj
