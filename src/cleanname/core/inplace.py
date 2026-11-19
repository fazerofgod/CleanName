"""In-place Plex analysis (``Mode.PLEX``): group files into movies and series, propose targets.

Everything is organised where it already is: nothing leaves the analysed folder (``scope_root``).
Targets are expressed in the CURRENT tree (before any operation), because the executor handles
files first and folders afterwards, deepest first. The only I/O is read-only (``scandir``/``lexists``).
"""

from __future__ import annotations

import copy
import os
import re
import threading
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from cleanname.core.analysis import is_generic_folder, sidecar_name_for
from cleanname.core.associations import SUBS_FOLDERS, associate, language_from_name, link_sidecar
from cleanname.core.classify import classify_item, known_extensions
from cleanname.core.cleaner import looks_like_release
from cleanname.core.config import LibraryRoots, Settings
from cleanname.core.formatting import format_season_folder
from cleanname.core.library import LibraryIndex, title_key
from cleanname.core.models import (
    ExtraCategory,
    ExtraInfo,
    ExtraScope,
    FileRole,
    ItemStatus,
    MediaItem,
    MediaType,
    ReleaseInfo,
    SidecarInfo,
)
from cleanname.core.normalize import sanitize_component, split_extension, truncate_name
from cleanname.core.parsing import ReleaseParser
from cleanname.core.plex import (
    PlexTarget,
    build_episode_target,
    build_extra_target,
    build_movie_target,
    build_sidecar_target,
    descriptive_extra_name,
    merge_context,
)

CONTENT_TYPES: tuple[str, ...] = ("movie", "episode", *(c.value for c in ExtraCategory), "ignore")
IGNORE = "ignore"

_SEASON_DIR = re.compile(r"^season[\s._-]*(\d{1,3})$", re.I)
_PLEX_TAGS = re.compile(r"\s*(?:\((?:19|20)\d{2}\)|\{[^}]*\})")
_SIDECAR_ROLES = (FileRole.SUBTITLE, FileRole.METADATA, FileRole.IMAGE)


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _same_key(a: str, b: str) -> bool:
    return _nfc(a).casefold() == _nfc(b).casefold()


def _is_plex_name(name: str) -> bool:
    """A folder name without release traits once ``(Year)`` and ``{id}`` tags are removed."""
    stripped = _PLEX_TAGS.sub("", name).strip()
    return bool(stripped) and not looks_like_release(stripped)


def _season_number(name: str) -> int | None:
    m = _SEASON_DIR.match(name)
    return int(m.group(1)) if m else None


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _foreign_exists(target: Path, own: Path | None) -> bool:
    """True when ``target`` exists on disk and is not ``own`` itself (case-only rename)."""
    if not os.path.lexists(target):
        return False
    return own is None or not _same_file(own, target)


def _cancelled(cancel: threading.Event | None) -> bool:
    return cancel is not None and cancel.is_set()


@dataclass(slots=True)
class _DirMap:
    """Folder operations of a group as ``(current path, final path)`` pairs."""

    pairs: list[tuple[Path, Path]] = field(default_factory=list)

    def add(self, current: Path, final: Path) -> None:
        if current != final:
            self.pairs.append((current, final))

    def to_exec(self, final: Path, *, below: Path | None = None) -> Path:
        """Path of ``final`` in the current tree; with ``below``, only folders above it count."""
        best: tuple[Path, Path] | None = None
        for current, fin in self.pairs:
            if below is not None and not (current != below and below.is_relative_to(current)):
                continue
            if final == fin or final.is_relative_to(fin):
                if best is None or len(fin.parts) > len(best[1].parts):
                    best = (current, fin)
        return final if best is None else best[0] / final.relative_to(best[1])

    def exec_dir_target(self, current: Path, final: Path) -> Path:
        return self.to_exec(final.parent, below=current) / final.name


@dataclass(slots=True)
class _Group:
    gid: str
    root: Path | None  # release folder (None: isolated file)
    fixed: bool  # root is the scope itself (never renamed)
    scope: Path
    parent: Path
    videos: list[MediaItem]
    series: bool = False


class _Run:
    def __init__(self, items: list[MediaItem], settings: Settings, parser: ReleaseParser, *,
                 siblings_cache: dict[tuple[Path, Path | None], list[str]] | None = None,
                 reuse_release: bool = False) -> None:
        self.items = items
        self.reuse_release = reuse_release
        self.settings = settings
        self.parser = parser
        self.by_id = {i.id: i for i in items}
        self.dirs = {i.source: i for i in items if i.is_dir}
        self.videos = [i for i in items if i.role is FileRole.VIDEO and not i.is_dir]
        self.by_parent: dict[Path, list[MediaItem]] = {}
        for v in self.videos:
            self.by_parent.setdefault(v.source.parent, []).append(v)
        self._parse: dict[Path, ReleaseInfo] = {}
        self._siblings: dict[tuple[Path, Path | None], list[str]] = (
            siblings_cache if siblings_cache is not None else {})
        self.exts = known_extensions(settings)

    # -- small helpers ---------------------------------------------------------------------
    def parse_dir(self, path: Path) -> ReleaseInfo:
        if path not in self._parse:
            known = self.dirs.get(path)
            if self.reuse_release and known is not None and known.release is not None:
                self._parse[path] = known.release  # already parsed from this very name
            else:
                self._parse[path] = self.parser.parse(path.name, is_dir=True)
        return self._parse[path]

    def siblings(self, parent: Path, exclude: Path | None) -> list[str]:
        key = (parent, exclude)
        if key not in self._siblings:
            names: list[str] = []
            try:
                with os.scandir(parent) as it:
                    for e in it:
                        if (e.is_dir(follow_symlinks=False) and not e.name.startswith(".")
                                and (exclude is None or e.name != exclude.name)
                                and not is_generic_folder(e.name) and _is_plex_name(e.name)):
                            names.append(e.name)
            except OSError:
                pass
            self._siblings[key] = sorted(names)
        return self._siblings[key]

    def scope_of(self, item: MediaItem) -> Path:
        return item.scope_root or item.source.parent

    # -- status helpers --------------------------------------------------------------------
    def assign(self, item: MediaItem, target: Path, *, review: bool = False) -> None:
        item.target_path = target
        item.proposed_name = target.name
        item.errors = []
        item.included = True
        if _nfc(str(target)) == _nfc(str(item.source)):
            item.status = ItemStatus.UNCHANGED
        elif review or item.confidence < self.settings.review_threshold:
            item.status = ItemStatus.REVIEW
        else:
            item.status = ItemStatus.READY

    def fail(self, item: MediaItem, message: str) -> None:
        item.target_path = None
        item.proposed_name = None
        item.included = False
        item.errors = [message]
        item.status = ItemStatus.ERROR
        self._sidecars_follow_failure(item, ItemStatus.UNCHANGED)

    def exclude(self, item: MediaItem, why: str) -> None:
        item.target_path = None
        item.proposed_name = None
        item.included = False
        item.status = ItemStatus.EXCLUDED
        _add(item.warnings, why)
        self._sidecars_follow_failure(item, ItemStatus.EXCLUDED)

    def leave(self, item: MediaItem, why: str) -> None:
        item.target_path = None
        item.proposed_name = None
        item.included = False
        item.status = ItemStatus.UNCHANGED
        _add(item.warnings, why)
        self._sidecars_follow_failure(item, ItemStatus.UNCHANGED)

    def _sidecars_follow_failure(self, video: MediaItem, status: ItemStatus) -> None:
        for sid in video.linked_ids:
            sc = self.by_id.get(sid)
            if sc is not None:
                sc.target_path = None
                sc.proposed_name = None
                sc.included = False
                sc.status = status
                sc.warnings = []

    def sync_sidecars(self, video: MediaItem, final: Path, dirmap: _DirMap) -> None:
        """Sidecars take the final name of ``video`` and sit next to it."""
        for sid in video.linked_ids:
            sc = self.by_id.get(sid)
            if sc is None:
                continue
            sc.warnings = []
            sc_final = build_sidecar_target(final, sc)
            self.assign(sc, dirmap.to_exec(sc_final), review=video.status is ItemStatus.REVIEW)

    # -- release folder --------------------------------------------------------------------
    def _title_matches(self, folder: Path) -> bool:
        key = title_key(self.parse_dir(folder).title or "")
        if not key:
            return False
        for v in self.by_parent.get(folder, []):
            if v.media_type is MediaType.SAMPLE or v.release is None or not v.release.title:
                continue
            if title_key(v.release.title) == key:
                return True
        return False

    def _qualifies(self, folder: Path, nxt: Path | None) -> bool:
        if is_generic_folder(folder.name):
            return False
        if looks_like_release(folder.name):
            return True
        if nxt is not None and _SEASON_DIR.match(nxt.name):
            return True
        return self._title_matches(folder)

    def release_dir(self, video: MediaItem) -> tuple[Path | None, bool]:
        """Highest ancestor under the scope that is a release folder, and whether it is the scope."""
        scope = self.scope_of(video)
        parents = list(video.source.parents)
        if scope not in parents:
            return None, False
        chain = list(reversed(parents[: parents.index(scope)]))  # top first, scope excluded
        if chain and _SEASON_DIR.match(chain[0].name):
            return scope, True  # the scope itself is the show folder
        for pos, folder in enumerate(chain):
            nxt = chain[pos + 1] if pos + 1 < len(chain) else None
            if self._qualifies(folder, nxt):
                return folder, False
        return None, False


def _add(target: list[str], text: str) -> None:
    if text not in target:
        target.append(text)


# -- content types --------------------------------------------------------------------------------

def _apply_override(item: MediaItem) -> None:
    """Force the media type chosen by the user (``ignore`` is handled by the group logic)."""
    ov = item.content_override
    if ov is None or ov == IGNORE or item.is_dir or item.role is not FileRole.VIDEO:
        return
    if ov == "movie":
        item.media_type, item.extra = MediaType.MOVIE, None
    elif ov == "episode":
        item.media_type, item.extra = MediaType.EPISODE, None
    elif ov in {c.value for c in ExtraCategory}:
        item.media_type = MediaType.EXTRA
        item.extra = ExtraInfo(ExtraCategory(ov), ExtraScope.MOVIE, 1.0, "chosen by the user")
    else:
        return
    item.confidence = 1.0
    item.included = True
    item.status = ItemStatus.READY


def _file_name(stem: str, ext: str, settings: Settings) -> str:
    safe = sanitize_component(stem, portable=settings.clean.portable_names,
                              colon_replacement=settings.clean.colon_replacement)
    safe, _ = truncate_name(safe, ext)
    return safe + ext


def _size(item: MediaItem) -> int:
    return item.size or 0


# -- movies ---------------------------------------------------------------------------------------

def _movie_release(run: _Run, main: MediaItem, root: Path | None) -> ReleaseInfo:
    """Release used to name a movie: the folder wins when the file has no (or a chosen) title."""
    rel = copy.deepcopy(main.release) if main.release is not None else ReleaseInfo()
    if root is None:
        return rel
    folder = run.parse_dir(root)
    if not folder.title:
        return rel
    if main.content_override == "movie" or not rel.title:
        rel.title = folder.title
        rel.year = folder.year or rel.year
        return rel
    return merge_context(rel, folder)


def _pick_mains(run: _Run, live: list[MediaItem], root: Path | None) -> list[MediaItem]:
    forced = [v for v in live if v.content_override == "movie"]
    if forced:
        return forced
    pool = [v for v in live if v.media_type is not MediaType.EXTRA]
    if not pool:  # only keyword-detected "extras" (weak evidence) may still be the movie
        pool = [v for v in live if v.extra is not None and v.extra.confidence < 0.8]
        if not pool:
            return []
        _add(pool[0].warnings, "main video guessed by size")
    key = title_key(run.parse_dir(root).title or "") if root is not None else ""
    matched = [v for v in pool if key and v.release is not None and v.release.title
               and title_key(v.release.title) == key]
    pick = matched or pool
    parts = [v for v in pick if v.release is not None and v.release.part]
    if len(parts) >= 2:
        return parts
    return [max(pick, key=lambda v: (_size(v), str(v.source)))]


def _relink_subtitles(run: _Run, root: Path | None, mains: list[MediaItem]) -> None:
    """Unlinked subtitles of a ``Subs`` folder directly under the release folder follow the movie."""
    if root is None or len(mains) != 1:
        return
    main = mains[0]
    for item in run.items:
        if (item.role is not FileRole.SUBTITLE or item.parent_id is not None or item.is_dir
                or item.source.parent.name.casefold() not in SUBS_FOLDERS
                or item.source.parent.parent != root):
            continue
        info = item.sidecar or SidecarInfo()
        lang = info.lang or language_from_name(item.source.stem)
        link_sidecar(item, main, SidecarInfo(lang=lang, flags=list(info.flags)), "b", 0.85)


def _film(run: _Run, g: _Group) -> None:
    settings = run.settings
    live: list[MediaItem] = []
    for v in sorted(g.videos, key=lambda i: str(i.source)):
        if v.content_override == IGNORE:
            run.exclude(v, "ignored by user")
        elif v.media_type is MediaType.SAMPLE and v.content_override is None:
            run.exclude(v, "sample: left intact")
        else:
            live.append(v)
    mains = _pick_mains(run, live, g.root)
    if not mains:
        for v in live:
            run.leave(v, "extras without a main video: left in place")
        return
    for m in mains:
        m.media_type, m.extra = MediaType.MOVIE, None
    _relink_subtitles(run, g.root, mains)
    rel0 = _movie_release(run, mains[0], g.root)
    if not rel0.title:
        for v in live:
            run.fail(v, "movie title unknown")
        return
    parent = g.parent
    library = LibraryIndex.from_folder_names(run.siblings(parent, g.root), [])
    roots = LibraryRoots(movies=str(parent))
    built0 = build_movie_target(rel0, mains[0].source.suffix, roots=roots, library=library,
                                settings=settings)
    if built0.error is not None or not built0.folders:
        for v in live:
            run.fail(v, built0.error or "movie target unknown")
        return
    folder = built0.folders[0]
    dirmap = _DirMap()
    if g.root is not None:
        target_dir = parent / folder
        merged = _foreign_exists(target_dir, g.root)
        if not merged and g.root.name != folder:
            dirmap.add(g.root, target_dir)
    else:
        target_dir = parent if _same_key(parent.name, folder) else parent / folder

    finals: dict[str, Path] = {}
    for main in mains:
        rel = _movie_release(run, main, g.root)
        built = build_movie_target(rel, main.source.suffix, roots=roots, library=library,
                                   settings=settings)
        if built.error is not None or built.filename is None:
            run.fail(main, built.error or "movie target unknown")
            continue
        main.errors = []
        _apply_built(main, built, settings)
        final = target_dir / built.filename
        finals[main.id] = final
        run.assign(main, dirmap.to_exec(final), review=built.needs_review)
        run.sync_sidecars(main, final, dirmap)

    # extras: Plex inline suffix next to the movie, with an index when names collide
    extras = [v for v in live if v not in mains]
    planned: list[tuple[MediaItem, ExtraInfo, str, str]] = []
    for v in extras:
        info = v.extra
        if v.content_override in {c.value for c in ExtraCategory}:
            info = v.extra or ExtraInfo(ExtraCategory(v.content_override), ExtraScope.MOVIE, 1.0, "user")
        if info is None:
            info = ExtraInfo(ExtraCategory.OTHER, ExtraScope.MOVIE, 0.5,
                             "not the main video: kept as other", needs_review=True)
            _add(v.warnings, "not the main video: classified as other")
        v.media_type, v.extra = MediaType.EXTRA, info
        stem, ext = split_extension(v.source.name, False, run.exts)
        desc = descriptive_extra_name(stem, rel0, info, settings)
        planned.append((v, info, desc + info.category.suffix, ext))
    counts: dict[str, int] = {}
    for _, _, name, ext in planned:
        counts[(name + ext).casefold()] = counts.get((name + ext).casefold(), 0) + 1
    seen: dict[str, int] = {}
    for v, info, name, ext in planned:
        key = (name + ext).casefold()
        if counts[key] > 1:
            seen[key] = seen.get(key, 0) + 1
            name = f"{name}{seen[key]}"
        final = target_dir / _file_name(name, ext, settings)
        finals[v.id] = final
        v.confidence = info.confidence if v.content_override is None else 1.0
        run.assign(v, dirmap.to_exec(final), review=info.needs_review)
        run.sync_sidecars(v, final, dirmap)

    _finish_dirs(run, g, dirmap, mains[0])


def _apply_built(item: MediaItem, built: PlexTarget, settings: Settings) -> None:
    for w in built.warnings:
        _add(item.warnings, w)
    item.traces.extend(built.traces)
    item.confidence = max(0.0, min(1.0, item.confidence + built.confidence_delta))


def _finish_dirs(run: _Run, g: _Group, dirmap: _DirMap, lead: MediaItem) -> None:
    """Assign the folder items touched by the group's folder operations."""
    for current, final in dirmap.pairs:
        item = run.dirs.get(current)
        if item is None:
            continue
        item.confidence = lead.confidence
        item.warnings = []
        run.assign(item, dirmap.exec_dir_target(current, final))


# -- series ---------------------------------------------------------------------------------------

def _season_dir_between(video: MediaItem, root: Path) -> Path | None:
    for parent in video.source.parents:
        if parent == root:
            return None
        if _SEASON_DIR.match(parent.name):
            return parent
    return None


def _context_release(run: _Run, v: MediaItem, g: _Group) -> ReleaseInfo | None:
    """Release of ``v`` completed with the title, year and season of its folders."""
    if v.release is None:
        return None
    base: ReleaseInfo | None = None
    if g.root is not None:
        base = copy.deepcopy(run.parse_dir(g.root))
        base.media_type = MediaType.UNKNOWN
        season_dir = _season_dir_between(v, g.root)
        if season_dir is not None:
            base.season = _season_number(season_dir.name)
    return merge_context(v.release, base) if base is not None else copy.deepcopy(v.release)


def _series(run: _Run, g: _Group) -> None:
    settings = run.settings
    eps: list[MediaItem] = []
    extras: list[MediaItem] = []
    for v in sorted(g.videos, key=lambda i: str(i.source)):
        if v.content_override == IGNORE:
            run.exclude(v, "ignored by user")
        elif v.media_type is MediaType.SAMPLE and v.content_override is None:
            run.exclude(v, "sample: left intact")
        elif v.content_override == "movie":
            run.leave(v, "movie type does not apply inside a series")
        elif v.media_type is MediaType.EXTRA:
            extras.append(v)
        else:
            eps.append(v)
    if not eps:
        for v in extras:
            run.leave(v, "extra without episodes: left in place")
        return
    for v in eps:
        v.media_type, v.extra = MediaType.EPISODE, None
    parent = g.parent
    shows = [g.root.name] if g.fixed and g.root is not None else run.siblings(parent, g.root)
    library = LibraryIndex.from_folder_names([], shows)
    roots = LibraryRoots(tv=str(parent))

    finals: dict[str, Path] = {}
    ok: list[tuple[MediaItem, list[str]]] = []
    review_ids: set[str] = set()
    ep_stems: dict[tuple[int | None, tuple[int, ...]], str] = {}
    for v in eps:
        rel = _context_release(run, v, g)
        if rel is None:
            run.fail(v, "release not parsed")
            continue
        built = build_episode_target(rel, v.source.suffix, roots=roots, library=library,
                                     settings=settings)
        if built.error is not None or built.filename is None:
            run.fail(v, built.error or "episode target unknown")
            continue
        folders = list(built.folders)
        if g.fixed and g.root is not None:
            folders[0] = g.root.name
        finals[v.id] = parent.joinpath(*folders, built.filename)
        v.errors = []
        _apply_built(v, built, settings)
        ok.append((v, folders))
        ep_stems[(rel.season, tuple(rel.episodes))] = Path(built.filename).stem
        if built.needs_review:
            review_ids.add(v.id)
    if not ok:
        return

    dirmap = _DirMap()
    show_folder = ok[0][1][0]
    show_final = parent / show_folder
    season_parents = {finals[v.id].parent for v, _ in ok}
    if g.root is not None:
        season_dirs = [d for p, d in run.dirs.items()
                       if p.parent == g.root and _SEASON_DIR.match(p.name)]
        is_root = (g.fixed or bool(season_dirs) or len(season_parents) > 1
                   or any(_season_dir_between(v, g.root) for v, _ in ok))
        if is_root:
            merged = (not g.fixed and g.root.name != show_folder
                      and _foreign_exists(show_final, g.root))
            if not g.fixed and not merged and g.root.name != show_folder:
                dirmap.add(g.root, show_final)
            if not merged:
                for d in season_dirs:
                    n = _season_number(d.source.name)
                    if n is not None and d.source.name != format_season_folder(n):
                        dirmap.add(d.source, show_final / format_season_folder(n))
        elif len(season_parents) == 1 and len(ok) == len(eps):
            (season_final,) = season_parents
            if season_final != g.root and not os.path.lexists(season_final):
                dirmap.add(g.root, season_final)

    for v, _ in ok:
        final = finals[v.id]
        run.assign(v, dirmap.to_exec(final), review=v.id in review_ids)
        run.sync_sidecars(v, final, dirmap)

    # extras: inline next to their episode, otherwise at season / show level (plex.py rules)
    planned: list[tuple[MediaItem, ExtraInfo, ReleaseInfo, ReleaseInfo, tuple]] = []
    for v in extras:
        info = v.extra or ExtraInfo(ExtraCategory.OTHER, ExtraScope.SHOW, 0.5, "unknown extra",
                                    needs_review=True)
        rel = _context_release(run, v, g)
        base = copy.deepcopy(run.parse_dir(g.root)) if g.root is not None else None
        if rel is None or base is None:
            run.leave(v, "extra without a show context: left in place")
            continue
        season_dir = _season_dir_between(v, g.root)  # type: ignore[arg-type]
        if season_dir is not None:
            base.season = _season_number(season_dir.name)
        if base.season is None:
            base.season = rel.season
        base.media_type = MediaType.UNKNOWN
        if not base.title:
            base.title = rel.title
        scope = (ExtraScope.EPISODE if base.season is not None and rel.episodes
                 else ExtraScope.SEASON if base.season is not None else ExtraScope.SHOW)
        info = ExtraInfo(info.category, scope, info.confidence, info.reason, info.needs_review)
        key = (base.season, tuple(rel.episodes), info.category)
        planned.append((v, info, rel, base, key))
    counts: dict[tuple, int] = {}
    for *_, key in planned:
        counts[key] = counts.get(key, 0) + 1
    seen: dict[tuple, int] = {}
    for v, info, rel, base, key in planned:
        stem, ext = split_extension(v.source.name, False, run.exts)
        index = None
        if info.scope is ExtraScope.EPISODE and counts[key] > 1:
            seen[key] = seen.get(key, 0) + 1
            index = seen[key]
        built = build_extra_target(
            rel, info, ext, stem, context=base, roots=roots, library=library, settings=settings,
            episode_stem=ep_stems.get((base.season, tuple(rel.episodes))), index=index)
        if built.error is not None or built.filename is None:
            run.fail(v, built.error or "extra target unknown")
            continue
        folders = list(built.folders)
        if g.fixed and g.root is not None:
            folders[0] = g.root.name
        final = parent.joinpath(*folders, built.filename)
        _apply_built(v, built, settings)
        v.confidence = info.confidence
        run.assign(v, dirmap.to_exec(final), review=built.needs_review or info.needs_review)
        run.sync_sidecars(v, final, dirmap)

    _finish_dirs(run, g, dirmap, ok[0][0])


# -- grouping -------------------------------------------------------------------------------------

def _is_series(run: _Run, vids: list[MediaItem], root: Path | None) -> bool:
    if any(v.media_type is MediaType.EPISODE and v.content_override != IGNORE for v in vids):
        return True
    if root is None:
        return False
    rel = run.parse_dir(root)
    return rel.season is not None or rel.media_type in (MediaType.EPISODE, MediaType.SEASON_PACK)


def _build_groups(run: _Run) -> list[_Group]:
    by_root: dict[tuple[Path, bool], list[MediaItem]] = {}
    isolated: list[MediaItem] = []
    for v in run.videos:
        root, fixed = run.release_dir(v)
        if root is None:
            isolated.append(v)
        else:
            by_root.setdefault((root, fixed), []).append(v)
    groups: list[_Group] = []
    for (root, fixed), vids in sorted(by_root.items(), key=lambda kv: str(kv[0][0])):
        series = _is_series(run, vids, root)
        scope = run.scope_of(vids[0])
        gid = f"{'show' if series else 'movie'}:{root}"
        groups.append(_Group(gid, root, fixed, scope, root.parent, vids, series))
    iso_shows: dict[tuple[Path, str], list[MediaItem]] = {}
    for v in sorted(isolated, key=lambda i: str(i.source)):
        if v.content_override == IGNORE or (
                v.media_type is MediaType.SAMPLE and v.content_override is None):
            run.exclude(v, "ignored by user" if v.content_override else "sample: left intact")
            continue
        if v.media_type is MediaType.EPISODE:
            title = title_key(v.release.title) if v.release is not None and v.release.title else ""
            iso_shows.setdefault((v.source.parent, title), []).append(v)
        elif v.media_type is MediaType.EXTRA:
            run.leave(v, "extra without a main video: left in place")
        else:
            groups.append(_Group(f"movie:{v.source}", None, False, run.scope_of(v),
                                 v.source.parent, [v]))
    for (parent, title), vids in iso_shows.items():
        groups.append(_Group(f"show:{parent}:{title}", None, False, run.scope_of(vids[0]),
                             parent, vids, True))
    return groups


def _register(run: _Run, g: _Group) -> None:
    """Give the group id to its videos, their sidecars and the folders under its root."""
    for v in g.videos:
        v.group_id = g.gid
        for sid in v.linked_ids:
            sc = run.by_id.get(sid)
            if sc is not None:
                sc.group_id = g.gid
    if g.root is not None:
        for item in run.items:
            if item.group_id is None and (item.source == g.root or item.source.is_relative_to(g.root)):
                item.group_id = g.gid


def analyze_plex(
    items: list[MediaItem], settings: Settings, parser: ReleaseParser, *,
    cancel: threading.Event | None = None,
    progress: Callable[[int, int], None] | None = None,
    on_item: Callable[[MediaItem], None] | None = None,
    reuse_release: bool = False,
    siblings_cache: dict[tuple[Path, Path | None], list[str]] | None = None,
) -> bool:
    """Classify, group and propose in-place Plex targets; False when cancelled.

    ``reuse_release``: items keep their parsed release (only the content override changed), so the
    parser is not called. ``siblings_cache``: folder listings shared between calls.
    """
    total = len(items)
    for item in items:
        if _cancelled(cancel):
            return False
        item.included = False
        item.parent_id = None
        item.linked_ids = []
        item.traces = []
        item.target_path = None
        item.proposed_name = None
        item.errors = []
        item.group_id = None
        classify_item(item, settings, parser, reuse_release=reuse_release)
        _apply_override(item)
        if on_item is not None:
            on_item(item)
    associate(items)
    for item in items:  # default state: nothing to do
        item.target_path = None
        excluded = item.role is FileRole.VIDEO and not item.is_dir and (
            item.content_override == IGNORE
            or (item.media_type is MediaType.SAMPLE and item.content_override is None))
        item.included = False
        item.status = ItemStatus.EXCLUDED if excluded else ItemStatus.UNCHANGED
        if item.is_dir:
            item.warnings = []
        elif item.role in _SIDECAR_ROLES and item.parent_id is None:
            _add(item.warnings, "not linked to a video: left in place")

    run = _Run(items, settings, parser, siblings_cache=siblings_cache, reuse_release=reuse_release)
    groups = _build_groups(run)
    done = 0
    for g in groups:
        if _cancelled(cancel):
            return False
        _register(run, g)
        if g.series:
            _series(run, g)
        else:
            _film(run, g)
        done += len(g.videos)
        if progress is not None:
            progress(min(done, total), total)
    if progress is not None:
        progress(total, total)
    return True
