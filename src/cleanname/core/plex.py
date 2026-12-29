"""Plex path generation: where a movie, episode, extra or sidecar must live (pure, no disk writes)."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from pathlib import Path

from cleanname.core.cleaner import display_title
from cleanname.core.config import LibraryRoots, Settings
from cleanname.core.formatting import (
    apply_word_separator,
    format_episode_stem,
    MAX_PLEX_PARTS,
    format_sidecar_name,
)
from cleanname.core import naming_format as nf
from cleanname.core.library import LibraryEntry, LibraryIndex, LibraryMatch
from cleanname.core.classify import INLINE_EXTRA_RE
from cleanname.core.models import (
    ExtraCategory,
    ExtraInfo,
    ExtraScope,
    FileRole,
    MediaItem,
    MediaType,
    ReleaseInfo,
    RuleTrace,
)
from cleanname.core.normalize import (
    apply_title_case,
    collapse_spaces,
    normalize_separators,
    sanitize_component,
    truncate_name,
)
from cleanname.core.tokens import classify_token

YEAR_DELTA = -0.1
INHERIT_DELTA = -0.1

_DEFAULT_EXTRA_NAMES: dict[ExtraCategory, str] = {
    ExtraCategory.TRAILER: "Trailer",
    ExtraCategory.FEATURETTE: "Featurette",
    ExtraCategory.DELETED: "Deleted Scene",
    ExtraCategory.BEHINDTHESCENES: "Behind the Scenes",
    ExtraCategory.INTERVIEW: "Interview",
    ExtraCategory.SCENE: "Scene",
    ExtraCategory.SHORT: "Short",
    ExtraCategory.OTHER: "Other",
}
_EPISODE_CODE = re.compile(r"\bS\d{1,3}\s?E\d{1,3}(?:\s?-?\s?E\d{1,3})?\b", re.I)
_SEASON_WORD = re.compile(r"\bSeason\s*\d{1,3}\b", re.I)
_YEAR = re.compile(r"\(?\b(?:19|20)\d{2}\b\)?")


@dataclass(slots=True)
class PlexTarget:
    """Destination of one file: ``root / *folders / filename``."""

    root: Path
    folders: list[str] = field(default_factory=list)
    filename: str | None = None
    warnings: list[str] = field(default_factory=list)
    traces: list[RuleTrace] = field(default_factory=list)
    needs_review: bool = False
    error: str | None = None
    confidence_delta: float = 0.0

    @property
    def path(self) -> Path | None:
        """Full target path, or None when the target is in error."""
        if self.error is not None or self.filename is None:
            return None
        return self.root.joinpath(*self.folders, self.filename)

    @property
    def folder_paths(self) -> list[Path]:
        """Cumulative folders from ``root/folder1`` down to the file's parent."""
        out: list[Path] = []
        current = self.root
        for folder in self.folders:
            current = current / folder
            out.append(current)
        return out


@dataclass(slots=True)
class _Resolved:
    """Folder, title and year chosen for a movie or show."""

    folder: str
    title: str
    year: int | None
    existing: bool = False  # the folder is one the library already holds
    parent: str | None = None  # collection folder of the existing one


def _fail(root: Path, message: str, review: bool = False) -> PlexTarget:
    return PlexTarget(root, error=message, needs_review=review)


def _safe(name: str, settings: Settings) -> str:
    clean = settings.clean
    safe = sanitize_component(name, portable=clean.portable_names,
                              colon_replacement=clean.colon_replacement)
    return apply_word_separator(safe, clean.word_separator)


def _place(res: _Resolved, collection: str | None, prefix: str | None) -> list[str]:
    """Film folder, below its collection. An existing library folder stays where it is."""
    if res.existing:
        return [res.parent, res.folder] if res.parent else [res.folder]
    if collection is None:
        return [res.folder]
    name = res.folder
    if prefix:
        name, _ = truncate_name(f"{prefix} - {name}", "")
    return [collection, name]


def _file_name(stem: str, ext: str, settings: Settings, target: PlexTarget) -> str:
    safe = _safe(stem, settings)
    safe, truncated = truncate_name(safe, ext)
    if truncated:
        target.warnings.append("file name truncated to fit 255 bytes")
    return safe + ext


def _resolve(
    match: LibraryMatch, release: ReleaseInfo, title: str, kind: str, target: PlexTarget,
    settings: Settings,
) -> _Resolved:
    """Pick folder/title/year from a library match, or build a new folder name."""
    if match.kind in ("exact", "unique") and match.entry is not None:
        entry: LibraryEntry = match.entry
        target.traces.append(RuleTrace(
            "library-match", title, entry.folder_name, f"{kind} {match.kind}: existing folder reused"))
        return _Resolved(entry.folder_name, entry.title, entry.year, existing=True, parent=entry.parent)
    if match.kind == "ambiguous":
        names = ", ".join(repr(c.folder_name) for c in match.candidates)
        target.needs_review = True
        target.warnings.append(f"ambiguous {kind} folder, candidates: {names}")
    fields = nf.fields_for(title, release.year, ids=release.provider_ids)
    folder = _safe(nf.render_kind(
        settings.naming, "movie_folder" if kind == "movie" else "series_folder", fields), settings)
    return _Resolved(folder, title, release.year)


def _season_folder(res: _Resolved, season: int, settings: Settings) -> str:
    """Season folder name from the season format (and the show it belongs to)."""
    return nf.season_folder_name(
        settings.naming, nf.fields_for(res.title, res.year, season=season), settings.clean)


def _episode_stem(
    res: _Resolved, season: int | None, episodes: list[int], settings: Settings, *,
    episode_title: str | None = None, air_date=None, part: str | None = None,  # noqa: ANN001
    release: ReleaseInfo | None = None,
) -> str:
    """Episode stem from the format; dates and season-less episodes keep the fixed Plex form."""
    if season is None or not episodes:
        return format_episode_stem(res.title, res.year, season, episodes,
                                   episode_title=episode_title, air_date=air_date, part=part)
    fields = nf.fields_for(
        res.title, res.year, season=season, episodes=episodes, episode_title=episode_title,
        ids=release.provider_ids if release else None,
        resolution=release.resolution if release else None,
        source=release.source if release else None,
        languages=release.languages if release else None)
    return nf.episode_stem(settings.naming, fields, part=part)


def _cased(release: ReleaseInfo, settings: Settings) -> ReleaseInfo:
    return display_title(copy.copy(release), settings)


def _movie_folder(
    release: ReleaseInfo, library: LibraryIndex, settings: Settings, target: PlexTarget,
) -> _Resolved | None:
    if not release.title:
        return None
    match = library.match_movie(release.title, release.year)
    return _resolve(match, release, release.title, "movie", target, settings)


def _show_folder(
    release: ReleaseInfo, library: LibraryIndex, settings: Settings, target: PlexTarget,
) -> _Resolved | None:
    if not release.title:
        return None
    match = library.match_show(release.title, release.year)
    return _resolve(match, release, release.title, "show", target, settings)


def _part_warning(part: str | None, target: PlexTarget) -> None:
    if part and part.isdigit() and int(part) > MAX_PLEX_PARTS:
        target.warnings.append(f"part {int(part)}: Plex supports at most {MAX_PLEX_PARTS} parts")


def build_personal_name(stem: str, ext: str, settings: Settings) -> str:
    """File name of a personal / home video: the name is KEPT, only separators and tech tags go.

    Plex takes any name for personal media (no year, no folder); a series-like ``s2012e01`` code
    (4-digit season) is left untouched.
    """
    text = normalize_separators(stem)
    words = [w for w in text.split() if classify_token(w) is None]
    text = collapse_spaces(" ".join(words)).strip(" -–") or stem
    safe = _safe(text, settings)
    safe, _ = truncate_name(safe, ext)
    return safe + ext


def build_movie_target(
    release: ReleaseInfo, ext: str, *, roots: LibraryRoots, library: LibraryIndex,
    settings: Settings, version: str | None = None, with_folder: bool = True,
    collection: str | None = None, prefix: str | None = None,
) -> PlexTarget:
    """``<movies>/Title (Year)/Title (Year)[ {edition-X}][ - ptN][ - version].ext``.

    ``with_folder=False``: no folder of its own, the file goes straight into the movies root
    (``<movies>/Title (Year)[ ...].ext``), unless the library already holds a folder for that movie.
    """
    if not roots.movies:
        return _fail(Path(), "movies root is not configured")
    root = Path(roots.movies)
    if not release.title:
        return _fail(root, "movie title unknown", review=True)
    rel = _cased(release, settings)
    target = PlexTarget(root)
    res = _movie_folder(rel, library, settings, target)
    assert res is not None
    nf.activate(settings.naming)
    stem = nf.movie_stem(settings.naming, nf.fields_for(
        res.title, res.year, ids=rel.provider_ids,
        edition=rel.edition if settings.clean.keep_edition_tags else None,
        resolution=rel.resolution, source=rel.source, languages=rel.languages,
    ), part=rel.part, version=version)
    if with_folder or res.existing:
        target.folders = _place(res, collection, prefix)
    else:
        if collection:
            target.folders = [collection]
        target.traces.append(RuleTrace("movie-no-folder", release.title or "", root.name,
                                       "no associated file: placed directly in the movies root"))
    target.filename = _file_name(stem, ext, settings, target)
    _part_warning(rel.part, target)
    if res.year is None:
        target.warnings.append("no year recognized: folder and file have no year")
        target.confidence_delta += YEAR_DELTA
    return target


def build_episode_target(
    release: ReleaseInfo, ext: str, *, roots: LibraryRoots, library: LibraryIndex,
    settings: Settings,
) -> PlexTarget:
    """``<tv>/Show (Year)/Season NN/Show (Year) - SxxEyy[ - Title].ext``."""
    if not roots.tv:
        return _fail(Path(), "tv root is not configured")
    root = Path(roots.tv)
    if not release.title:
        return _fail(root, "show title unknown", review=True)
    nf.activate(settings.naming)
    rel = _cased(release, settings)
    target = PlexTarget(root)
    res = _show_folder(rel, library, settings, target)
    assert res is not None
    target.folders = [res.folder]
    if rel.season is not None:
        if not rel.episodes and rel.air_date is None:
            target.error = "episode number unknown"
            return target
        target.folders.append(_season_folder(res, rel.season, settings))
    elif rel.air_date is not None:
        target.needs_review = True
        target.warnings.append("date-based episode: season unknown, placed at show root — verify")
    else:
        target.error = "season unknown: refusing to invent a season — set it manually"
        target.needs_review = True
        return target
    stem = _episode_stem(res, rel.season, rel.episodes, settings,
                         episode_title=rel.episode_title, air_date=rel.air_date, part=rel.part,
                         release=rel)
    target.filename = _file_name(stem, ext, settings, target)
    _part_warning(rel.part, target)
    return target


def _descriptive_name(
    original_stem: str, context: ReleaseInfo, extra: ExtraInfo, settings: Settings
) -> str:
    """Name of an extra without inline suffix, title, year, episode code or technical tokens."""
    text = INLINE_EXTRA_RE.sub("", original_stem)
    text = normalize_separators(text)
    had_title = False
    if context.title:
        title = normalize_separators(context.title)
        pattern = r"\s+".join(re.escape(w) for w in title.split())
        if pattern:
            text, n_title = re.subn(pattern, " ", text, flags=re.I)
            had_title = n_title > 0
    text = _EPISODE_CODE.sub(" ", text)
    # "Season 2" is release noise next to the show title; in a name such as "A look at season 1" it is
    # part of the description and stays (Plex example)
    if had_title or _SEASON_WORD.match(text.lstrip()):
        text = _SEASON_WORD.sub(" ", text)
    text = _YEAR.sub(" ", text)
    text = re.sub(r"[\[\](){}]", " ", text)
    words = [w for w in text.split() if classify_token(w) is None]
    text = collapse_spaces(" ".join(words)).strip(" -–")
    if not text:
        return _DEFAULT_EXTRA_NAMES[extra.category]
    return apply_title_case(text, settings.clean.title_case)


def descriptive_extra_name(
    original_stem: str, context: ReleaseInfo, extra: ExtraInfo, settings: Settings
) -> str:
    """Public alias of the descriptive name of an extra (title, year, tokens removed)."""
    return _descriptive_name(original_stem, _cased(context, settings), extra, settings)


def build_extra_target(
    release: ReleaseInfo, extra: ExtraInfo, ext: str, original_stem: str, *,
    context: ReleaseInfo, roots: LibraryRoots, library: LibraryIndex, settings: Settings,
    episode_stem: str | None = None, index: int | None = None,
    collection: str | None = None, prefix: str | None = None,
) -> PlexTarget:
    """Place an extra in its Plex extras folder (or inline next to its episode)."""
    scope = extra.scope
    tv_scope = scope is not ExtraScope.MOVIE
    root_str = roots.tv if tv_scope else roots.movies
    if not root_str:
        return _fail(Path(), f"{'tv' if tv_scope else 'movies'} root is not configured")
    root = Path(root_str)
    if not context.title:
        return _fail(root, "extra context has no title", review=True)
    ctx = _cased(context, settings)
    target = PlexTarget(root, needs_review=extra.needs_review)
    if tv_scope:
        res = _show_folder(ctx, library, settings, target)
    else:
        res = _movie_folder(ctx, library, settings, target)
    assert res is not None
    category = extra.category
    desc = _descriptive_name(original_stem, ctx, extra, settings)
    season = ctx.season if ctx.season is not None else release.season
    if scope in (ExtraScope.SEASON, ExtraScope.EPISODE) and season is None and not episode_stem:
        target.warnings.append("season unknown for extra: placed at show level")
        target.needs_review = True
        scope = ExtraScope.SHOW

    if scope is ExtraScope.MOVIE:
        target.folders = [*_place(res, collection, prefix), category.folder_name]
        name = desc
    elif scope is ExtraScope.SHOW:
        target.folders = [res.folder, category.folder_name]
        name = desc
    elif scope is ExtraScope.SEASON:
        assert season is not None
        target.folders = [res.folder, _season_folder(res, season, settings), category.folder_name]
        name = desc
    else:  # EPISODE: inline next to the episode file
        if episode_stem:
            base = episode_stem
            ep_season = season
        else:
            ep_season = release.season if release.season is not None else ctx.season
            episodes = release.episodes or ctx.episodes
            air_date = release.air_date or ctx.air_date
            if ep_season is None or not (episodes or air_date):
                return _fail(root, "cannot build episode name for inline extra", review=True)
            base = _episode_stem(
                res, ep_season, episodes, settings,
                episode_title=release.episode_title or ctx.episode_title, air_date=air_date,
            )
        if ep_season is None:
            return _fail(root, "season unknown for inline extra", review=True)
        target.folders = [res.folder, _season_folder(res, ep_season, settings)]
        name = base + category.suffix + (str(index) if index is not None else "")
    target.filename = _file_name(name, ext, settings, target)
    return target


def build_sidecar_target(video_target_path: Path, item: MediaItem) -> Path:
    """Path of a subtitle/NFO/image next to its video's target (same stem, original extension)."""
    ext = item.source.suffix
    sidecar = item.sidecar if item.role is FileRole.SUBTITLE or (
        item.sidecar is not None and item.sidecar.suffix) else None
    stem = video_target_path.stem
    mid = format_sidecar_name("", sidecar, "")
    stem, _ = truncate_name(stem, mid + ext)
    return video_target_path.with_name(format_sidecar_name(stem, sidecar, ext))


def merge_context(child: ReleaseInfo, parent: ReleaseInfo) -> ReleaseInfo:
    """Copy of ``child`` completed with title, year and season from ``parent`` (never overwrites)."""
    out = copy.deepcopy(child)
    inherited: list[str] = []
    if not out.provider_ids and parent.provider_ids:
        out.provider_ids = dict(parent.provider_ids)  # silent: the ids of the folder are kept
    if not out.title and parent.title:
        out.title = parent.title
        inherited.append("title")
    if out.year is None and parent.year is not None:
        out.year = parent.year
        inherited.append("year")
    if out.season is None and parent.season is not None:
        out.season = parent.season
        inherited.append("season")
    elif (out.season is not None and parent.season is not None
          and out.season != parent.season):
        out.warnings.append(
            f"season differs from folder (file S{out.season:02d}, folder S{parent.season:02d}): file value kept")
    if inherited:
        out.warnings.append(f"inherited {', '.join(inherited)} from folder")
        out.confidence = max(0.0, out.confidence + INHERIT_DELTA)
    return out


def refine_extra_scope(
    extra: ExtraInfo, release: ReleaseInfo, context: ReleaseInfo
) -> ExtraScope:
    """Narrow an extra's scope using its parent context (series or movie)."""
    if context.media_type in (MediaType.EPISODE, MediaType.SEASON_PACK):
        season = release.season if release.season is not None else context.season
        episodes = release.episodes or context.episodes
        if season is not None and episodes:
            return ExtraScope.EPISODE
        if season is not None:
            return ExtraScope.SEASON
        return ExtraScope.SHOW
    if context.media_type is MediaType.MOVIE:
        return ExtraScope.MOVIE
    return extra.scope
