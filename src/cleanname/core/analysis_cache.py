"""Cache of the analysed content of the shortcuts (``analysis_cache.sqlite``, stdlib, no Qt).

Per shortcut it keeps one row per entry (relative path, mtime, size) and, for the entries that
became items, the serialised :class:`MediaItem` (release included). It is loaded at launch and when
a shortcut is selected, without parsing anything; the library index is then compared with the keys
(:func:`compute_diff`) so that only additions and modified files are analysed again.

The format is versioned. The cache of a shortcut is dropped when the format version, the layout of
the models or the naming configuration (:func:`config_fingerprint`) changed.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from cleanname.core.config import Settings, app_support_dir
from cleanname.core.models import (
    NO_DATE, ExtraCategory, ExtraInfo, ExtraScope, FileRole, ItemStatus, MediaItem, MediaType,
    ReleaseInfo, SidecarInfo, to_jsonable, valid_added)

log = logging.getLogger(__name__)

CACHE_VERSION = 3  # 2: edition tags are read back; 3: films of another year are not bonuses
ROOT_REL = "."  # the shortcut folder itself

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS shortcuts(shortcut TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, saved_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS entries(
    shortcut TEXT NOT NULL, relpath TEXT NOT NULL, is_dir INTEGER NOT NULL, size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL, data TEXT,
    PRIMARY KEY(shortcut, relpath)) WITHOUT ROWID;
"""


def default_cache_path() -> Path:
    return app_support_dir() / "analysis_cache.sqlite"


#: MediaItem fields left out of the layout: adding them must not invalidate existing caches
#: (``added`` is backfilled in the background).
_LAYOUT_EXCLUDED = frozenset({"added"})


def _layout() -> str:
    names = [[f.name for f in dataclasses.fields(c) if f.name not in _LAYOUT_EXCLUDED]
             for c in (MediaItem, ReleaseInfo, ExtraInfo, SidecarInfo)]
    return json.dumps(names)


def config_fingerprint(settings: Settings) -> str:
    """Hash of everything that changes the analysis: naming options, extensions, scan and roots."""
    parts = {name: to_jsonable(getattr(settings, name)) for name in
             ("clean", "naming", "extras", "extensions", "roots", "parsing", "review_threshold")}
    scan = settings.scan
    parts["scan"] = [scan.max_depth, scan.follow_symlinks, scan.include_hidden, list(scan.exclude_patterns)]
    if settings.collections.active:  # off: fingerprints stay what they were before collections
        parts["collections"] = to_jsonable(settings.collections)
    if settings.metadata.online_enabled:  # same: only then does the online cache change names
        from cleanname.core import tmdb  # here: tmdb -> parsing memo -> this module

        parts["metadata"] = [to_jsonable(settings.metadata), tmdb.cache_revision()]
    raw = json.dumps([CACHE_VERSION, _layout(), parts], sort_keys=True)
    return hashlib.sha1(raw.encode()).hexdigest()


@dataclass(slots=True)
class CacheRow:
    relpath: str
    is_dir: bool
    size: int
    mtime_ns: int
    data: str | None = None  # serialised item; None: scanned entry that produced no item


@dataclass(slots=True)
class CacheDiff:
    """Changes of a shortcut since the cache was written (relative paths)."""

    added: list[str]
    changed: list[str]
    removed: list[str]

    @property
    def empty(self) -> bool:
        return not (self.added or self.changed or self.removed)


# -- (de)serialisation --------------------------------------------------------------------------

def release_to_data(release: ReleaseInfo) -> dict[str, Any]:
    """JSON-ready form of a release (rule traces are dropped, as in the item cache)."""
    data = to_jsonable(release)
    data["traces"] = []
    return data


def release_from_data(r: Mapping[str, Any]) -> ReleaseInfo:
    """Inverse of :func:`release_to_data`."""
    kw = _pick(ReleaseInfo, r, ("air_date", "media_type", "traces"))
    return ReleaseInfo(**kw, media_type=MediaType(r.get("media_type", "unknown")),
                       air_date=date.fromisoformat(r["air_date"]) if r.get("air_date") else None)


def item_to_data(item: MediaItem, origin: Path) -> str:
    data = to_jsonable(item)
    data["source"] = _rel(item.source, origin)
    data["traces"] = []
    if data.get("release"):
        data["release"]["traces"] = []
    return json.dumps(data, ensure_ascii=False)


def _rel(path: Path, origin: Path) -> str:
    return ROOT_REL if path == origin else str(path.relative_to(origin))


def _pick(cls: type, data: Mapping[str, Any], skip: Iterable[str] = ()) -> dict[str, Any]:
    skip = set(skip)
    return {f.name: data[f.name] for f in dataclasses.fields(cls) if f.name in data and f.name not in skip}


def item_from_data(text: str, origin: Path) -> MediaItem:
    d = json.loads(text)
    release = release_from_data(d["release"]) if d.get("release") else None
    extra = None
    if d.get("extra"):
        e = d["extra"]
        extra = ExtraInfo(**_pick(ExtraInfo, e, ("category", "scope")),
                          category=ExtraCategory(e["category"]), scope=ExtraScope(e["scope"]))
    sidecar = SidecarInfo(**_pick(SidecarInfo, d["sidecar"])) if d.get("sidecar") else None
    rel = d["source"]
    item = MediaItem(
        **_pick(MediaItem, d, ("source", "role", "media_type", "release", "extra", "sidecar", "target_path",
                               "status", "scope_root", "traces")),
        source=origin if rel == ROOT_REL else origin / rel,
        role=FileRole(d["role"]), media_type=MediaType(d["media_type"]), release=release, extra=extra,
        sidecar=sidecar, status=ItemStatus(d["status"]),
        target_path=Path(d["target_path"]) if d.get("target_path") else None,
        scope_root=Path(d["scope_root"]) if d.get("scope_root") else None)
    if item.added is not None and valid_added(item.added) is None:
        item.added = NO_DATE  # garbage saved by an earlier version (a NAS placeholder date): read, no real date
    return item


def compute_diff(keys: Mapping[str, tuple[bool, int, int]],
                 entries: Mapping[str, tuple[bool, int, int]],
                 accepts: Callable[[str], bool] | None = None) -> CacheDiff:
    """Cache keys vs the library index: additions, modified files (mtime or size), removals.

    ``accepts`` tells whether the scanner would list a path (depth, excluded names): the others are
    never reported as added."""
    added = [r for r in entries if r not in keys and (accepts is None or accepts(r))]
    changed = [r for r, (is_dir, size, mtime) in entries.items()
               if r in keys and not is_dir and not keys[r][0] and (keys[r][1], keys[r][2]) != (size, mtime)]
    removed = [r for r in keys if r not in entries and r != ROOT_REL]
    return CacheDiff(sorted(added), sorted(changed), sorted(removed))


class AnalysisCache:
    """SQLite store; one short-lived connection per call (usable from any thread)."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else default_cache_path()
        self._ready = False

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30)
        if not self._ready:
            conn.executescript(_SCHEMA)
            row = conn.execute("SELECT value FROM meta WHERE key='version'").fetchone()
            if row is not None and row[0] != str(CACHE_VERSION):  # older format: start over
                conn.executescript("DELETE FROM entries; DELETE FROM shortcuts; DELETE FROM meta;")
            conn.execute("INSERT OR REPLACE INTO meta VALUES('version', ?)", (str(CACHE_VERSION),))
            conn.commit()
            self._ready = True
        return conn

    def has(self, shortcut: str, fingerprint: str, *, allow_stale: bool = False) -> bool:
        """Is the shortcut cached under ``fingerprint``? ``allow_stale``: under any configuration."""
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT fingerprint FROM shortcuts WHERE shortcut=?", (shortcut,)).fetchone()
        return row is not None and (allow_stale or row[0] == fingerprint)

    def save(self, shortcut: str, fingerprint: str, rows: Iterable[CacheRow]) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM entries WHERE shortcut=?", (shortcut,))
            conn.executemany("INSERT OR REPLACE INTO entries VALUES(?,?,?,?,?,?)",
                             ((shortcut, r.relpath, int(r.is_dir), r.size, r.mtime_ns, r.data) for r in rows))
            conn.execute("INSERT OR REPLACE INTO shortcuts VALUES(?,?,strftime('%s','now'))",
                         (shortcut, fingerprint))

    def load(self, shortcut: str, fingerprint: str, *, allow_stale: bool = False) -> list[CacheRow] | None:
        """The rows of a shortcut; None when absent or written under another configuration
        (unless ``allow_stale``: the rows are then returned whatever configuration wrote them)."""
        state = self.load_state(shortcut, fingerprint, allow_stale=allow_stale)
        return None if state is None else state[0]

    def load_state(self, shortcut: str, fingerprint: str, *,
                   allow_stale: bool = False) -> tuple[list[CacheRow], bool] | None:
        """(rows, stale) in one read; ``stale``: written under a configuration other than ``fingerprint``."""
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT fingerprint FROM shortcuts WHERE shortcut=?", (shortcut,)).fetchone()
            if row is None or (row[0] != fingerprint and not allow_stale):
                return None
            rows = [CacheRow(r[0], bool(r[1]), r[2], r[3], r[4]) for r in conn.execute(
                "SELECT relpath, is_dir, size, mtime_ns, data FROM entries WHERE shortcut=?", (shortcut,))]
        return rows, row[0] != fingerprint

    def keys(self, shortcut: str, fingerprint: str) -> dict[str, tuple[bool, int, int]] | None:
        if not self.has(shortcut, fingerprint):
            return None
        with closing(self._connect()) as conn:
            return {r[0]: (bool(r[1]), r[2], r[3]) for r in conn.execute(
                "SELECT relpath, is_dir, size, mtime_ns FROM entries WHERE shortcut=?", (shortcut,))}

    def prune(self, keep: Iterable[str]) -> int:
        """Delete the rows of every shortcut not exactly in ``keep``; VACUUM when anything went.
        Returns the number of shortcuts removed."""
        keep_set = set(keep)
        with closing(self._connect()) as conn:
            known = {r[0] for r in conn.execute("SELECT shortcut FROM shortcuts")}
            known |= {r[0] for r in conn.execute("SELECT DISTINCT shortcut FROM entries")}
            drop = sorted(known - keep_set)
            if not drop:
                return 0
            with conn:
                conn.executemany("DELETE FROM entries WHERE shortcut=?", [(k,) for k in drop])
                conn.executemany("DELETE FROM shortcuts WHERE shortcut=?", [(k,) for k in drop])
            conn.execute("VACUUM")
        return len(drop)

    def forget(self, shortcut: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM entries WHERE shortcut=?", (shortcut,))
            conn.execute("DELETE FROM shortcuts WHERE shortcut=?", (shortcut,))
