"""File roles, sample and extra detection, and per-item classification (no disk access)."""

from __future__ import annotations

import copy
import re
import unicodedata
from dataclasses import replace
from pathlib import Path

from cleanname.core.associations import split_sidecar_suffix
from cleanname.core.config import Settings
from cleanname.core.formatting import season_dir_number
from cleanname.core.models import (
    ExtraCategory,
    ExtraInfo,
    ExtraScope,
    FileRole,
    ItemStatus,
    MediaItem,
    MediaType,
    ReleaseInfo,
    RuleTrace,
    SidecarInfo,
)
from cleanname.core.normalize import EXTRA_KNOWN_EXTENSIONS, split_extension
from cleanname.core.parsing import ReleaseParser, get_parser

#: ``01 - 02[-E03][ - pt1][ - Title]`` (or dot separated) inside the folder of season 1
_SEASON_STEM_RE = re.compile(
    r"(\d{1,3})( - |\.)(\d{1,3}(?:-E\d{1,3})*)(?:\2(pt\d{1,2})(?![^ .]))?(?:\2(.+))?", re.IGNORECASE)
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

#: multilingual keywords (fr, en, es, de, it), matched on accent-folded lower case text; the first
#: match wins, so specific phrases come before the generic "scene"
_KEYWORDS: tuple[tuple[str, ExtraCategory], ...] = (
    ("trailers?|teasers?|bandes? annonces?", ExtraCategory.TRAILER),
    ("deleted|scenes? coupees?|escenas eliminadas|geschnittene szenen|scene tagliate",
     ExtraCategory.DELETED),
    ("making of|dans les coulisses|coulisses|tournage|behind the scenes",
     ExtraCategory.BEHINDTHESCENES),
    ("featurettes?|documentaires?|documentary|documentaries|reportages?", ExtraCategory.FEATURETTE),
    ("interviews?|entretiens?|entrevues?", ExtraCategory.INTERVIEW),
    ("courts? metrages?|shorts?", ExtraCategory.SHORT),
    ("betisiers?|bloopers?|gag reel|outtakes?|pannes|rates", ExtraCategory.OTHER),
    ("scenes?", ExtraCategory.SCENE),
)
_YEAR_IN_NAME = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")


def _fold(text: str) -> str:
    """Lower case, accents removed, separators turned into single spaces."""
    text = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", " ", text).strip()


def _keyword_extra(path: Path, release: ReleaseInfo | None, scope: ExtraScope,
                   settings: Settings) -> ExtraInfo | None:
    """Keyword in the file name, else in the parent folder name (unless it carries a year, i.e.
    it is a movie folder). A keyword inside the title of the identified film is not an extra."""
    title = _fold(release.title or "") if release else ""
    folder = path.parent.name
    texts = [_fold(path.stem)]
    if not _YEAR_IN_NAME.search(folder):
        texts.append(_fold(folder))
    for text in texts:
        for keyword, category in _KEYWORDS:
            pattern = rf"\b(?:{keyword})\b"
            m = re.search(pattern, text)
            if m and not re.search(pattern, title):
                return ExtraInfo(category, scope, 0.5, f"keyword '{m.group(0)}'",
                                 needs_review=settings.extras.keyword_requires_review)
    return None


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
    return _keyword_extra(path, release, scope, settings)


def _parser_input(item: MediaItem, role: FileRole,
                  exts: frozenset[str]) -> tuple[str, bool, SidecarInfo | None] | None:
    """(text, is_dir, sidecar) given to the release parser for ``item``; None: nothing is parsed."""
    if role not in (FileRole.SUBTITLE, FileRole.VIDEO, FileRole.FOLDER):
        return None
    stem, _ext = split_extension(item.source.name, item.is_dir, exts)
    if role is FileRole.SUBTITLE:
        base, sidecar = split_sidecar_suffix(stem)
        return base, False, sidecar
    return stem, item.is_dir, None


def parser_inputs(item: MediaItem, settings: Settings,
                  exts: frozenset[str] | None = None) -> list[tuple[bool, str]]:
    """The exact ``(is_dir, text)`` the parser receives for ``item`` (what the parse memo is keyed by).

    A subtitle gives its name without the sidecar suffix (never a folder); a video or a folder gives
    its stem; any other role gives nothing. :func:`classify_item` uses the same rule.
    """
    role = file_role(item.source, item.is_dir, settings)
    found = _parser_input(item, role, exts if exts is not None else known_extensions(settings))
    return [] if found is None else [(found[1], found[0])]


def _season_stem_release(path: Path, stem: str, release: ReleaseInfo) -> ReleaseInfo | None:
    """Episode release of a ``N - N[ - Title]`` name whose first number is its season folder's."""
    season = season_dir_number(path.parent.name)
    m = _SEASON_STEM_RE.fullmatch(stem)
    if season is None or m is None or int(m[1]) != season:
        return None
    numbers = [int(n) for n in re.findall(r"\d+", m[3])]
    first, last = numbers[0], numbers[-1]
    title = m[5].replace(".", " ") if m[5] and m[2] == "." else m[5]
    return replace(  # a new object: the parsed one may be shared
        release, title=None, alternative_title=None, year=None, season=season,
        episodes=list(range(first, last + 1)) if last > first else [first], episode_title=title,
        part=m[4], air_date=None, is_special=False, is_complete=False,
        media_type=MediaType.EPISODE, confidence=0.95, warnings=[],
        traces=[RuleTrace("season-folder", stem, f"S{season:02d}E{first:02d}",
                          f"numbered inside '{path.parent.name}'")])


def classify_item(item: MediaItem, settings: Settings, parser: ReleaseParser | None = None, *,
                  reuse_release: bool = False) -> None:
    """Fill role, sidecar, release, media type, extra, confidence, warnings and status.

    ``reuse_release``: the item keeps the release it was already parsed into (its file name did not
    change), so the parser is not called again.
    """
    path = item.source
    item.role = file_role(path, item.is_dir, settings)
    parsed = _parser_input(item, item.role, known_extensions(settings))
    previous = item.release if reuse_release else None
    item.release = None
    item.extra = None
    item.warnings = []
    release: ReleaseInfo | None = None

    def parse(text: str, **kwargs) -> ReleaseInfo:
        if previous is not None:
            return copy.deepcopy(previous)
        return (parser or get_parser(settings.parsing.second_opinion)).parse(text, **kwargs)

    if parsed is not None:
        text, is_dir, sidecar = parsed
        if item.role is FileRole.SUBTITLE:
            item.sidecar = sidecar
            release = parse(text)
        else:
            release = parse(text, is_dir=is_dir)
    numbered = None
    if release is not None and not item.is_dir:
        numbered = _season_stem_release(path, parsed[0], release)
        release = numbered or release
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
        # a numbered episode: words of its title ("The Interview") do not make it an extra
        extra = (detect_extra(path, release, settings)
                 if numbered is None or INLINE_EXTRA_RE.search(path.stem) else None)
        if extra is not None:
            item.extra = extra
            item.media_type = MediaType.EXTRA
            item.confidence = extra.confidence
            needs_review = extra.needs_review
            if path.parent.name.casefold() in PLEX_IGNORED_FOLDERS:
                item.warnings.append(WARN_FOLDER_IGNORED)
    low = item.confidence < settings.review_threshold
    item.status = ItemStatus.REVIEW if (low or needs_review) else ItemStatus.READY
