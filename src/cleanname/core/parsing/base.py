"""Parser protocol and helpers shared by the concrete parsers."""

from __future__ import annotations

import re
import unicodedata
from typing import Protocol

from cleanname.core.models import MediaType, ReleaseInfo
from cleanname.core.tokens import canonical_edition

_ID_BRACES = re.compile(r"\{(tmdb|imdb|tvdb)-([A-Za-z0-9]+)\}", re.I)
_ID_BRACKETS = re.compile(r"\[(tmdb|imdb|tvdb)id-([A-Za-z0-9]+)\]", re.I)
_EDITION_TAG = re.compile(r"\{edition-([^{}]+)\}", re.I)
_IMDB_BARE = re.compile(r"(?<![A-Za-z0-9])(tt\d{7,9})(?![A-Za-z0-9])")
#: ``S01-06`` (season 1, episode 6): the dash becomes ``E`` (same length, so offsets are kept). Not
#: ``S01-S03`` (season range), ``S01E01-03`` / ``S01E01-E03`` (episodes) nor ``S01-06-07``.
_SEASON_DASH_EPISODE = re.compile(r"(?<![A-Za-z0-9])([Ss]\d{1,2})-(\d{1,3})(?![A-Za-z0-9]|-\d)")


def normalize_season_dash_episode(text: str) -> str:
    """Rewrite ``S01-06`` as ``S01E06`` (guessit reads it as a season range / episode list)."""
    return _SEASON_DASH_EPISODE.sub(lambda m: f"{m.group(1)}E{m.group(2)}", text)


class ReleaseParser(Protocol):
    """Extracts a :class:`ReleaseInfo` from a stem (no extension, no subtitle suffix)."""

    name: str

    def parse(self, stem: str, *, is_dir: bool = False) -> ReleaseInfo | None: ...


def extract_provider_ids(text: str) -> tuple[str, dict[str, str]]:
    """Remove ``{imdb-tt..}``, ``[tmdbid-..]`` and bare ``tt1234567`` ids; return the rest and the ids."""
    ids: dict[str, str] = {}

    def grab(m: re.Match[str]) -> str:
        ids.setdefault(m.group(1).lower(), m.group(2))
        return " "

    out = _ID_BRACES.sub(grab, text)
    out = _ID_BRACKETS.sub(grab, out)

    def grab_bare(m: re.Match[str]) -> str:
        ids.setdefault("imdb", m.group(1))
        return " "

    out = _IMDB_BARE.sub(grab_bare, out)
    return re.sub(r"\s+", " ", normalize_season_dash_episode(out)).strip(), ids


def extract_edition_tag(text: str) -> tuple[str, str | None]:
    """Remove a Plex ``{edition-X}`` tag; return the rest and X, kept as written when it is not a known edition."""
    match = _EDITION_TAG.search(text)
    if match is None:
        return text, None
    raw = match.group(1).strip()
    if " " not in raw:  # written with dots between the words
        raw = raw.replace(".", " ").strip()
    return _EDITION_TAG.sub(" ", text).strip(), canonical_edition(raw) or raw or None


def resolve_media_type(info: ReleaseInfo, is_dir: bool) -> bool:
    """Set ``info.media_type`` (and warnings) from season/episode/date; return True if ambiguous."""
    has_eps = bool(info.episodes)
    if info.season is not None and has_eps:
        info.media_type = MediaType.EPISODE
    elif info.season is not None:
        if is_dir:
            info.media_type = MediaType.SEASON_PACK
        else:
            info.media_type = MediaType.EPISODE
            info.warnings.append("season without episode number")
            return True
    elif info.air_date is not None:
        info.media_type = MediaType.EPISODE
    elif has_eps:
        info.media_type = MediaType.EPISODE
        info.warnings.append("absolute numbering: season unknown")
    else:
        info.media_type = MediaType.MOVIE
    return False


def reading_key(info: ReleaseInfo) -> tuple[str, int | None, int | None, tuple[int, ...]]:
    """Loose identity of a reading (title, year, season, episodes) to compare two parsers.

    The title is reduced to its letters and digits (casefolded, ``&`` read as ``and``), so
    ``The Office (US)`` and ``The Office US`` agree.
    """
    text = unicodedata.normalize("NFC", info.title or "").casefold().replace("&", "and")
    return re.sub(r"[\W_]+", "", text), info.year, info.season, tuple(info.episodes)
