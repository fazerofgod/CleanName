"""File roles, sample and extra detection, and per-item classification (no disk access)."""

from __future__ import annotations

import copy
import re
from pathlib import Path

from cleanname.core.associations import split_sidecar_suffix
from cleanname.core.config import Settings
from cleanname.core.models import (
    ExtraCategory,
    ExtraInfo,
    ExtraScope,
    FileRole,
    ItemStatus,
    MediaItem,
    MediaType,
    ReleaseInfo,
)
from cleanname.core.normalize import EXTRA_KNOWN_EXTENSIONS, split_extension
from cleanname.core.parsing import ReleaseParser, get_parser

INLINE_EXTRA_RE = re.compile(
    r"-(behindthescenes|deleted|featurette|interview|scene|short|trailer|other)(\d+)?$", re.I
)
SAMPLE_FOLDERS = frozenset({"sample", "samples"})
#: Plex ignores a file named "sample" below this size (bytes)
PLEX_SAMPLE_MAX_BYTES = 300 * 1024 * 1024
#: folders Plex does not scan for extras (lower case)
PLEX_IGNORED_FOLDERS = frozenset({"extras", "samples", "bonus", "bonus disc"})
DISC_IMAGE_EXTENSIONS = frozenset({".iso", ".img", ".dvdmedia"})
DISC_STRUCTURE_FOLDERS = frozenset({"video_ts", "bdmv"})
WARN_SAMPLE_IGNORED = "Ignored by Plex: file named 'sample' under 300 MB"
WARN_FOLDER_IGNORED = (
    "Plex ignores this folder: it will be moved next to the movie with its extra suffix")
WARN_DISC = "Plex does not play disc images/structures"
WARN_PLEXIGNORE = ".plexignore present: Plex may skip this folder"

FOLDER_CATEGORIES: dict[str, ExtraCategory] = {
    "behind the scenes": ExtraCategory.BEHINDTHESCENES,
    "making of": ExtraCategory.BEHINDTHESCENES,
    "deleted scenes": ExtraCategory.DELETED,
    "featurettes": ExtraCategory.FEATURETTE,
    "featurette": ExtraCategory.FEATURETTE,
    "interviews": ExtraCategory.INTERVIEW,
    "scenes": ExtraCategory.SCENE,
    "shorts": ExtraCategory.SHORT,
    "trailers": ExtraCategory.TRAILER,
    "trailer": ExtraCategory.TRAILER,
    "other": ExtraCategory.OTHER,
    "extras": ExtraCategory.OTHER,
    "extra": ExtraCategory.OTHER,
    "bonus": ExtraCategory.OTHER,
    "bonus disc": ExtraCategory.OTHER,
    "bonus features": ExtraCategory.OTHER,
    "special features": ExtraCategory.OTHER,
}
_PLEX_FOLDER_NAMES: frozenset[str] = frozenset(c.folder_name for c in ExtraCategory)

_KEYWORDS: tuple[tuple[str, ExtraCategory], ...] = (
    ("trailer", ExtraCategory.TRAILER),
    ("teaser", ExtraCategory.TRAILER),
    ("featurette", ExtraCategory.FEATURETTE),
    ("making of", ExtraCategory.BEHINDTHESCENES),
    ("behind the scenes", ExtraCategory.BEHINDTHESCENES),
    ("deleted scenes?", ExtraCategory.DELETED),
    ("interview", ExtraCategory.INTERVIEW),
    ("bloopers", ExtraCategory.OTHER),
    ("gag reel", ExtraCategory.OTHER),
    ("outtakes", ExtraCategory.OTHER),
)


def known_extensions(settings: Settings) -> frozenset[str]:
    """All extensions (lower case, no dot) recognised by ``split_extension``."""
    ext = settings.extensions
    configured = {e.lower().lstrip(".") for e in (*ext.video, *ext.subtitle, *ext.metadata, *ext.image)}
    return frozenset(configured | EXTRA_KNOWN_EXTENSIONS)


def role_from_suffix(suffix: str, is_dir: bool, settings: Settings) -> FileRole:
    """Role from an extension (with or without dot, any case)."""
    if is_dir:
        return FileRole.FOLDER
    ext = suffix.lower().lstrip(".")
    cfg = settings.extensions
    for role, exts in (
        (FileRole.VIDEO, cfg.video), (FileRole.SUBTITLE, cfg.subtitle),
        (FileRole.METADATA, cfg.metadata), (FileRole.IMAGE, cfg.image),
    ):
        if ext in {e.lower().lstrip(".") for e in exts}:
            return role
    return FileRole.OTHER


def file_role(path: Path, is_dir: bool, settings: Settings) -> FileRole:
    """Role of ``path`` by its extension (case-insensitive)."""
    return role_from_suffix(path.suffix, is_dir, settings)


def is_sample(path: Path, size: int | None = None) -> bool:
    """True for a lone "sample" token in the stem or a parent folder named Sample(s).

    Plex only ignores a "sample" FILE under 300 MB: with a known ``size`` of 300 MB or more, the
    stem token no longer makes a certain sample (the Sample(s) folder still does).
    """
    if path.parent.name.lower() in SAMPLE_FOLDERS:
        return True
    tokens = re.split(r"[\s._\-\[\]()]+", path.stem.lower())
    return "sample" in tokens and (size is None or size < PLEX_SAMPLE_MAX_BYTES)


def is_disc_structure(path: Path) -> bool:
    """True for a disc image (.iso, .img, .dvdmedia) or a file inside VIDEO_TS / BDMV."""
    return path.suffix.lower() in DISC_IMAGE_EXTENSIONS or any(
        p.name.lower() in DISC_STRUCTURE_FOLDERS for p in path.parents)


def _scope(release: ReleaseInfo | None) -> ExtraScope:
    if release is not None and release.season is not None:
        return ExtraScope.EPISODE if release.episodes else ExtraScope.SEASON
    return ExtraScope.MOVIE


def detect_extra(path: Path, release: ReleaseInfo | None, settings: Settings) -> ExtraInfo | None:
    """Detect an extra from a Plex suffix, a parent folder or a (reviewed) keyword."""
    if not settings.extras.enabled:
        return None
    scope = _scope(release)
    m = INLINE_EXTRA_RE.search(path.stem)
    if m:
        return ExtraInfo(ExtraCategory(m.group(1).lower()), scope, 0.95, f"plex suffix '-{m.group(1).lower()}'")
    folder = path.parent.name
    category = FOLDER_CATEGORIES.get(folder.lower())
    if category is not None:
        conf = 0.9 if folder in _PLEX_FOLDER_NAMES else 0.8
        return ExtraInfo(category, scope, conf, f"parent folder '{folder}'")
    text = re.sub(r"[._\-\[\]()]+", " ", path.stem.lower())
    title = (release.title or "").lower() if release else ""
    for keyword, category in _KEYWORDS:
        pattern = rf"\b{keyword}\b"
        if re.search(pattern, text) and not re.search(pattern, title):
            return ExtraInfo(
                category, scope, 0.5, f"keyword '{keyword}'",
                needs_review=settings.extras.keyword_requires_review,
            )
    return None


def classify_item(item: MediaItem, settings: Settings, parser: ReleaseParser | None = None, *,
                  reuse_release: bool = False) -> None:
    """Fill role, sidecar, release, media type, extra, confidence, warnings and status.

    ``reuse_release``: the item keeps the release it was already parsed into (its file name did not
    change), so the parser is not called again.
    """
    path = item.source
    item.role = file_role(path, item.is_dir, settings)
    stem, _ext = split_extension(path.name, item.is_dir, known_extensions(settings))
    previous = item.release if reuse_release else None
    item.release = None
    item.extra = None
    item.warnings = []
    release: ReleaseInfo | None = None

    def parse(text: str, **kwargs) -> ReleaseInfo:
        if previous is not None:
            return copy.deepcopy(previous)
        return (parser or get_parser(settings.parsing.second_opinion)).parse(text, **kwargs)

    if item.role is FileRole.SUBTITLE:
        base, item.sidecar = split_sidecar_suffix(stem)
        release = parse(base)
    elif item.role in (FileRole.VIDEO, FileRole.FOLDER):
        release = parse(stem, is_dir=item.is_dir)
    item.release = release

    if release is None:  # metadata, images, unknown files: nothing to parse
        if not item.is_dir and is_disc_structure(path):
            item.warnings.append(WARN_DISC)
        item.media_type = MediaType.UNKNOWN
        item.confidence = 1.0
        item.status = ItemStatus.READY
        return

    item.media_type = release.media_type
    item.confidence = release.confidence
    item.warnings = list(release.warnings)
    if not item.is_dir and is_disc_structure(path):
        item.warnings.append(WARN_DISC)
    needs_review = False
    if item.role is FileRole.VIDEO and is_sample(path, item.size):
        if path.parent.name.lower() not in SAMPLE_FOLDERS:
            item.warnings.append(WARN_SAMPLE_IGNORED)
        item.media_type = MediaType.SAMPLE
        item.included = False
        item.status = ItemStatus.EXCLUDED
        return
    if item.role is FileRole.VIDEO:
        extra = detect_extra(path, release, settings)
        if extra is not None:
            item.extra = extra
            item.media_type = MediaType.EXTRA
            item.confidence = extra.confidence
            needs_review = extra.needs_review
            if path.parent.name.casefold() in PLEX_IGNORED_FOLDERS:
                item.warnings.append(WARN_FOLDER_IGNORED)
    low = item.confidence < settings.review_threshold
    item.status = ItemStatus.REVIEW if (low or needs_review) else ItemStatus.READY
