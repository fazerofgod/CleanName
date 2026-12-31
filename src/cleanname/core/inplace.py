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
from collections import ChainMap
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from cleanname.core.analysis import is_generic_folder
from cleanname.core.associations import SUBS_FOLDERS, associate, language_from_name, link_sidecar
from cleanname.core.classify import (
    WARN_PLEXIGNORE, classify_item, detect_extra, known_extensions, parser_inputs)
from cleanname.core.cleaner import looks_like_release
from cleanname.core.config import LibraryRoots, Settings
from cleanname.core.film_collections import REVIEW_PREFIX, Decision, Film, assign
from cleanname.core.film_info import film_info
from cleanname.core.tmdb import with_episode_titles
from cleanname.core.formatting import (
    SEASON_DIR_RE,
    apply_word_separator,
    season_dir_number,
)
from cleanname.core import naming_format
from cleanname.core.library import (
    LibraryEntry, LibraryIndex, folder_title_name, is_collection_name, parse_library_folder_name,
    split_date_prefix, title_key)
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
from cleanname.core.normalize import sanitize_component, split_extension, to_nfc as _nfc, truncate_name
from cleanname.core.parsing import ReleaseParser
from cleanname.core.parsing import memo as parse_memo
from cleanname.core.plex import (
    PlexTarget,
    build_episode_target,
    build_extra_target,
    build_movie_target,
    build_personal_name,
    build_sidecar_target,
    descriptive_extra_name,
    merge_context,
)

CONTENT_TYPES: tuple[str, ...] = (
    "movie", "episode", "movie_version", "personal", "special",
    *(c.value for c in ExtraCategory), "ignore")
IGNORE = "ignore"
MOVIE_VERSION = "movie_version"
PERSONAL = "personal"
SPECIAL = "special"
#: scopes an extra of a series can be forced to: stored as ``<category>@<scope>``
SCOPE_CHOICES: dict[str, ExtraScope] = {
    "show": ExtraScope.SHOW, "season": ExtraScope.SEASON, "episode": ExtraScope.EPISODE}
_EXTRA_VALUES = frozenset(c.value for c in ExtraCategory)
WARN_SUBTITLE_LANG = "subtitle language unknown (Plex shows Unknown)"
WARN_VERSIONS_EXTRAS = ("several versions and extras: Plex recommends extras in sub-folders "
                        "(Trailers, Featurettes...); nothing was moved")
SPECIAL_NEEDS_EPISODE = ("special needs an episode number "
                         "(Plex advises making it a show extra instead)")

_SEASON_DIR = SEASON_DIR_RE
_PLEX_TAGS = re.compile(r"\s*(?:\((?:19|20)\d{2}\)|\{[^}]*\})")
_SIDECAR_ROLES = (FileRole.SUBTITLE, FileRole.METADATA, FileRole.IMAGE)


def _same_key(a: str, b: str) -> bool:
    return _nfc(a).casefold() == _nfc(b).casefold()


def _is_plex_name(name: str) -> bool:
    """A folder name without release traits once ``(Year)`` and ``{id}`` tags are removed."""
    stripped = _PLEX_TAGS.sub("", name).strip()
    return bool(stripped) and not looks_like_release(stripped)


def _season_number(name: str) -> int | None:
    return season_dir_number(name)


def split_override(value: str | None) -> tuple[str | None, ExtraScope | None]:
    """``"trailer@season"`` -> ``("trailer", SEASON)``; an override without ``@`` has no scope."""
    if value is None:
        return None, None
    base, _, scope = value.partition("@")
    return base, SCOPE_CHOICES.get(scope)


def is_valid_override(value: str) -> bool:
    """A content type, or an extra category with a scope (``trailer@season``)."""
    base, sep, scope = value.partition("@")
    if not sep:
        return base in CONTENT_TYPES
    return base in _EXTRA_VALUES and scope in SCOPE_CHOICES


#: (key, label) of the content types offered for a video, in display order
CONTENT_CHOICES: list[tuple[str, str]] = [
    ("movie", "Movie"),
    ("episode", "Episode"),
    ("movie_version", "Movie version"),
    ("personal", "Personal / Home video"),
    ("special", "Special"),
    ("trailer", "Trailer"),
    ("behindthescenes", "Behind The Scenes"),
    ("deleted", "Deleted Scene"),
    ("featurette", "Featurette"),
    ("interview", "Interview"),
    ("scene", "Scene"),
    ("short", "Short"),
    ("other", "Other"),
    ("ignore", "Ignore"),
]
CONTENT_LABELS = dict(CONTENT_CHOICES)
assert set(CONTENT_LABELS) == set(CONTENT_TYPES)
ROLE_LABELS = {
    FileRole.SUBTITLE: "Subtitle",
    FileRole.METADATA: "Metadata",
    FileRole.IMAGE: "Image",
    FileRole.FOLDER: "Folder",
}


#: (label, key) of the list filters
TYPE_FILTERS = [
    ("All types", "all"), ("Movies", "movies"), ("Episodes", "episodes"),
    ("Season packs", "season_packs"), ("Extras", "extras"), ("Subtitles", "subtitles"),
    ("Other", "other"), ("With extras / linked files", "linked"),
]
STATUS_FILTERS = [
    ("All statuses", "all"), ("To rename", "to_rename"), ("Ready", "ready"), ("Needs review", "review"),
    ("Conflicts & errors", "problems"), ("Unchanged", "unchanged"), ("Excluded", "excluded"),
    ("Ignored", "ignored"),
]
def type_filter_key(item: MediaItem) -> str:
    """Filter bucket of an item: movies, episodes, season_packs, extras, subtitles or other."""
    mapping = {MediaType.MOVIE: "movies", MediaType.EPISODE: "episodes",
               MediaType.SEASON_PACK: "season_packs", MediaType.EXTRA: "extras"}
    if item.media_type in mapping:
        return mapping[item.media_type]
    return "subtitles" if item.role is FileRole.SUBTITLE else "other"


def is_video(item: MediaItem) -> bool:
    return item.role is FileRole.VIDEO and not item.is_dir


def content_key(item: MediaItem) -> str | None:
    """Current content type of a video: the user's choice, else the analysed one."""
    if not is_video(item):
        return None
    base = (item.content_override or "").partition("@")[0]
    if base in CONTENT_LABELS:
        return base
    if item.media_type is MediaType.MOVIE:
        return "movie"
    if item.media_type is MediaType.EPISODE:
        return "episode"
    if item.media_type is MediaType.EXTRA:
        return (item.extra.category if item.extra is not None else ExtraCategory.OTHER).value
    return None


def content_label(item: MediaItem) -> str:
    """Text of the Content type column: the type of a video, or a fixed label otherwise."""
    if is_video(item):
        key = content_key(item)
        if key is not None:
            return CONTENT_LABELS[key]
        return "Sample" if item.media_type is MediaType.SAMPLE else "Unknown"
    if item.is_dir:
        return "Folder"
    if item.role is FileRole.SUBTITLE:
        lang = item.sidecar.lang if item.sidecar is not None else None
        return f"Subtitle ({lang})" if lang else "Subtitle"
    return ROLE_LABELS.get(item.role, "File")


def transformed_name(item: MediaItem, dir_moves: Mapping[Path, Path], *, show_moves: bool = False) -> str:
    """Final name, with the sub-folders it goes into (``Show - Saison 1/Show - S01E06.mkv``), relative
    to the folder the item sits in once the folders of ``dir_moves`` are renamed. ``show_moves``: a
    target outside that folder reads ``../Other/Name.mkv`` instead of its bare name."""
    target = item.target_path
    if target is None:
        return item.final_name

    def carried(path: Path) -> Path:
        out = path
        if dir_moves:
            for ancestor in path.parents:
                new = dir_moves.get(ancestor)
                if new is not None:
                    out = new / path.relative_to(ancestor)
        return out

    base = carried(item.source.parent)
    if show_moves:
        return os.path.relpath(carried(target), dir_moves.get(item.source.parent, base))
    try:
        return carried(target).relative_to(base).as_posix()
    except ValueError:
        return item.final_name


def _override_base(item: MediaItem) -> str | None:
    return split_override(item.content_override)[0]


def _extra_override(item: MediaItem) -> ExtraCategory | None:
    base = _override_base(item)
    return ExtraCategory(base) if base in _EXTRA_VALUES else None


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
    personal: bool = False
    pack: Path | None = None  # folder of several films this group was split from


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
        self._dirs_by_parent: dict[Path, list[tuple[Path, MediaItem]]] | None = None
        self._under: dict[Path, list[MediaItem]] | None = None
        self._lib_base: dict[Path, tuple[dict[str, list[LibraryEntry]], dict[str, LibraryEntry]]] = {}
        self.exts = known_extensions(settings)
        #: (parent folder, title key) -> the single year known for that show among its folders
        self.year_hints: dict[tuple[Path, str], int] = {}
        #: group id -> (collection decision, folder that holds the collection folder)
        self.collections: dict[str, tuple[Decision, Path]] = {}
        #: (parent folder, title key, season) -> ids of the groups that put episodes in that season
        self.season_claims: dict[tuple[Path, str, int | None], set[str]] = {}

    # -- small helpers ---------------------------------------------------------------------
    def dirs_in(self, parent: Path) -> list[tuple[Path, MediaItem]]:
        """Folder items directly inside ``parent`` (indexed once; same order as ``dirs``)."""
        if self._dirs_by_parent is None:
            index: dict[Path, list[tuple[Path, MediaItem]]] = {}
            for p, d in self.dirs.items():
                index.setdefault(p.parent, []).append((p, d))
            self._dirs_by_parent = index
        return self._dirs_by_parent.get(parent, [])

    def items_under(self, root: Path) -> list[MediaItem]:
        """Items at or below ``root``, in item order. Every item is indexed once under each of its
        ancestors, so a group finds its items without testing all of them (linear overall)."""
        if self._under is None:
            under: dict[Path, list[MediaItem]] = {}
            for item in self.items:
                for p in (item.source, *item.source.parents):
                    under.setdefault(p, []).append(item)
            self._under = under
        return self._under.get(root, [])

    def parse_dir(self, path: Path) -> ReleaseInfo:
        if path not in self._parse:
            known = self.dirs.get(path)
            name = folder_title_name(path)
            if (self.reuse_release and known is not None and known.release is not None
                    and name == path.name):
                self._parse[path] = known.release  # already parsed from this very name
            else:
                self._parse[path] = self.parser.parse(name, is_dir=True)
        return self._parse[path]

    def siblings(self, parent: Path, exclude: Path | None) -> list[str]:
        """Plex-named sub-folders of ``parent`` (minus ``exclude``): listed once per parent."""
        key = (parent, None)
        if key not in self._siblings:
            names: list[str] = []
            try:
                with os.scandir(parent) as it:
                    for e in it:
                        if (e.is_dir(follow_symlinks=False) and not e.name.startswith(".")
                                and not is_generic_folder(e.name) and _is_plex_name(e.name)
                                and not (self.settings.collections.active
                                         and is_collection_name(e.name))):
                            names.append(e.name)
            except OSError:
                pass
            self._siblings[key] = sorted(names)
        names = self._siblings[key]
        if exclude is None or exclude.name not in names:
            return names
        return [n for n in names if n != exclude.name]

    def collection_names(self, parent: Path) -> list[str]:
        try:
            with os.scandir(parent) as it:
                return [e.name for e in it
                        if e.is_dir(follow_symlinks=False) and is_collection_name(e.name)]
        except OSError:
            return []

    def is_collection_folder(self, folder: Path) -> bool:
        """A collection folder (and not the folder of a film that is titled ``… Collection``)."""
        return is_collection_name(folder.name) and not any(
            v.release is not None and title_key(v.release.title or "") == title_key(folder.name)
            for v in self.by_parent.get(folder, []))

    def movie_library(self, parent: Path, exclude: Path | None) -> LibraryIndex:
        """Index of the movie folders of ``parent`` except ``exclude``; parsed once per parent.

        Same answers as ``LibraryIndex.from_folder_names(self.siblings(parent, exclude), [])``, but
        a film only overlays the one title list that loses its own folder.
        """
        base = self._lib_base.get(parent)
        if base is None:
            by_key: dict[str, list[LibraryEntry]] = {}
            entries: dict[str, LibraryEntry] = {}
            for name in self.siblings(parent, None):
                entry = entries[name] = parse_library_folder_name(name)
                by_key.setdefault(title_key(entry.title), []).append(entry)
            base = self._lib_base[parent] = (by_key, entries)
        by_key, entries = base
        index = LibraryIndex([], [])
        gone = entries.get(exclude.name) if exclude is not None else None
        if gone is None:
            index._movie_idx = by_key
        else:
            key = title_key(gone.title)
            index._movie_idx = ChainMap({key: [e for e in by_key[key] if e is not gone]}, by_key)
        return index

    def show_names(self, parent: Path, root: Path | None) -> list[str]:
        """Existing show folders of ``parent`` that new episodes may join, one per show.

        Several folders of the same show (``Show`` and ``Show (2008)``) are merged into the one
        that has the year; when they carry different years they are different shows and all stay
        candidates (the match is then ambiguous and flagged for review). ``root`` (the group's
        own folder) only counts when another folder of the same show exists.
        """
        by_key: dict[str, list[str]] = {}
        for name in self.siblings(parent, None):
            by_key.setdefault(title_key(parse_library_folder_name(name).title), []).append(name)
        out: list[str] = []
        for names in by_key.values():
            several = len(names) > 1
            years = {parse_library_folder_name(n).year for n in names} - {None}
            if several and len(years) == 1:
                names = [next(n for n in names if parse_library_folder_name(n).year is not None)]
            elif several and not years:
                names = names[:1]
            out.extend(n for n in names if several or root is None or n != root.name)
        return sorted(out)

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
            if sc.role is FileRole.SUBTITLE and not (sc.sidecar is not None and sc.sidecar.lang):
                sc.warnings.append(WARN_SUBTITLE_LANG)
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
        if is_generic_folder(folder.name) or (
                self.settings.collections.active and self.is_collection_folder(folder)):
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
    ov, scope = split_override(item.content_override)
    if ov is None or ov == IGNORE or item.is_dir or item.role is not FileRole.VIDEO:
        return
    if ov in ("movie", MOVIE_VERSION, PERSONAL):
        item.media_type, item.extra = MediaType.MOVIE, None
    elif ov in ("episode", SPECIAL):
        item.media_type, item.extra = MediaType.EPISODE, None
    elif ov in _EXTRA_VALUES:
        item.media_type = MediaType.EXTRA
        item.extra = ExtraInfo(ExtraCategory(ov), scope or ExtraScope.MOVIE, 1.0,
                               "chosen by the user")
    else:
        return
    item.confidence = 1.0
    item.included = True
    item.status = ItemStatus.READY


def _file_name(stem: str, ext: str, settings: Settings) -> str:
    safe = sanitize_component(stem, portable=settings.clean.portable_names,
                              colon_replacement=settings.clean.colon_replacement)
    safe = apply_word_separator(safe, settings.clean.word_separator)
    safe, _ = truncate_name(safe, ext)
    return safe + ext


def _size(item: MediaItem) -> int:
    return item.size or 0


# -- movies ---------------------------------------------------------------------------------------

def _words(text: str) -> frozenset[str]:
    """Accent-folded, case-folded words of a title."""
    folded = unicodedata.normalize("NFKD", text.casefold())
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    return frozenset(re.findall(r"\w+", folded))


def _overlap(folder_title: str, title: str) -> float:
    """Share of the folder title words found in ``title`` (0 when either is empty)."""
    fw = _words(folder_title)
    return len(fw & _words(title)) / len(fw) if fw else 0.0


#: most stray words a file title may add to the folder title before the file title is kept
_MAX_PARASITE_WORDS = 2


def _movie_release(run: _Run, main: MediaItem, root: Path | None) -> ReleaseInfo:
    """Release used to name a movie: the folder wins when the file has no (or a chosen) title.

    Title choice: when the folder title (2 words or more) and the file title carry the same year
    and the file title is the folder title plus at most 2 stray words ("Avengers Endgame encore"
    in "Avengers Endgame 2019"), the folder title wins; otherwise the file title is kept.
    """
    rel = copy.deepcopy(main.release) if main.release is not None else ReleaseInfo()
    if root is None:
        return rel
    folder = run.parse_dir(root)
    if not folder.title:
        return rel
    if main.content_override in ("movie", MOVIE_VERSION) or not rel.title:
        rel.title = folder.title
        rel.year = folder.year or rel.year
        return rel
    fw = _words(folder.title)
    if (rel.title and len(fw) >= 2 and folder.year is not None and folder.year == rel.year
            and fw < _words(rel.title) and len(_words(rel.title) - fw) <= _MAX_PARASITE_WORDS):
        rel.title = folder.title
        return rel
    return merge_context(rel, folder)


def _best_overlap(pool: list[MediaItem], folder_title: str | None) -> list[MediaItem]:
    """Videos whose title best covers the folder title; else those with a year; else all."""
    if folder_title:
        scored = [(_overlap(folder_title, v.release.title), v) for v in pool
                  if v.release is not None and v.release.title]
        best = max((sc for sc, _ in scored), default=0.0)
        if best > 0:
            return [v for sc, v in scored if sc == best]
    dated = [v for v in pool if v.release is not None and v.release.year is not None]
    return dated or pool


def _pick_mains(run: _Run, live: list[MediaItem], root: Path | None) -> list[MediaItem]:
    forced = [v for v in live if v.content_override == "movie"]
    if forced:
        return forced
    pool = [v for v in live if v.media_type is not MediaType.EXTRA
            and v.content_override != MOVIE_VERSION]
    if not pool:  # all videos are versions chosen by the user: the biggest is the main one
        pool = [v for v in live if v.content_override == MOVIE_VERSION]
    if not pool:  # only keyword-detected "extras" (weak evidence) may still be the movie
        pool = [v for v in live if v.extra is not None and v.extra.confidence < 0.8]
        if not pool:
            return []
        _add(pool[0].warnings, "main video guessed by size")
    key = title_key(run.parse_dir(root).title or "") if root is not None else ""
    matched = [v for v in pool if key and v.release is not None and v.release.title
               and title_key(v.release.title) == key]
    pick = matched or _best_overlap(pool, run.parse_dir(root).title if root is not None else None)
    parts = [v for v in pick if v.release is not None and v.release.part]
    if len(parts) >= 2:
        return parts
    pick = [v for v in pick if not _written_label(v)] or pick  # "Heat (1995).mkv" before "… - version 2.mkv"
    return [max(pick, key=lambda v: (_size(v), str(v.source)))]


_RES_WORD = re.compile(r"^(?:\d{3,4}[pi]|sd|hd|uhd|4k|8k|fhd|qhd)$", re.I)
_TRAILING_LABEL = re.compile(r"\s-\s([^-]+)$")
_VERSION_LABEL = re.compile(r"\(\d{4}\)\s-\s([^-]+)$")


def _norm_resolution(text: str) -> str:
    low = text.lower()
    return low if re.fullmatch(r"\d{3,4}[pi]", low) else text.upper()


def _known_resolution(item: MediaItem) -> str | None:
    """Resolution of a video: from its release, else a trailing `` - SD`` / `` - 720p`` of its name."""
    if item.release is not None and item.release.resolution:
        return _norm_resolution(item.release.resolution)
    m = _TRAILING_LABEL.search(item.source.stem)
    if m and _RES_WORD.match(m.group(1).strip()):
        return _norm_resolution(m.group(1).strip())
    return None


def _written_label(item: MediaItem) -> str | None:
    """Plex version label the name already has: ``version 2`` in ``Heat (1995) - version 2``."""
    m = _VERSION_LABEL.search(item.source.stem)
    return m.group(1).strip() if m else None


def _same_movie(a: MediaItem, b: MediaItem) -> bool:
    if a.release is None or b.release is None or not a.release.title or not b.release.title:
        return False
    return (title_key(a.release.title) == title_key(b.release.title)
            and a.release.year == b.release.year)


def _pick_versions(live: list[MediaItem], mains: list[MediaItem]) -> list[MediaItem]:
    """Other videos of the movie group that are versions of the single main video.

    Versions: videos the user marked ``movie_version``, plus videos with the same title and the
    same year as the main one (Plex multi-version movies).
    """
    if len(mains) != 1 or (mains[0].release is not None and mains[0].release.part):
        return [v for v in live if v.content_override == MOVIE_VERSION and v not in mains]
    main = mains[0]
    out: list[MediaItem] = []
    for v in live:
        if v is main or v.content_override == IGNORE:
            continue
        forced = v.content_override == MOVIE_VERSION
        auto = (v.media_type is MediaType.MOVIE and v.content_override is None
                and not (v.release is not None and v.release.part) and _same_movie(main, v))
        if forced or auto:
            out.append(v)
    return out


def _version_labels(main: MediaItem, versions: list[MediaItem]) -> dict[str, str | None]:
    """Plex version label of each video (None: bare name).

    Choice: when EVERY video has a known, distinct resolution (``1080p``, ``SD``...), all take
    `` - <resolution>`` (this keeps the Plex example ``Pulp Fiction (1994) - 1080p.mkv`` +
    ``- SD.m4v`` unchanged). Otherwise the biggest video (the main one) keeps the bare name and
    the others take their resolution when it is known and unique, else `` - Version N`` (N from 2,
    biggest first). A label already written in the name counts like a resolution.
    """
    ordered = [main, *sorted(versions, key=lambda v: (-_size(v), str(v.source)))]
    res = {v.id: _written_label(v) or _known_resolution(v) for v in ordered}
    keys = [r.casefold() for r in res.values() if r]
    if len(keys) == len(ordered) and len(set(keys)) == len(keys):
        return dict(res)
    labels: dict[str, str | None] = {main.id: None}
    used: set[str] = set()
    number = 2
    written = {r.casefold() for r in res.values() if r}
    for v in ordered[1:]:
        r = res[v.id]
        if r and r.casefold() not in used and r.casefold() != (res[main.id] or "").casefold():
            labels[v.id] = r
            used.add(r.casefold())
        else:
            while f"version {number}" in written:
                number += 1
            labels[v.id] = f"Version {number}"
            number += 1
    return labels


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


class NeighboursNeeded(Exception):
    """A film of a partial run changed what collections depend on: its neighbours must be analysed too."""


def _plan_collections(run: _Run, groups: list[_Group], partial: bool = False) -> None:
    """Collection decision of every movie group, per folder. A pack whose films all go to the same
    collection gets it next to the pack, else inside as usual.

    ``partial``: the neighbours are not in the run, so each film must be the one its last decision was
    made for (else :class:`NeighboursNeeded`)."""
    if not run.settings.collections.active:
        return
    entries: list[tuple[_Group, Film, Path]] = []
    leads: dict[str, tuple[MediaItem, str]] = {}
    for g in groups:
        if g.series or g.personal:
            continue
        live = [v for v in g.videos if v.content_override != IGNORE
                and not (v.media_type is MediaType.SAMPLE and v.content_override is None)]
        mains = _pick_mains(run, sorted(live, key=lambda i: str(i.source)), g.root)
        if not mains:
            continue
        rel = _movie_release(run, mains[0], g.root)
        if not rel.title:
            continue
        inside = g.parent.name if is_collection_name(g.parent.name) else None
        if g.root is None and inside is None:  # already in a folder of its own that is not renamed
            own = parse_library_folder_name(folder_title_name(g.parent))
            if title_key(own.title) == title_key(rel.title) and own.year == rel.year:
                continue
        nfo = [run.by_id[s].source for s in mains[0].linked_ids
               if s in run.by_id and run.by_id[s].role is FileRole.METADATA]
        info = film_info(mains[0], nfo, run.settings, own_folder=g.root)
        place = g.parent.parent if inside else g.parent
        if g.pack is not None and not inside and g.pack.parent.is_relative_to(g.scope):
            place = g.pack.parent
        entries.append((g, Film(g.gid, rel.title, rel.year, info, inside), place))
        leads[g.gid] = (mains[0], repr((str(mains[0].source), rel.title, rel.year, info, inside, str(place))))
    if partial:
        known = {id(lead) for lead, _ in leads.values()}
        if any(lead.film is None or lead.film[0] != basis for lead, basis in leads.values()) or any(
                v.film is not None and id(v) not in known for v in run.videos):
            raise NeighboursNeeded
        for gid, (lead, _) in leads.items():
            _, *choice, where = lead.film  # type: ignore[misc]
            run.collections[gid] = (Decision(*choice), Path(where))
        return

    def decide() -> dict[str, tuple[Decision, Path]]:
        places: dict[Path, list[Film]] = {}
        for _, film, place in entries:
            places.setdefault(place, []).append(film)
        out: dict[str, tuple[Decision, Path]] = {}
        for place, films in places.items():
            for key, d in assign(films, run.collection_names(place), run.settings).items():
                out[key] = (d, place)
        return out

    run.collections = decide()
    packs: dict[Path, set[str | None]] = {}
    for g, _, _ in entries:
        if g.pack is not None:
            d = run.collections[g.gid][0]
            packs.setdefault(g.pack, set()).add(None if d.review else d.folder)
    split = {p for p, found in packs.items() if len(found) != 1 or None in found}
    if split:
        entries = [(g, film, g.parent if g.pack in split else place) for g, film, place in entries]
        run.collections = decide()
    for v in run.videos:
        v.film = None
    for gid, (lead, basis) in leads.items():
        d, where = run.collections[gid]
        lead.film = [basis, d.folder, d.review, d.prefix, d.source, str(where)]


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
    versions = _pick_versions(live, mains) if mains else []
    labels = _version_labels(mains[0], versions) if versions else {}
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
    # "One folder per movie" off: a loose movie (no folder of its own) is only renamed in place and
    # never matched with a library folder; its versions and extras stay side by side with it.
    loose = g.root is None and not settings.naming.movie_folders
    library = LibraryIndex([], []) if loose else run.movie_library(parent, g.root)
    roots = LibraryRoots(movies=str(parent))
    decision, place = run.collections.get(g.gid, (Decision(), parent))
    inside = is_collection_name(parent.name)  # it stays there, never nested a second time
    home = parent
    if not inside and decision.folder and not decision.review:
        home = place / decision.folder
    # date prefix of the film folder: the decided one; mode off (or year unknown) keeps the current one
    own = g.root or parent
    old = split_date_prefix(own.name)[0] if is_collection_name(own.parent.name) else None
    prefix = decision.prefix if not decision.review else None
    if old is not None and (decision.review or not settings.collections.active):
        prefix = old
    built0 = build_movie_target(rel0, mains[0].source.suffix, roots=roots, library=library,
                                settings=settings)
    if built0.error is not None or not built0.folders:
        for v in live:
            run.fail(v, built0.error or "movie target unknown")
        return
    folder = built0.folders[-1]
    if prefix and (inside or home != parent):
        folder, _ = truncate_name(f"{prefix} - {folder}", "")
    dirmap = _DirMap()
    if g.root is not None:
        target_dir = home / folder
        merged = _foreign_exists(target_dir, g.root)
        if not merged and g.root.name != folder:
            dirmap.add(g.root, target_dir)
    else:
        if home != parent:
            target_dir = home if loose else home / folder
        elif old is not None and title_key(folder_title_name(parent)) == title_key(built0.folders[-1]):
            target_dir = parent.with_name(folder)  # its own folder under a date prefix: not nested
            dirmap.add(parent, target_dir)
        else:
            target_dir = parent if loose or _same_key(parent.name, folder) else parent / folder

    finals: dict[str, Path] = {}
    for v in versions:
        v.media_type, v.extra = MediaType.MOVIE, None
    for main in [*mains, *versions]:
        rel = _movie_release(run, main, g.root)
        built = build_movie_target(rel, main.source.suffix, roots=roots, library=library,
                                   settings=settings, version=labels.get(main.id))
        if built.error is not None or built.filename is None:
            run.fail(main, built.error or "movie target unknown")
            continue
        main.errors = []
        _apply_built(main, built, settings)
        final = target_dir / built.filename
        finals[main.id] = final
        run.assign(main, dirmap.to_exec(final), review=built.needs_review)
        if decision.review:
            _add(main.warnings, REVIEW_PREFIX + decision.review)
            if main.status is ItemStatus.READY:  # nothing to do stays UNCHANGED
                main.status = ItemStatus.REVIEW
        run.sync_sidecars(main, final, dirmap)

    # extras: Plex inline suffix next to the movie, with an index when names collide
    extras = [v for v in live if v not in mains and v not in versions]
    if versions and extras:
        _add(mains[0].warnings, WARN_VERSIONS_EXTRAS)
    planned: list[tuple[MediaItem, ExtraInfo, str, str]] = []
    for v in extras:
        info = v.extra
        if (cat := _extra_override(v)) is not None:
            info = v.extra or ExtraInfo(cat, ExtraScope.MOVIE, 1.0, "user")
        if info is None:  # not the main video: its own name may say what it is ("Bêtisier")
            info = detect_extra(v.source, None, settings)
            if info is not None:
                v.warnings = [w for w in v.warnings if w != "year missing"]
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


def _keeps_folder_spelling(run: _Run, g: _Group, eps: list[MediaItem]) -> bool:
    """The group's folder is already a clean show name (no year, no release traits) that names the
    episodes' show: its capitals are the user's choice, not a release shout (``HE, OUA-OUA``)."""
    if g.root is None or not _is_plex_name(g.root.name):
        return False
    key = title_key(run.parse_dir(g.root).title or "")
    return bool(key) and all(
        v.release is not None and title_key(v.release.title or "") == key for v in eps)


def _series(run: _Run, g: _Group) -> None:
    settings = run.settings
    eps: list[MediaItem] = []
    extras: list[MediaItem] = []
    for v in sorted(g.videos, key=lambda i: str(i.source)):
        if v.content_override == IGNORE:
            run.exclude(v, "ignored by user")
        elif v.media_type is MediaType.SAMPLE and v.content_override is None:
            run.exclude(v, "sample: left intact")
        elif _override_base(v) in ("movie", MOVIE_VERSION):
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
    if _keeps_folder_spelling(run, g, eps):  # "HE, OUA-OUA/": the show folder's own spelling stays
        settings = replace(settings, clean=replace(settings.clean, title_case="preserve"))
    parent = g.parent
    shows = [g.root.name] if g.fixed and g.root is not None else run.show_names(parent, g.root)
    library = LibraryIndex.from_folder_names([], shows)
    roots = LibraryRoots(tv=str(parent))

    finals: dict[str, Path] = {}
    ok: list[tuple[MediaItem, list[str]]] = []
    review_ids: set[str] = set()
    ep_stems: dict[tuple[int | None, tuple[int, ...]], str] = {}
    season_names: dict[int, str] = {}  # season number -> folder name given by the season format
    show_title: tuple[str | None, int | None] = (None, None)
    for v in eps:
        rel = _context_release(run, v, g)
        if rel is None:
            run.fail(v, "release not parsed")
            continue
        if v.content_override == SPECIAL:
            if not rel.episodes:
                run.fail(v, SPECIAL_NEEDS_EPISODE)
                continue
            rel.season = 0
        elif (rel.is_special and rel.episodes and v.release is not None
              and v.release.season in (None, 0)):
            rel.season = 0  # detected special: Season 00
        if rel.year is None and rel.title and not g.fixed:
            rel.year = run.year_hints.get((parent, title_key(rel.title)))
        rel = with_episode_titles(rel, settings)
        built = build_episode_target(rel, v.source.suffix, roots=roots, library=library,
                                     settings=settings)
        if built.error is not None or built.filename is None:
            run.fail(v, built.error or "episode target unknown")
            continue
        folders = list(built.folders)
        if g.fixed and g.root is not None:
            folders[0] = g.root.name
        if rel.season is not None and len(folders) > 1:
            season_names.setdefault(rel.season, folders[1])
        if show_title[0] is None:
            show_title = (rel.title, rel.year)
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
        season_dirs = [d for p, d in run.dirs_in(g.root) if _SEASON_DIR.match(p.name)]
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
                    want = n is not None and (season_names.get(n) or naming_format.season_folder_name(
                        settings.naming, naming_format.fields_for(
                            show_title[0], show_title[1], season=n), settings.clean))
                    if n is not None and want and d.source.name != want:
                        dirmap.add(d.source, show_final / want)
        elif len(season_parents) == 1 and len(ok) == len(eps):
            (season_final,) = season_parents
            # the release folder becomes the season folder only when no other group (another
            # episode folder, loose episodes) feeds the same season: else they would all collide
            # on one rename and each episode would get its own folder
            # a folder cannot be renamed into itself (show folder holding loose episodes)
            if (not season_final.is_relative_to(g.root) and not os.path.lexists(season_final)
                    and not _season_shared(run, g, ok)):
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
        forced_scope = split_override(v.content_override)[1]
        info = ExtraInfo(info.category, forced_scope or scope, info.confidence, info.reason,
                         info.needs_review)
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


# -- personal / home videos ----------------------------------------------------------------------

def _personal(run: _Run, g: _Group) -> None:
    """Personal media: the name is kept (cleaned), no folder is created, no year is required."""
    for v in g.videos:
        stem, ext = split_extension(v.source.name, False, run.exts)
        v.media_type, v.extra = MediaType.MOVIE, None
        final = v.source.with_name(build_personal_name(stem, ext, run.settings))
        v.errors = []
        v.confidence = 1.0
        run.assign(v, final)
        run.sync_sidecars(v, final, _DirMap())


# -- grouping -------------------------------------------------------------------------------------

def _is_series(run: _Run, vids: list[MediaItem], root: Path | None) -> bool:
    if any(v.media_type is MediaType.EPISODE and v.content_override != IGNORE for v in vids):
        return True
    if root is None:
        return False
    rel = run.parse_dir(root)
    return rel.season is not None or rel.media_type in (MediaType.EPISODE, MediaType.SEASON_PACK)


def _film_key(v: MediaItem) -> tuple[str, int | None] | None:
    """``(title key, year)`` of a video analysed as a movie, else None."""
    if (v.media_type is not MediaType.MOVIE or v.release is None or not v.release.title
            or v.content_override in (IGNORE, PERSONAL)):
        return None
    return title_key(v.release.title), v.release.year


def _split_films(run: _Run, root: Path, vids: list[MediaItem]) -> list[_Group] | None:
    """One movie group per distinct ``(title, year)`` when a folder holds several unrelated films.

    Only when no film matches the folder title (a pack folder) and at least 2 videos are real
    films: each has a detected year or a full release name, and their titles differ. The folder is
    left as it is and each film takes its own ``Title (Year)/`` folder like an isolated film.

    A film of the folder title does not make bonuses of films of another year: ``300/`` holding
    ``300 (2006)`` and ``300 - Rise of an Empire (2014)`` is a pack too. When the folder itself has a
    year (``Rocky (1976)/``) it stays the folder of its film and the others go next to it. Anything
    else is a deliberate grouping (main film + extras) and stays one group.
    """
    keyed: dict[tuple[str, int | None], list[MediaItem]] = {}
    for v in sorted(vids, key=lambda i: str(i.source)):
        key = _film_key(v)
        if (key is not None and v.content_override not in ("movie", MOVIE_VERSION)
                and (key[1] is not None or looks_like_release(v.source.stem))):
            keyed.setdefault(key, []).append(v)
    if len(keyed) < 2:
        return None
    folder_key = title_key(run.parse_dir(root).title or "")
    groups: list[_Group] = []
    if years := {k[1] for k in keyed if folder_key and k[0] == folder_key}:
        year = run.parse_dir(root).year
        others = {k: films for k, films in keyed.items() if k[1] is not None and k[1] != year}
        if None in years or (year not in years if year is not None else len({k[1] for k in others}) < 2):
            return None
        if year is not None:
            if not others:
                return None
            groups = [_Group(f"movie:{root}:{key}:{y}", None, False, run.scope_of(films[0]), root.parent, films)
                      for (key, y), films in others.items()]
            gone = {id(v) for g in groups for v in g.videos}
            rest = [v for v in vids if id(v) not in gone]
            return [_Group(f"movie:{root}", root, False, run.scope_of(rest[0]), root.parent, rest), *groups]
    for (key, year), films in keyed.items():
        groups.append(_Group(f"movie:{root}:{key}:{year}", None, False, run.scope_of(films[0]),
                             films[0].source.parent, films, pack=root))
    taken = {id(v) for g in groups for v in g.videos}
    for v in vids:
        if id(v) in taken:
            continue
        if v.media_type is MediaType.SAMPLE and v.content_override is None:
            run.exclude(v, "sample: left intact")
        elif v.content_override == IGNORE:
            run.exclude(v, "ignored by user")
        else:
            run.leave(v, "extra without a main video: left in place")
    return groups


def _folder_is_movie(run: _Run, root: Path) -> bool:
    rel = run.parse_dir(root)
    return rel.season is None and rel.media_type not in (MediaType.EPISODE, MediaType.SEASON_PACK)


def _stray_episodes(run: _Run, root: Path, vids: list[MediaItem]) -> list[MediaItem]:
    """Episodes lying in a movie folder next to a real film: they belong to their series."""
    if not _folder_is_movie(run, root):
        return []
    folder_key = title_key(run.parse_dir(root).title or "")
    live = [v for v in vids if v.content_override != IGNORE
            and not (v.media_type is MediaType.SAMPLE and v.content_override is None)]
    if not folder_key or not any(
            v.media_type is MediaType.MOVIE and v.release is not None and v.release.title
            and title_key(v.release.title) == folder_key for v in live):
        return []
    return [v for v in live if v.media_type is MediaType.EPISODE and v.content_override is None
            and v.release is not None and v.release.title
            and title_key(v.release.title) != folder_key]


def _generic_parent(run: _Run, v: MediaItem) -> Path:
    """Folder an isolated episode is attached to: the show folder of its generic folder's parent
    when it exists there (``Videos/Show - S01E01.mkv`` joins ``Show (Year)`` next to ``Videos``)."""
    folder = v.source.parent
    scope = run.scope_of(v)
    if (folder != scope and is_generic_folder(folder.name) and folder.parent != folder
            and (folder.parent == scope or scope in folder.parent.parents)
            and v.release is not None and v.release.title):
        key = title_key(v.release.title)
        if any(title_key(parse_library_folder_name(n).title) == key
               for n in run.siblings(folder.parent, None)):
            return folder.parent
    return folder


def _build_groups(run: _Run) -> list[_Group]:
    by_root: dict[tuple[Path, bool], list[MediaItem]] = {}
    isolated: list[MediaItem] = []
    groups: list[_Group] = []
    for v in run.videos:
        if v.content_override == PERSONAL:
            groups.append(_Group(f"personal:{v.source}", None, False, run.scope_of(v),
                                 v.source.parent, [v], personal=True))
            continue
        root, fixed = run.release_dir(v)
        if root is None:
            isolated.append(v)
        else:
            by_root.setdefault((root, fixed), []).append(v)
    stray: list[tuple[Path, MediaItem]] = []
    for (root, fixed), vids in sorted(by_root.items(), key=lambda kv: str(kv[0][0])):
        if not fixed:
            moved = _stray_episodes(run, root, vids)
            if moved:
                stray.extend((root.parent, v) for v in moved)
                vids = [v for v in vids if v not in moved]
        series = _is_series(run, vids, root)
        if not series and not fixed:
            split = _split_films(run, root, vids)
            if split is not None:
                groups.extend(split)
                continue
        scope = run.scope_of(vids[0])
        gid = f"{'show' if series else 'movie'}:{root}"
        groups.append(_Group(gid, root, fixed, scope, root.parent, vids, series))
    iso_shows: dict[tuple[Path, str], list[MediaItem]] = {}
    iso_films: dict[tuple[Path, tuple[str, int | None]], _Group] = {}
    for v in sorted(isolated, key=lambda i: str(i.source)):
        if v.content_override == IGNORE or (
                v.media_type is MediaType.SAMPLE and v.content_override is None):
            run.exclude(v, "ignored by user" if v.content_override else "sample: left intact")
            continue
        if v.media_type is MediaType.EPISODE:
            title = title_key(v.release.title) if v.release is not None and v.release.title else ""
            iso_shows.setdefault((_generic_parent(run, v), title), []).append(v)
        elif v.media_type is MediaType.EXTRA:
            run.leave(v, "extra without a main video: left in place")
        else:
            key = _film_key(v)
            film = iso_films.get((v.source.parent, key)) if key is not None else None
            if film is not None:  # same title and year next to it: another version of the movie
                film.videos.append(v)
                continue
            g = _Group(f"movie:{v.source}", None, False, run.scope_of(v), v.source.parent, [v])
            groups.append(g)
            if key is not None:
                iso_films[(v.source.parent, key)] = g
    for parent, v in stray:
        title = title_key(v.release.title) if v.release is not None and v.release.title else ""
        iso_shows.setdefault((parent, title), []).append(v)
    for (parent, title), vids in iso_shows.items():
        groups.append(_Group(f"show:{parent}:{title}", None, False, run.scope_of(vids[0]),
                             parent, vids, True))
    return groups


def _season_shared(run: _Run, g: _Group, ok: list[tuple[MediaItem, list[str]]]) -> bool:
    """True when another group also puts episodes of the same show season in the same parent."""
    for v, _ in ok:
        rel = _context_release(run, v, g)
        if rel is not None and rel.title:
            key = (g.parent, title_key(rel.title), rel.season)
            if run.season_claims.get(key, set()) - {g.gid}:
                return True
    return False


def _collect_year_hints(run: _Run, groups: list[_Group]) -> None:
    """When all folders of one show (same title key, same parent) agree on a single year, the
    folders without a year take it, so they end up in the same ``Show (Year)`` folder."""
    years: dict[tuple[Path, str], set[int]] = {}
    run.season_claims = {}
    for g in groups:
        if not g.series:
            continue
        for v in g.videos:
            rel = _context_release(run, v, g) if v.media_type is MediaType.EPISODE else None
            if rel is not None and rel.title:
                run.season_claims.setdefault(
                    (g.parent, title_key(rel.title), rel.season), set()).add(g.gid)
            if g.fixed:
                continue
            if rel is not None and rel.title and rel.year:
                years.setdefault((g.parent, title_key(rel.title)), set()).add(rel.year)
    run.year_hints = {key: next(iter(ys)) for key, ys in years.items() if len(ys) == 1}


def _register(run: _Run, g: _Group) -> None:
    """Give the group id to its videos, their sidecars and the folders under its root."""
    for v in g.videos:
        v.group_id = g.gid
        for sid in v.linked_ids:
            sc = run.by_id.get(sid)
            if sc is not None:
                sc.group_id = g.gid
    if g.root is not None:
        for item in run.items_under(g.root):
            if item.group_id is None:
                item.group_id = g.gid


def _plexignore_warnings(items: list[MediaItem]) -> None:
    """Warn on videos below a folder holding a ``.plexignore`` (read-only look, no action)."""
    cache: dict[Path, bool] = {}

    def has_ignore(folder: Path) -> bool:
        if folder not in cache:
            cache[folder] = os.path.lexists(folder / ".plexignore")
        return cache[folder]

    for item in items:
        if item.is_dir or item.role is not FileRole.VIDEO:
            continue
        scope = item.scope_root or item.source.parent
        folders = [item.source.parent]
        if scope in item.source.parents:
            folders = list(item.source.parents[: list(item.source.parents).index(scope) + 1])
        if any(has_ignore(f) for f in folders):
            _add(item.warnings, WARN_PLEXIGNORE)


def analyze_plex(
    items: list[MediaItem], settings: Settings, parser: ReleaseParser, *,
    cancel: threading.Event | None = None,
    progress: Callable[[int, int], None] | None = None,
    on_item: Callable[[MediaItem], None] | None = None,
    reuse_release: bool = False,
    siblings_cache: dict[tuple[Path, Path | None], list[str]] | None = None,
    partial: bool = False,
) -> bool:
    """Classify, group and propose in-place Plex targets; False when cancelled.

    ``reuse_release``: items keep their parsed release (only the content override changed), so the
    parser is not called. ``siblings_cache``: folder listings shared between calls. ``partial``: only some
    groups of a shortcut; :class:`NeighboursNeeded` when their collections depend on the other ones.
    """
    half = len(items)
    total = 2 * half  # one consistent scale: first half parses names, second half builds groups
    naming_format.activate(settings.naming)
    try:
        if not reuse_release and not _prefetch_parses(items, settings, parser, cancel, progress, half):
            return False
        return _analyze_plex(items, settings, parser, cancel, progress, on_item, reuse_release,
                             siblings_cache, half, total, partial)
    finally:
        parse_memo.flush()  # names parsed by the group phase too: one write per analysis


def _prefetch_parses(items: list[MediaItem], settings: Settings, parser: ReleaseParser,
                     cancel: threading.Event | None,
                     progress: Callable[[int, int], None] | None, half: int) -> bool:
    """Parse every name up front (memoised, parallel when many); progress fills the first half."""
    exts = known_extensions(settings)
    keys = [k for item in items for k in parser_inputs(item, settings, exts)]

    def report(done: int, count: int) -> None:
        if progress is not None and count:
            progress(half * done // count, 2 * half)

    if not parse_memo.prefetch(parser, keys, cancel=cancel, progress=report):  # type: ignore[arg-type]
        return False
    if progress is not None:
        progress(half, 2 * half)
    return True


def _analyze_plex(
    items: list[MediaItem], settings: Settings, parser: ReleaseParser,
    cancel: threading.Event | None, progress: Callable[[int, int], None] | None,
    on_item: Callable[[MediaItem], None] | None, reuse_release: bool,
    siblings_cache: dict[tuple[Path, Path | None], list[str]] | None, half: int, total: int,
    partial: bool = False,
) -> bool:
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

    _plexignore_warnings(items)
    run = _Run(items, settings, parser, siblings_cache=siblings_cache, reuse_release=reuse_release)
    groups = _build_groups(run)
    _collect_year_hints(run, groups)
    _plan_collections(run, groups, partial)
    done = 0
    videos_total = sum(len(g.videos) for g in groups) or 1
    for g in groups:
        if _cancelled(cancel):
            return False
        _register(run, g)
        if g.personal:
            _personal(run, g)
        elif g.series:
            _series(run, g)
        else:
            _film(run, g)
        done += len(g.videos)
        if progress is not None:
            progress(half + half * min(done, videos_total) // videos_total, total)
    if progress is not None:
        progress(total, total)
    return True
