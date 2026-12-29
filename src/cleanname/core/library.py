"""Plex library index: existing movie/show folders and title matching (read-only)."""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from cleanname.core.config import LibraryRoots
from cleanname.core.normalize import collapse_spaces, to_nfc

_ID_GROUP = re.compile(r"\s*\{([A-Za-z]+)-([^{}]+)\}\s*$")
_YEAR_GROUP = re.compile(r"\s*\((\d{4})\)\s*$")
_DROPPED_PUNCT = re.compile(r"['’‘`.,:;!?\"“”\-–—]")


_COLLECTION = re.compile(r"^.+[ .]collection$", re.IGNORECASE)
_DATE_PREFIX = re.compile(r"^((\d{4})(?:-\d{2}-\d{2})?) - (?=.)")


def is_collection_name(name: str) -> bool:
    """``<something> Collection`` (release packs with tags after the word do not match)."""
    return bool(_COLLECTION.match(name))


def split_date_prefix(name: str) -> tuple[str | None, str]:
    """``1981 - Title (1981)`` -> ``("1981", "Title (1981)")``. ``2001 - A Space Odyssey (1968)`` has no
    prefix: the release year of the folder tells them apart (one year of tolerance)."""
    m = _DATE_PREFIX.match(name)
    if m is None:
        return None, name
    year = parse_library_folder_name(name[m.end():]).year
    if year is not None and abs(year - int(m[2])) > 1:
        return None, name
    return m[1], name[m.end():]


def folder_title_name(path: Path) -> str:
    """Name of a film folder as it must be parsed: inside a collection, without its date prefix."""
    return split_date_prefix(path.name)[1] if is_collection_name(path.parent.name) else path.name


@dataclass(slots=True)
class LibraryEntry:
    """One existing library folder, split into title, year and provider ids."""

    folder_name: str
    title: str
    year: int | None = None
    provider_ids: dict[str, str] = field(default_factory=dict)
    parent: str | None = None  # collection folder holding it


def parse_library_folder_name(name: str) -> LibraryEntry:
    """Parse ``Title (Year) {tmdb-1} {imdb-tt2}``, ``Title (Year)`` or ``Title``."""
    rest = to_nfc(name)
    ids: dict[str, str] = {}
    while (m := _ID_GROUP.search(rest)) is not None:
        key = m.group(1).lower()
        if key != "edition":
            ids.setdefault(key, m.group(2).strip())
        rest = rest[: m.start()]
    year: int | None = None
    ym = _YEAR_GROUP.search(rest)
    if ym is not None:
        year = int(ym.group(1))
        rest = rest[: ym.start()]
    return LibraryEntry(name, collapse_spaces(rest) or name, year, ids)


def title_key(title: str) -> str:
    """Comparison key: NFC, casefold, ``&`` -> ``and``, punctuation removed, spaces merged."""
    text = to_nfc(title).casefold().replace("&", " and ")
    text = _DROPPED_PUNCT.sub("", unicodedata.normalize("NFC", text))
    return collapse_spaces(text)


@dataclass(slots=True)
class LibraryMatch:
    """Result of a library lookup."""

    kind: Literal["exact", "unique", "ambiguous", "none"]
    entry: LibraryEntry | None = None
    candidates: list[LibraryEntry] = field(default_factory=list)


def _group(entries: list[LibraryEntry]) -> dict[str, list[LibraryEntry]]:
    out: dict[str, list[LibraryEntry]] = {}
    for entry in entries:
        out.setdefault(title_key(entry.title), []).append(entry)
    return out


def _match(index: dict[str, list[LibraryEntry]], title: str, year: int | None) -> LibraryMatch:
    cands = index.get(title_key(title), [])
    if not cands:
        return LibraryMatch("none")
    if year is None:
        return LibraryMatch("unique", cands[0], cands) if len(cands) == 1 else LibraryMatch(
            "ambiguous", None, list(cands))
    same_year = [e for e in cands if e.year == year]
    if len(same_year) == 1:
        return LibraryMatch("exact", same_year[0], same_year)
    if len(same_year) > 1:
        return LibraryMatch("ambiguous", None, same_year)
    if len(cands) == 1 and cands[0].year is None:
        return LibraryMatch("unique", cands[0], cands)
    return LibraryMatch("none")


def _scan_root(root: str, label: str, warnings: list[str]) -> list[str]:
    """Names of the visible sub-folders of ``root`` (one level); problems become warnings."""
    if not root:
        return []
    try:
        with os.scandir(root) as it:
            return sorted(
                e.name for e in it if not e.name.startswith(".") and e.is_dir()
            )
    except OSError as exc:
        warnings.append(f"{label} library root unreadable ({Path(root)}): {exc.strerror or exc}")
        return []


@dataclass
class LibraryIndex:
    """Existing movie and show folders, with title-based lookup."""

    movies: list[LibraryEntry] = field(default_factory=list)
    shows: list[LibraryEntry] = field(default_factory=list)
    load_warnings: list[str] = field(default_factory=list)
    collections: list[str] = field(default_factory=list)  # movie collection folders (when enabled)
    _movie_idx: dict[str, list[LibraryEntry]] = field(init=False, repr=False, default_factory=dict)
    _show_idx: dict[str, list[LibraryEntry]] = field(init=False, repr=False, default_factory=dict)

    def __post_init__(self) -> None:
        self._movie_idx = _group(self.movies)
        self._show_idx = _group(self.shows)

    @classmethod
    def from_folder_names(cls, movie_names: list[str], show_names: list[str]) -> LibraryIndex:
        return cls(
            [parse_library_folder_name(n) for n in movie_names],
            [parse_library_folder_name(n) for n in show_names],
        )

    @classmethod
    def load(cls, roots: LibraryRoots, *, collections: bool = False) -> LibraryIndex:
        """Scan one level of each root (read-only); unreadable roots only add a warning."""
        warnings: list[str] = []
        movies = _scan_root(roots.movies, "movies", warnings)
        shows = _scan_root(roots.tv, "tv", warnings)
        found = [n for n in movies if is_collection_name(n)] if collections else []
        index = cls.from_folder_names([n for n in movies if n not in found], shows)
        for coll in found:
            for name in _scan_root(str(Path(roots.movies) / coll), "movies", warnings):
                entry = parse_library_folder_name(split_date_prefix(name)[1])
                entry.folder_name, entry.parent = name, coll
                index.movies.append(entry)
        index.collections = found
        index._movie_idx = _group(index.movies)
        index.load_warnings = warnings
        return index

    def match_movie(self, title: str, year: int | None) -> LibraryMatch:
        return _match(self._movie_idx, title, year)

    def match_show(self, title: str, year: int | None) -> LibraryMatch:
        return _match(self._show_idx, title, year)
