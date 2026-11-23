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
    ExtraCategory, ExtraInfo, ExtraScope, FileRole, ItemStatus, MediaItem, MediaType,
    ReleaseInfo, SidecarInfo, to_jsonable)

log = logging.getLogger(__name__)

CACHE_VERSION = 1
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


def _layout() -> str:
    names = [[f.name for f in dataclasses.fields(c)]
             for c in (MediaItem, ReleaseInfo, ExtraInfo, SidecarInfo)]
    return json.dumps(names)


def config_fingerprint(settings: Settings) -> str:
    """Hash of everything that changes the analysis: naming options, extensions, scan and roots."""
    parts = {name: to_jsonable(getattr(settings, name)) for name in
             ("clean", "naming", "extras", "extensions", "roots", "parsing", "review_threshold")}
    scan = settings.scan
    parts["scan"] = [scan.max_depth, scan.follow_symlinks, scan.include_hidden, list(scan.exclude_patterns)]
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
    release = None
    if d.get("release"):
        r = d["release"]
        kw = _pick(ReleaseInfo, r, ("air_date", "media_type", "traces"))
        release = ReleaseInfo(**kw, media_type=MediaType(r.get("media_type", "unknown")),
                              air_date=date.fromisoformat(r["air_date"]) if r.get("air_date") else None)
    extra = None
    if d.get("extra"):
        e = d["extra"]
        extra = ExtraInfo(**_pick(ExtraInfo, e, ("category", "scope")),
                          category=ExtraCategory(e["category"]), scope=ExtraScope(e["scope"]))
    sidecar = SidecarInfo(**_pick(SidecarInfo, d["sidecar"])) if d.get("sidecar") else None
    rel = d["source"]
    return MediaItem(
        **_pick(MediaItem, d, ("source", "role", "media_type", "release", "extra", "sidecar", "target_path",
                               "status", "scope_root", "traces")),
        source=origin if rel == ROOT_REL else origin / rel,
        role=FileRole(d["role"]), media_type=MediaType(d["media_type"]), release=release, extra=extra,
        sidecar=sidecar, status=ItemStatus(d["status"]),
        target_path=Path(d["target_path"]) if d.get("target_path") else None,
        scope_root=Path(d["scope_root"]) if d.get("scope_root") else None)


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

    def has(self, shortcut: str, fingerprint: str) -> bool:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT fingerprint FROM shortcuts WHERE shortcut=?", (shortcut,)).fetchone()
        return row is not None and row[0] == fingerprint

    def save(self, shortcut: str, fingerprint: str, rows: Iterable[CacheRow]) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM entries WHERE shortcut=?", (shortcut,))
            conn.executemany("INSERT OR REPLACE INTO entries VALUES(?,?,?,?,?,?)",
                             ((shortcut, r.relpath, int(r.is_dir), r.size, r.mtime_ns, r.data) for r in rows))
            conn.execute("INSERT OR REPLACE INTO shortcuts VALUES(?,?,strftime('%s','now'))",
                         (shortcut, fingerprint))

    def load(self, shortcut: str, fingerprint: str) -> list[CacheRow] | None:
        """The rows of a shortcut; None when absent or written under another configuration."""
        if not self.has(shortcut, fingerprint):
            return None
        with closing(self._connect()) as conn:
            return [CacheRow(r[0], bool(r[1]), r[2], r[3], r[4]) for r in conn.execute(
                "SELECT relpath, is_dir, size, mtime_ns, data FROM entries WHERE shortcut=?", (shortcut,))]

    def keys(self, shortcut: str, fingerprint: str) -> dict[str, tuple[bool, int, int]] | None:
        if not self.has(shortcut, fingerprint):
            return None
        with closing(self._connect()) as conn:
            return {r[0]: (bool(r[1]), r[2], r[3]) for r in conn.execute(
                "SELECT relpath, is_dir, size, mtime_ns FROM entries WHERE shortcut=?", (shortcut,))}

    def forget(self, shortcut: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM entries WHERE shortcut=?", (shortcut,))
            conn.execute("DELETE FROM shortcuts WHERE shortcut=?", (shortcut,))
