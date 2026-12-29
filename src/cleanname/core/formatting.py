"""Plex-style name builders shared by the cleaner and the future organiser."""

from __future__ import annotations

import re
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import date

from cleanname.core.models import SidecarInfo

#: season folder names, English or localised ("Saison 1", "Staffel 01"...), or "Specials" (season 0).
#: Plex only understands the English word "Season": localised folders are renamed to ``Season NN``.
_BASE_SEASON_DIR_RE = re.compile(
    r"^(?:(?:season|saison|staffel|temporada|stagione|seizoen|s[äa]song)[\s._-]*(\d{1,3})|(specials?)"
    r"|.+\s-\s(?:season|saison)\s*(\d{1,3}))$",
    re.I)


class _SeasonDirMatcher:
    """``SEASON_DIR_RE``: the built-in names plus the folders made by the season name format.

    ``extra`` (set by ``naming_format.activate``) holds patterns with a named group ``n``.
    """

    extra: tuple[re.Pattern[str], ...] = ()

    def __init__(self) -> None:
        self._local = threading.local()

    @contextmanager
    def private(self) -> Iterator[None]:
        """``activate`` calls of this thread stay in this thread (used by the folder watcher)."""
        self._local.extra = self.extra
        try:
            yield
        finally:
            del self._local.extra

    def activate(self, extra: tuple[re.Pattern[str], ...]) -> None:
        if hasattr(self._local, "extra"):
            self._local.extra = extra
        else:
            self.extra = extra

    def match(self, name: str) -> re.Match[str] | None:
        m = _BASE_SEASON_DIR_RE.match(name)
        if m is not None:
            return m
        for pattern in getattr(self._local, "extra", self.extra):
            m = pattern.match(name)
            if m is not None:
                return m
        return None


SEASON_DIR_RE = _SeasonDirMatcher()
MAX_PLEX_PARTS = 8
MAX_EDITION_LENGTH = 32
_ID_ORDER = ("imdb", "tmdb", "tvdb")


WORD_SEPARATORS = ("space", "dot")
_DASH_JOIN = re.compile(r"\s+[-–]\s+")
_DOT_SPACE = re.compile(r"\s*\.\s*")
_SPACES = re.compile(r"\s+")


def apply_word_separator(name: str, separator: str) -> str:
    """Re-join the words of a GENERATED name with dots when ``separator`` is ``"dot"``.

    ``" - "`` becomes a single dot and every other run of spaces too, so
    ``Show (2008) - S02E03 - Title`` is ``Show.(2008).S02E03.Title``. Hyphens inside words and
    glued suffixes (``Making.Of-behindthescenes``) stay. Any other separator returns ``name``
    unchanged. This is the single place where the setting ``clean.word_separator`` is applied;
    call it on a stem (without extension), after sanitising.
    """
    if separator != "dot":
        return name
    out = _DASH_JOIN.sub(".", name.strip())
    out = _DOT_SPACE.sub(".", out)
    return _SPACES.sub(".", out)


def format_edition_tag(edition: str) -> tuple[str, bool]:
    """Return ``({edition-X}, truncated)``; braces removed, name limited to 32 characters."""
    name = " ".join(edition.replace("{", "").replace("}", "").split())
    truncated = len(name) > MAX_EDITION_LENGTH
    if truncated:
        name = name[:MAX_EDITION_LENGTH].rstrip()
    return "{edition-" + name + "}", truncated


def format_provider_ids(ids: Mapping[str, str] | None) -> str:
    """Return `` {imdb-tt1} {tmdb-2}`` (stable order: imdb, tmdb, tvdb, then others sorted)."""
    if not ids:
        return ""
    keys = [k for k in _ID_ORDER if k in ids] + sorted(k for k in ids if k not in _ID_ORDER)
    return "".join(f" {{{k}-{ids[k]}}}" for k in keys if ids[k])


def _with_year(name: str, year: int | None) -> str:
    return f"{name} ({year})" if year else name


def format_movie_stem(
    title: str,
    year: int | None = None,
    *,
    edition: str | None = None,
    part: str | None = None,
    version: str | None = None,
    provider_ids: Mapping[str, str] | None = None,
) -> str:
    """Build ``Title (Year) {ids} {edition-X} - pt1 - 1080p``.

    ``provider_ids`` is an optional extension used to preserve existing ids.
    """
    out = _with_year(title, year) + format_provider_ids(provider_ids)
    if edition:
        out += " " + format_edition_tag(edition)[0]
    if part:
        out += " - " + (part if part.lower().startswith("pt") else f"pt{part}")
    if version:
        out += f" - {version}"
    return out


def format_movie_folder(
    title: str, year: int | None = None, provider_ids: Mapping[str, str] | None = None
) -> str:
    """Build ``Title (Year) {imdb-...}``."""
    return _with_year(title, year) + format_provider_ids(provider_ids)


def format_show_folder(
    show: str, year: int | None = None, provider_ids: Mapping[str, str] | None = None
) -> str:
    """Build ``Show (Year) {tvdb-...}``."""
    return _with_year(show, year) + format_provider_ids(provider_ids)


def season_dir_number(name: str) -> int | None:
    """Season number of a season folder name (``Specials`` is season 0), else None."""
    m = SEASON_DIR_RE.match(name.strip())
    if m is None:
        return None
    if m.re is not _BASE_SEASON_DIR_RE:
        return int(m.group("n"))
    return 0 if m.group(2) else int(m.group(1) or m.group(3))


def format_season_folder(season: int) -> str:
    """Build ``Season 02`` (``Season 00`` for specials)."""
    return f"Season {season:02d}"


def _num(value: int) -> str:
    return f"{value:03d}" if value >= 100 else f"{value:02d}"


def format_episode_code(season: int, episodes: list[int]) -> str:
    """Build ``S02E03`` or ``S01E01-E02`` (2 digits, 3 from 100)."""
    code = f"S{_num(season)}E{_num(episodes[0])}"
    if len(episodes) > 1:
        code += f"-E{_num(episodes[-1])}"
    return code


def format_episode_stem(
    show: str,
    year: int | None,
    season: int | None,
    episodes: list[int],
    *,
    episode_title: str | None = None,
    air_date: date | None = None,
    provider_ids: Mapping[str, str] | None = None,
    part: str | None = None,
) -> str:
    """Build ``Show (Year) - S02E03[ - ptN][ - Title]``, ``Show - 2011-11-15`` or ``Show - 01``."""
    base = format_show_folder(show, year, provider_ids)
    if season is not None and episodes:
        out = f"{base} - {format_episode_code(season, episodes)}"
    elif air_date is not None:
        out = f"{base} - {air_date.isoformat()}"
    elif episodes:
        out = f"{base} - {_num(episodes[0])}"
    else:
        out = base
    if part:
        out += " - " + (part if part.lower().startswith("pt") else f"pt{part}")
    if episode_title:
        out += f" - {episode_title}"
    return out


def format_season_pack_stem(
    show: str,
    year: int | None,
    season: int,
    provider_ids: Mapping[str, str] | None = None,
) -> str:
    """Build ``Show (Year) - Season 01``."""
    return f"{format_show_folder(show, year, provider_ids)} - {format_season_folder(season)}"


def format_sidecar_name(video_stem: str, sidecar: SidecarInfo | None, ext: str) -> str:
    """Build ``stem.fr.forced.srt``; ``ext`` may be given with or without its dot."""
    out = video_stem
    if sidecar is not None:
        out += sidecar.suffix
        if sidecar.lang:
            out += f".{sidecar.lang}"
        out += "".join(f".{flag}" for flag in sidecar.flags)
    if ext:
        out += ext if ext.startswith(".") else f".{ext}"
    return out
