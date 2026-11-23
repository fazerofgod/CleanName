"""Progressive listing: cheap helpers to show a scan and its analysis chunk by chunk (no Qt).

Phase 1 lists the scanned files at once as "Analyzing…" rows (:func:`pending_items`); phase 2
analyses independent chunks (:func:`plan_chunks`) on private copies, so a half-analysed state never
leaks into the session. The result of the full analysis (phase 3) is the only authority.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable
from pathlib import Path

from cleanname.core.classify import file_role
from cleanname.core.config import Settings
from cleanname.core.library import title_key
from cleanname.core.models import FileRole, ItemStatus, MediaItem

#: a scan this big (items) is analysed chunk by chunk; smaller ones go straight to the full analysis
PROGRESSIVE_MIN_ITEMS = 300


def pending_items(items: Iterable[MediaItem], origin: str | None) -> list[MediaItem]:
    """Immutable "Analyzing…" snapshots for scanned files (copies: the originals are analysed later)."""
    rows: list[MediaItem] = []
    for item in items:
        if item.is_dir:
            continue
        snap = copy.deepcopy(item)
        snap.status = ItemStatus.ANALYZING
        snap.included = False
        snap.origin = origin
        rows.append(snap)
    return rows


def _key_of(item: MediaItem, bases: list[Path]) -> tuple[str, str]:
    """(base folder, top-level folder below it); loose files of a base share the chunk ``(base, "")``."""
    for base in bases:
        try:
            parts = item.source.relative_to(base).parts
        except ValueError:
            continue
        if not parts:
            return str(base), ""
        return str(base), parts[0] if (len(parts) > 1 or item.is_dir) else ""
    return str(item.source.parent), ""


def _show_title_key(name: str, files: list[MediaItem], settings: Settings, parser) -> str | None:
    """Cheap key of the show a chunk holds episodes of (folder name first, else its first video)."""
    def episodic(text: str, is_dir: bool) -> str | None:
        rel = parser.parse(text, is_dir=is_dir)
        if rel.title and (rel.season is not None or rel.episodes):
            return title_key(rel.title)
        return None

    if name:
        key = episodic(name, True)
        if key is not None:
            return key
    for item in files:
        if not item.is_dir and file_role(item.source, False, settings) is FileRole.VIDEO:
            return episodic(item.source.stem, False)
    return None


def plan_chunks(items: list[MediaItem], bases: Iterable[Path], settings: Settings,
                parser) -> list[list[MediaItem]]:
    """Independent chunks of ``items``: one per top-level folder under a base (loose files of a base
    together); chunks holding episodes of the same show are merged. Item order is kept inside a chunk."""
    ordered = sorted({Path(b) for b in bases}, key=lambda p: -len(p.parts))
    chunks: dict[tuple[str, str], list[MediaItem]] = {}
    for item in items:
        chunks.setdefault(_key_of(item, ordered), []).append(item)
    merged: dict[object, list[MediaItem]] = {}
    for key, members in chunks.items():
        show = _show_title_key(key[1], members, settings, parser) if key[1] else None
        merged.setdefault(("show", key[0], show) if show is not None else key, []).extend(members)
    return list(merged.values())
