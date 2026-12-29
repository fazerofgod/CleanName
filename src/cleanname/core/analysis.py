"""Analysis orchestrator shared by the UI and the CLI: classify, associate, propose names.

Nothing here writes to disk; the only I/O is the read-only library index load.
"""

from __future__ import annotations

import threading
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from cleanname.core.associations import SUBS_FOLDERS, associate
from cleanname.core.classify import FOLDER_CATEGORIES, SAMPLE_FOLDERS, classify_item
from cleanname.core.cleaner import clean_item
from cleanname.core.config import Settings
from cleanname.core.film_collections import REVIEW_PREFIX, Decision, Film, assign
from cleanname.core.film_info import film_info
from cleanname.core.formatting import SEASON_DIR_RE
from cleanname.core.library import (
    LibraryIndex,
    folder_title_name,
    is_collection_name,
    title_key,
)
from cleanname.core.models import (
    ExtraCategory,
    FileRole,
    ItemStatus,
    MediaItem,
    MediaType,
    Mode,
    ReleaseInfo,
)
from cleanname.core.parsing import ReleaseParser, get_parser
from cleanname.core.plex import (
    PlexTarget,
    build_episode_target,
    build_extra_target,
    build_movie_target,
    build_sidecar_target,
    merge_context,
    refine_extra_scope,
)
from cleanname.core.rename_rules import Rule, RuleError, apply_rules
from cleanname.core.tmdb import with_episode_titles

_SIDECAR_ROLES = (FileRole.SUBTITLE, FileRole.METADATA, FileRole.IMAGE)
_SEASON_FOLDER = SEASON_DIR_RE
_GENERIC_FOLDERS: frozenset[str] = frozenset(
    {*SUBS_FOLDERS, *SAMPLE_FOLDERS, *FOLDER_CATEGORIES, "specials",
     *(c.folder_name.casefold() for c in ExtraCategory)}
)
_MAX_CONTEXT_LEVELS = 3
# warnings produced by the Plex target builders (dropped before a recomputation)
_TARGET_WARNING_PREFIXES = (
    "no year recognized", "ambiguous", "date-based", "season unknown for extra",
    "file name truncated", REVIEW_PREFIX,
)
LEFT_IN_PLACE = "left in place"
UNLINKED_SUBTITLE = "not linked to a video — left in place"


@dataclass(slots=True)
class AnalysisContext:
    settings: Settings
    mode: Mode
    parser: ReleaseParser
    library: LibraryIndex | None = None
    rename_rules: list[Rule] = field(default_factory=list)


def make_context(settings: Settings, mode: Mode, rename_rules: list[Rule] | None = None) -> AnalysisContext:
    """Build a context; the library index is only loaded (read-only) in ORGANIZE mode."""
    library = (LibraryIndex.load(settings.roots, collections=settings.collections.active)
               if mode is Mode.ORGANIZE else None)
    return AnalysisContext(settings, mode, get_parser(settings.parsing.second_opinion), library, list(rename_rules or []))


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def sidecar_name_for(video_final_name: str, sidecar: MediaItem) -> str:
    """Name of a linked sidecar next to a video named ``video_final_name``."""
    return build_sidecar_target(Path(video_final_name), sidecar).name


def sidecar_follows(video: MediaItem, sidecar: MediaItem, mode: Mode) -> bool:
    """Whether a linked sidecar takes the final name of ``video`` in ``mode``.

    ORGANIZE: always. CLEAN: only sidecars of the video's own folder. RENAME: same-folder
    sidecars, and only when the video itself is renamed.
    """
    if mode is Mode.ORGANIZE:
        return True
    if sidecar.source.parent != video.source.parent:
        return False
    if mode is Mode.CLEAN:
        return True
    return _nfc(video.final_name) != _nfc(video.source.name)


def is_generic_folder(name: str) -> bool:
    """True for folders that carry no title (Subs, Sample, Season NN, extras folders...)."""
    low = name.casefold()
    return low in _GENERIC_FOLDERS or bool(_SEASON_FOLDER.match(name))


@dataclass(slots=True)
class _EpisodeKey:
    title: str
    season: int | None
    episodes: tuple[int, ...]

    def key(self) -> tuple[str, int | None, tuple[int, ...]]:
        return (self.title, self.season, self.episodes)


@dataclass(slots=True)
class _State:
    """Per-run caches and cross-item lookups (organize extras, rename index)."""

    ctx: AnalysisContext
    folder_cache: dict[Path, ReleaseInfo | None] = field(default_factory=dict)
    extra_ctx: dict[str, ReleaseInfo] = field(default_factory=dict)
    main_episodes: dict[tuple[str, int | None, tuple[int, ...]], MediaItem] = field(default_factory=dict)
    extra_index: dict[str, int | None] = field(default_factory=dict)
    movies_with_files: set[str] = field(default_factory=set)  # movies that come with sidecars, extras or a sample
    rename_index: dict[str, int] = field(default_factory=dict)
    collections: dict[str, Decision] = field(default_factory=dict)  # movies and their extras
    fresh: bool = True  # False when recomputing: confidence deltas are not re-applied


def _parse_folder(path: Path, st: _State) -> ReleaseInfo | None:
    if path not in st.folder_cache:
        st.folder_cache[path] = st.ctx.parser.parse(folder_title_name(path), is_dir=True)
    return st.folder_cache[path]


def _folder_context(item: MediaItem, st: _State) -> tuple[ReleaseInfo | None, bool]:
    """Release of the nearest meaningful ancestor folder; flag tells if the parent was generic."""
    generic: list[ReleaseInfo] = []
    folder = item.source.parent
    parent_generic = is_generic_folder(folder.name)
    base: ReleaseInfo | None = None
    for _ in range(_MAX_CONTEXT_LEVELS):
        if folder == folder.parent:
            break
        parsed = _parse_folder(folder, st)
        if not is_generic_folder(folder.name):
            base = parsed
            break
        if parsed is not None:
            generic.append(parsed)
        folder = folder.parent
    if base is not None:
        for g in generic:
            if g.season is not None:
                base = merge_context(base, g)
    return base, parent_generic


def _folder_year(item: MediaItem, release: ReleaseInfo, st: _State) -> int | None:
    """Year of ``Show (1994)/Show.S01E01``: it is only on the folder of the show."""
    base, _ = _folder_context(item, st)
    same = base is not None and title_key(base.title or "") == title_key(release.title or "")
    return base.year if same else None


def show_years(items: list[MediaItem], settings: Settings) -> set[tuple[str, int | None, int]]:
    """``(title, year, season)`` of the analysed episodes, as ORGANIZE would look them up."""
    st = _State(make_context(settings, Mode.PLEX))
    return {(r.title, r.year or _folder_year(i, r, st), r.season) for i in items
            if (r := i.release) is not None and i.role is FileRole.VIDEO
            and i.media_type is MediaType.EPISODE and r.title and r.season is not None and r.episodes}


def _episode_key(release: ReleaseInfo, season: int | None = None,
                 episodes: list[int] | None = None) -> _EpisodeKey | None:
    if not release.title:
        return None
    return _EpisodeKey(title_key(release.title), season if season is not None else release.season,
                       tuple(episodes if episodes is not None else release.episodes))


def _extra_context(item: MediaItem, st: _State) -> ReleaseInfo | None:
    """Context release of an extra: the folder's release unless the extra names its own title."""
    release = item.release
    base, parent_generic = _folder_context(item, st)
    if release is not None and release.title and not parent_generic:
        return release
    return base or release


def _is_main(item: MediaItem) -> bool:
    return not (item.parent_id and item.role in _SIDECAR_ROLES)


def _add_unique(target: list, values: list) -> None:
    for v in values:
        if v not in target:
            target.append(v)


def _reset_target_warnings(item: MediaItem) -> None:
    item.warnings = [w for w in item.warnings if not w.startswith(_TARGET_WARNING_PREFIXES)]


# -- context merging (step c) -------------------------------------------------------------------

def _merge_folder_context(item: MediaItem, st: _State) -> None:
    release = item.release
    if release is None or item.role is not FileRole.VIDEO or item.media_type in (
            MediaType.EXTRA, MediaType.SAMPLE):
        return
    needs = not release.title or (item.media_type is MediaType.EPISODE and release.season is None)
    if not needs:
        return
    base, _ = _folder_context(item, st)
    if base is None:
        return
    merged = merge_context(release, base)
    if (merged.media_type is MediaType.UNKNOWN and merged.episodes and merged.season is not None):
        merged.media_type = MediaType.EPISODE
        item.media_type = MediaType.EPISODE
    _add_unique(item.warnings, [w for w in merged.warnings if w not in release.warnings])
    item.release = merged
    item.confidence = merged.confidence


def _prepare_organize(items: list[MediaItem], st: _State) -> None:
    """Fill extras scope/context, main-episode lookup and extra indexes for the batch."""
    st.main_episodes.clear()
    st.extra_ctx.clear()
    st.extra_index.clear()
    for item in items:
        if (item.role is FileRole.VIDEO and item.media_type is MediaType.EPISODE
                and item.release is not None):
            key = _episode_key(item.release)
            if key is not None:
                st.main_episodes.setdefault(key.key(), item)
    groups: dict[tuple, list[MediaItem]] = {}
    for item in items:
        if item.media_type is not MediaType.EXTRA or item.extra is None or item.release is None:
            continue
        ctx_rel = _extra_context(item, st)
        if ctx_rel is None:
            continue
        st.extra_ctx[item.id] = ctx_rel
        item.extra.scope = refine_extra_scope(item.extra, item.release, ctx_rel)
        key = _extra_episode_key(item, ctx_rel)
        if key is not None:
            groups.setdefault((key.key(), item.extra.category), []).append(item)
    for members in groups.values():
        for pos, member in enumerate(members, start=1):
            st.extra_index[member.id] = pos if len(members) > 1 else None
    owners = _movies_with_files(items, st)
    _plan_collections(items, st, owners)


def _plan_collections(items: list[MediaItem], st: _State, owners: dict[str, str]) -> None:
    """Collection of every movie (all go to the movies root: one batch); extras follow theirs."""
    st.collections.clear()
    settings = st.ctx.settings
    if not settings.collections.active or not settings.roots.movies:
        return
    root = Path(settings.roots.movies)
    by_id = {i.id: i for i in items}
    mains = [i for i in items if i.role is FileRole.VIDEO and not i.is_dir
             and i.media_type is MediaType.MOVIE and i.release is not None and i.release.title]
    per_folder: dict[Path, set[str]] = {}
    for m in mains:
        per_folder.setdefault(m.source.parent, set()).add(title_key(m.release.title))
    films = []
    for m in mains:
        folder = m.source.parent
        nfo = [by_id[s].source for s in m.linked_ids
               if s in by_id and by_id[s].role is FileRole.METADATA]
        own = folder if len(per_folder[folder]) == 1 and m.id in st.movies_with_files else None
        inside = next((p.name for p in (folder, folder.parent)
                       if p.parent == root and is_collection_name(p.name)), None)
        films.append(Film(m.id, m.release.title, m.release.year,
                          film_info(m, nfo, settings, own_folder=own), inside))
    st.collections.update(assign(films, st.ctx.library.collections if st.ctx.library else [], settings))
    for extra_id, owner in owners.items():
        if owner in st.collections:
            st.collections[extra_id] = st.collections[owner]


def _movies_with_files(items: list[MediaItem], st: _State) -> dict[str, str]:
    """Movies that come with other files (sidecars, extras, a sample): only those get a folder of their own."""
    st.movies_with_files.clear()
    by_title: dict[str, list[MediaItem]] = {}
    by_folder: dict[Path, list[MediaItem]] = {}
    for item in items:
        release = item.release
        if item.role is not FileRole.VIDEO or item.media_type is not MediaType.MOVIE or release is None:
            continue
        if item.linked_ids:  # subtitles, .nfo, artwork linked to it
            st.movies_with_files.add(item.id)
        if release.title:
            by_title.setdefault(title_key(release.title), []).append(item)
        by_folder.setdefault(item.source.parent, []).append(item)

    def owners(release: ReleaseInfo | None, folder: Path) -> list[MediaItem]:
        if release is not None and release.title:
            named = [m for m in by_title.get(title_key(release.title), ())
                     if release.year is None or m.release is None or m.release.year is None
                     or m.release.year == release.year]
            if named:
                return named
        alone = by_folder.get(folder, [])  # no usable title: the only movie of that folder
        return alone if len(alone) == 1 else []

    owner_of: dict[str, str] = {}  # extra -> its movie
    for item in items:
        folder = item.source.parent
        if item.media_type is MediaType.EXTRA:
            if folder.name.lower() in FOLDER_CATEGORIES:
                folder = folder.parent
            found = owners(st.extra_ctx.get(item.id), folder)
            if found:
                owner_of[item.id] = found[0].id
        elif item.media_type is MediaType.SAMPLE:
            if folder.name.lower() in SAMPLE_FOLDERS:
                folder = folder.parent
            found = owners(item.release, folder)
        else:
            continue
        st.movies_with_files.update(m.id for m in found)
    return owner_of


def _extra_episode_key(item: MediaItem, ctx_rel: ReleaseInfo) -> _EpisodeKey | None:
    release = item.release
    assert release is not None
    season = ctx_rel.season if ctx_rel.season is not None else release.season
    episodes = release.episodes or ctx_rel.episodes
    if season is None or not episodes:
        return None
    return _episode_key(ctx_rel, season, list(episodes))


# -- proposals ----------------------------------------------------------------------------------

def _leave(item: MediaItem, reason: str, status: ItemStatus = ItemStatus.UNCHANGED) -> None:
    item.included = False
    item.status = status
    item.target_path = None
    item.proposed_name = None
    _add_unique(item.warnings, [reason])


def _apply_target(item: MediaItem, target: PlexTarget, st: _State, review: bool) -> None:
    _reset_target_warnings(item)
    item.errors = []
    _add_unique(item.warnings, target.warnings)
    _add_unique(item.traces, target.traces)
    if st.fresh:
        item.confidence = max(0.0, min(1.0, item.confidence + target.confidence_delta))
    item.target_path = target.path
    item.proposed_name = target.filename
    if target.error is not None:
        item.errors.append(target.error)
        item.status = ItemStatus.ERROR
        item.included = False
        item.proposed_name = None
        return
    low = item.confidence < st.ctx.settings.review_threshold
    item.status = ItemStatus.REVIEW if (target.needs_review or review or low) else ItemStatus.READY


def _propose_organize(item: MediaItem, st: _State) -> None:
    ctx = st.ctx
    settings = ctx.settings
    library = ctx.library or LibraryIndex()
    if item.media_type is MediaType.SAMPLE:
        return
    if item.role is FileRole.SUBTITLE and not item.parent_id:
        _leave(item, UNLINKED_SUBTITLE, ItemStatus.REVIEW)
        return
    if item.role is not FileRole.VIDEO or item.is_dir or item.release is None:
        _leave(item, LEFT_IN_PLACE)
        return
    ext = item.source.suffix
    release = item.release
    decision = st.collections.get(item.id) or Decision()
    folder = None if decision.review else decision.folder
    if item.media_type is MediaType.EXTRA and item.extra is not None:
        context = st.extra_ctx.get(item.id)
        if context is None:
            context = release
        episode_stem: str | None = None
        key = _extra_episode_key(item, context)
        if key is not None:
            main = st.main_episodes.get(key.key())
            if main is not None and main.target_path is not None:
                episode_stem = Path(main.final_name).stem
        stem = item.source.name[: len(item.source.name) - len(ext)] if ext else item.source.name
        target = build_extra_target(
            release, item.extra, ext, stem, context=context, roots=settings.roots,
            library=library, settings=settings, episode_stem=episode_stem,
            index=st.extra_index.get(item.id), collection=folder, prefix=decision.prefix)
        _apply_target(item, target, st, item.extra.needs_review)
    elif item.media_type is MediaType.MOVIE:
        # a folder of its own only for a movie that comes with other files (or that the library holds in one)
        target = build_movie_target(release, ext, roots=settings.roots, library=library,
                                    settings=settings,
                                    with_folder=item.id in st.movies_with_files or bool(folder and decision.prefix),
                                    collection=folder, prefix=decision.prefix)
        if decision.review:
            target.warnings.append(REVIEW_PREFIX + decision.review)
        _apply_target(item, target, st, bool(decision.review))
    elif item.media_type is MediaType.EPISODE:
        year = None if release.year else _folder_year(item, release, st)
        target = build_episode_target(with_episode_titles(release, settings, year), ext,
                                      roots=settings.roots, library=library,
                                      settings=settings)
        _apply_target(item, target, st, False)
    else:
        _leave(item, f"{item.media_type.value} not handled in organize — {LEFT_IN_PLACE}",
               ItemStatus.REVIEW)


def _propose_clean(item: MediaItem, st: _State) -> None:
    if item.media_type is MediaType.SAMPLE:
        return
    result = clean_item(item, st.ctx.settings)
    _add_unique(item.traces, result.traces)
    _add_unique(item.warnings, result.warnings)
    item.proposed_name = result.new_name
    if not result.changed:
        item.status = ItemStatus.UNCHANGED
        return
    review = item.confidence < st.ctx.settings.review_threshold or (
        item.extra is not None and item.extra.needs_review)
    item.status = ItemStatus.REVIEW if review else ItemStatus.READY


def _propose_rename(item: MediaItem, st: _State) -> None:
    if item.media_type is MediaType.SAMPLE:
        return
    index = st.rename_index.get(item.id, 0)
    item.errors = []
    try:
        name, traces = apply_rules(item.source.name, st.ctx.rename_rules, index=index,
                                   is_dir=item.is_dir, settings=st.ctx.settings)
    except RuleError as exc:
        item.errors.append(str(exc))
        item.status = ItemStatus.ERROR
        item.included = False
        return
    _add_unique(item.traces, traces)
    item.proposed_name = name
    item.status = ItemStatus.UNCHANGED if _nfc(name) == _nfc(item.source.name) else ItemStatus.READY


def _propose(item: MediaItem, st: _State) -> None:
    mode = st.ctx.mode
    if mode is Mode.CLEAN:
        _propose_clean(item, st)
    elif mode is Mode.RENAME:
        _propose_rename(item, st)
    else:
        _propose_organize(item, st)


def _apply_default_selection(item: MediaItem, ctx: AnalysisContext) -> None:
    """Uncheck / exclude ambiguous items according to ``ambiguous_behavior``."""
    if ctx.mode is Mode.RENAME or item.status not in (ItemStatus.READY, ItemStatus.REVIEW):
        return
    if ctx.mode is Mode.ORGANIZE and item.target_path is None:
        return
    settings = ctx.settings
    if item.status is not ItemStatus.REVIEW and item.confidence >= settings.review_threshold:
        return
    behavior = settings.ambiguous_behavior
    if behavior == "skip":
        item.included = False
        item.status = ItemStatus.EXCLUDED
    elif behavior == "include":
        item.included = True
        item.status = ItemStatus.REVIEW
    else:  # "ask"
        item.included = False
        item.status = ItemStatus.REVIEW


# -- sidecars -----------------------------------------------------------------------------------

def _sync_sidecar(video: MediaItem, sidecar: MediaItem, mode: Mode) -> None:
    """Make a linked sidecar follow the final name (and, in ORGANIZE, folder) of its video."""
    if video.media_type is MediaType.SAMPLE:
        return
    sidecar.warnings = []  # warnings of its own name do not apply: it follows its video
    if mode is Mode.ORGANIZE:
        if video.target_path is None:
            _leave(sidecar, f"video {LEFT_IN_PLACE}")
            return
        dest = video.target_path.parent / video.final_name
        sidecar.target_path = build_sidecar_target(dest, sidecar)
        sidecar.proposed_name = sidecar.target_path.name
        unchanged = sidecar.target_path == sidecar.source
    else:
        sidecar.target_path = None
        if sidecar_follows(video, sidecar, mode):
            sidecar.proposed_name = sidecar_name_for(video.final_name, sidecar)
        else:
            sidecar.proposed_name = sidecar.source.name
        unchanged = _nfc(sidecar.proposed_name) == _nfc(sidecar.source.name)
    sidecar.included = video.included
    if unchanged and mode is not Mode.ORGANIZE:
        sidecar.status = ItemStatus.UNCHANGED
    elif video.status in (ItemStatus.REVIEW, ItemStatus.EXCLUDED):
        sidecar.status = video.status
    else:
        sidecar.status = ItemStatus.READY


# -- public API ---------------------------------------------------------------------------------

def _cancelled(cancel: threading.Event | None) -> bool:
    return cancel is not None and cancel.is_set()


def analyze_items(
    items: list[MediaItem], ctx: AnalysisContext, *,
    cancel: threading.Event | None = None,
    progress: Callable[[int, int], None] | None = None,
    on_item: Callable[[MediaItem], None] | None = None,
) -> bool:
    """Classify, associate and propose names for ``items``; return False if cancelled."""
    total = len(items)
    st = _State(ctx)
    for item in items:
        if _cancelled(cancel):
            return False
        item.included = True
        item.parent_id = None
        item.linked_ids = []
        item.traces = []
        item.target_path = None
        item.proposed_name = None
        item.errors = []
        classify_item(item, ctx.settings, ctx.parser)
        if on_item is not None:
            on_item(item)
    associate(items)
    by_id = {i.id: i for i in items}

    mains = [i for i in items if _is_main(i)]
    sidecars = [i for i in items if not _is_main(i)]
    for pos, item in enumerate(i for i in mains if i.media_type is not MediaType.SAMPLE):
        st.rename_index[item.id] = pos
    if ctx.mode is Mode.ORGANIZE:
        for item in mains:
            _merge_folder_context(item, st)
        _prepare_organize(items, st)
        # extras last: they need the target of their main episode
        mains = [i for i in mains if i.media_type is not MediaType.EXTRA] + [
            i for i in mains if i.media_type is MediaType.EXTRA]

    done = 0
    for item in mains:
        if _cancelled(cancel):
            return False
        _propose(item, st)
        _apply_default_selection(item, ctx)
        done += 1
        if progress is not None:
            progress(done, total)
    for sidecar in sidecars:
        if _cancelled(cancel):
            return False
        video = by_id.get(sidecar.parent_id or "")
        if video is not None:
            _sync_sidecar(video, sidecar, ctx.mode)
        done += 1
        if progress is not None:
            progress(done, total)
    return True


def refresh_item_proposal(item: MediaItem, items: list[MediaItem], ctx: AnalysisContext) -> None:
    """Recompute ``item`` (and its sidecars) after a manual edit, without reclassifying."""
    by_id = {i.id: i for i in items}
    st = _State(ctx, fresh=False)
    mains = [i for i in items if _is_main(i) and i.media_type is not MediaType.SAMPLE]
    for pos, m in enumerate(mains):
        st.rename_index[m.id] = pos
    if ctx.mode is Mode.ORGANIZE:
        _prepare_organize(items, st)
    video = by_id.get(item.parent_id or "") if not _is_main(item) else item
    if video is None:
        return
    was_error = video.status is ItemStatus.ERROR
    _propose(video, st)
    if was_error and video.status is not ItemStatus.ERROR:
        video.included = True
    targets = [video]
    if ctx.mode is Mode.ORGANIZE and video.media_type is MediaType.EPISODE and video.release:
        key = _episode_key(video.release)
        for other in items:
            context = st.extra_ctx.get(other.id)
            if key is None or context is None or other.extra is None:
                continue
            other_key = _extra_episode_key(other, context)
            if other_key is not None and other_key.key() == key.key():
                _propose(other, st)
                targets.append(other)
    for target in targets:
        for sid in target.linked_ids:
            sidecar = by_id.get(sid)
            if sidecar is not None:
                _sync_sidecar(target, sidecar, ctx.mode)
