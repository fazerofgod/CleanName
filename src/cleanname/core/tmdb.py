"""Optional TMDB metadata (no Qt).

The analysis only reads the local cache (:func:`cached_film`, :func:`with_episode_titles`); the
network is used by :func:`lookup` alone, on request and when ``metadata.online_enabled``. Only a
title, a year, a season number, a TMDB id and the language are ever sent. TMDB text is untrusted:
it goes through the same sanitising as parsed names.
"""

from __future__ import annotations

import contextvars
import copy
import json
import logging
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

from cleanname.core import updates
from cleanname.core.config import Settings, app_support_dir, tmdb_token
from cleanname.core.library import title_key
from cleanname.core.metadata import MetadataCandidate
from cleanname.core.models import FileRole, MediaItem, MediaType, ReleaseInfo

log = logging.getLogger(__name__)

BASE_URL = "https://api.themoviedb.org/3"
TIMEOUT = 10.0
MAX_BYTES = 2_000_000
MAX_WAIT = 10.0
ATTEMPTS = 2
MAX_FAILURES = 3  # consecutive network errors before giving up
_DAY = 86400
TTL_FOUND, TTL_OTHER = 90 * _DAY, 7 * _DAY
FOUND, AMBIGUOUS, NOT_FOUND = "found", "ambiguous", "not_found"
_GENERIC_TITLE = re.compile(r"(?:episode|épisode|folge|episodio|episódio|capítulo)\s*\d+", re.IGNORECASE)
_TOKEN = re.compile(r"[A-Za-z0-9._\-]+")

#: queries the current analysis would use (set only while :func:`lookup` collects them)
_wanted: contextvars.ContextVar[set | None] = contextvars.ContextVar("tmdb_wanted", default=None)


class TmdbError(Exception):
    """A failed request. The message never holds the token."""


class TmdbAuthError(TmdbError):
    pass


# -- cache --------------------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries(
    kind TEXT NOT NULL, key TEXT NOT NULL, year INTEGER NOT NULL, lang TEXT NOT NULL,
    season INTEGER NOT NULL, data TEXT NOT NULL, saved REAL NOT NULL,
    PRIMARY KEY(kind, key, year, lang, season)) WITHOUT ROWID;
"""


def cache_path() -> Path:
    return app_support_dir() / "metadata_cache.sqlite"


def _connect() -> sqlite3.Connection:
    cache_path().parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(cache_path(), timeout=30)
    conn.executescript(_SCHEMA)
    return conn


def _key(kind: str, title: str, year: int | None, lang: str, season: int) -> tuple:
    return kind, title_key(title), -1 if year is None else year, lang, season


def _get(kind: str, title: str, year: int | None, lang: str, season: int = -1) -> dict | None:
    """The unexpired record, else None."""
    if not cache_path().exists():
        return None
    try:
        with closing(_connect()) as conn:
            row = conn.execute(
                "SELECT data, saved FROM entries WHERE kind=? AND key=? AND year=? AND lang=? AND season=?",
                _key(kind, title, year, lang, season)).fetchone()
        if row is None:
            return None
        data = json.loads(row[0])
        ttl = TTL_FOUND if data["status"] == FOUND else TTL_OTHER
        return data if time.time() - row[1] < ttl else None
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError) as exc:
        log.warning("metadata cache unreadable: %s", exc)
        return None


def _put(data: dict, kind: str, title: str, year: int | None, lang: str, season: int = -1) -> None:
    try:
        with closing(_connect()) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO entries VALUES(?,?,?,?,?,?,?)",
                         (*_key(kind, title, year, lang, season), json.dumps(data), time.time()))
    except (sqlite3.Error, OSError) as exc:
        log.warning("metadata cache not written: %s", exc)


def cache_revision() -> str:
    """Changes whenever something is added to the cache."""
    if not cache_path().exists():
        return "0"
    try:
        with closing(_connect()) as conn:
            count, last = conn.execute("SELECT COUNT(*), MAX(saved) FROM entries").fetchone()
        return f"{count}:{last}"
    except (sqlite3.Error, OSError):
        return "0"


# -- reading (analysis: never the network) ------------------------------------------------------

def _record(*query: Any) -> None:
    wanted = _wanted.get()
    if wanted is not None:
        wanted.add(query)


def cached_film(release: ReleaseInfo | None, settings: Settings):
    """:class:`~cleanname.core.film_info.FilmInfo` from the cache, or None."""
    from cleanname.core.film_info import FilmInfo  # here: film_info imports this module

    if not settings.metadata.online_enabled or release is None or not release.title:
        return None
    _record("movie", release.title, release.year)
    data = _get("movie", release.title, release.year, settings.metadata.language)
    if data is None or data["status"] == NOT_FOUND:
        return None
    if data["status"] == AMBIGUOUS:
        return FilmInfo(source="tmdb", ambiguous=True)
    try:
        released = date.fromisoformat(data.get("release_date") or "")
    except ValueError:
        released = None
    return FilmInfo(title=data.get("title"), year=data.get("year"), release_date=released,
                    collection=data.get("collection"), studios=list(data.get("studios") or []),
                    source="tmdb")


def with_episode_titles(release: ReleaseInfo, settings: Settings,
                        year: int | None = None) -> ReleaseInfo:
    """``release`` with its episode title filled from the cache (a copy when it changes).

    ``year``: the show's year when only its folder carries it (used for the query alone)."""
    year = release.year or year
    meta = settings.metadata
    if (not meta.online_enabled or not release.title or release.season is None
            or not release.episodes):
        return release
    _record("tv", release.title, year, release.season)
    if release.episode_title and not meta.replace_episode_titles:
        return release
    data = _get("season", release.title, year, meta.language, release.season)
    if data is None or data["status"] != FOUND:
        return release
    names = [data["episodes"].get(str(n)) for n in release.episodes]
    if not all(n and not _GENERIC_TITLE.fullmatch(n) for n in names):
        return release
    return replace(release, episode_title=" & ".join(names))


# -- client -------------------------------------------------------------------------------------

class _SameHost(urllib.request.HTTPRedirectHandler):
    """The token must not follow a redirect to another host (or to plain http)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl)[:2] != urlsplit(req.full_url)[:2]:
            raise TmdbError("redirect to another host refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _text(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _year(value: Any) -> int | None:
    return int(value[:4]) if isinstance(value, str) and re.match(r"\d{4}-", value) else None


class TmdbClient:
    """A :class:`~cleanname.core.metadata.MetadataProvider` over the TMDB v3 API (v4 token)."""

    def __init__(self, token: str, language: str, cancel: threading.Event | None = None) -> None:
        if not _TOKEN.fullmatch(token):  # http.client would quote a bad header value in its error
            raise TmdbAuthError("The TMDB token is malformed: check it in Settings.")
        self._headers = {"Authorization": f"Bearer {token}", "Accept": "application/json",
                         "User-Agent": "CleanName"}
        self.language = language
        self._cancel = cancel or threading.Event()

    def get(self, path: str, **params: Any) -> dict | None:
        """The JSON object at ``path``; None on 404."""
        params = {k: v for k, v in {**params, "language": self.language}.items() if v is not None}
        url = f"{BASE_URL}{path}?{urlencode(params)}"
        for attempt in range(1, ATTEMPTS + 1):
            try:
                with updates._open(url, TIMEOUT, self._headers, _SameHost()) as response:
                    raw = response.read(MAX_BYTES + 1)
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    return None
                if exc.code == 401:
                    raise TmdbAuthError("TMDB refused the token (HTTP 401): check it in Settings.") from None
                if exc.code != 429 or attempt == ATTEMPTS:
                    raise TmdbError(f"HTTP {exc.code}") from None
                after = exc.headers.get("Retry-After", "")
                if self._cancel.wait(min(float(after) if after.isdigit() else 1.0, MAX_WAIT)):
                    raise TmdbError("cancelled") from None
            except TmdbError:
                raise
            except Exception as exc:  # noqa: BLE001 - DNS, TLS, timeout, protocol...
                raise TmdbError(type(exc).__name__) from None
        if len(raw) > MAX_BYTES:
            raise TmdbError("response too large")
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            raise TmdbError("invalid response") from None
        if not isinstance(data, dict):
            raise TmdbError("invalid response")
        return data

    def _search(self, kind: str, title: str, year: int | None) -> list[tuple[MetadataCandidate, str]]:
        """``(candidate, original title)`` of every result."""
        movie = kind == "movie"
        data = self.get(f"/search/{kind}", query=title,
                        **{"primary_release_year" if movie else "first_air_date_year": year})
        results = (data or {}).get("results")
        out = []
        for r in results if isinstance(results, list) else []:
            if not isinstance(r, dict) or not isinstance(r.get("id"), int):
                continue
            name = _text(r.get("title" if movie else "name")) or ""
            out.append((MetadataCandidate(
                name, _year(r.get("release_date" if movie else "first_air_date")),
                MediaType.MOVIE if movie else MediaType.EPISODE, "tmdb", str(r["id"]),
                _text(r.get("overview")) or ""),
                _text(r.get("original_title" if movie else "original_name")) or ""))
        return out

    def search_movie(self, title: str, year: int | None = None) -> list[MetadataCandidate]:
        return [c for c, _ in self._search("movie", title, year)]

    def search_show(self, title: str, year: int | None = None) -> list[MetadataCandidate]:
        return [c for c, _ in self._search("tv", title, year)]

    def match(self, kind: str, title: str, year: int | None) -> tuple[str, str]:
        """``(status, id)``: certain only with ONE result of the same title (and year, when known).
        Results that merely look like the title are not matches."""
        key = title_key(title)
        titled = [c for c, original in self._search(kind, title, year)
                  if key in (title_key(c.title), title_key(original))]
        same = [c for c in titled if year is None or c.year == year]
        if len(same) == 1:
            return FOUND, same[0].provider_id
        return (AMBIGUOUS if titled else NOT_FOUND), ""

    def movie(self, title: str, year: int | None) -> dict:
        status, ident = self.match("movie", title, year)
        if status != FOUND:
            return {"status": status}
        data = self.get(f"/movie/{ident}")
        if data is None:
            return {"status": NOT_FOUND}
        collection = data.get("belongs_to_collection")
        companies = data.get("production_companies")
        return {
            "status": FOUND, "title": _text(data.get("title")), "year": _year(data.get("release_date")),
            "release_date": _text(data.get("release_date")),
            "collection": _text(collection.get("name")) if isinstance(collection, dict) else None,
            "studios": [name for c in (companies if isinstance(companies, list) else [])
                        if isinstance(c, dict) and (name := _text(c.get("name")))],
        }

    def season(self, show_id: str, season: int) -> dict:
        data = self.get(f"/tv/{int(show_id)}/season/{season}")
        episodes = (data or {}).get("episodes")
        if not isinstance(episodes, list):
            return {"status": NOT_FOUND}
        return {"status": FOUND, "episodes": {
            str(e["episode_number"]): name for e in episodes
            if isinstance(e, dict) and isinstance(e.get("episode_number"), int)
            and (name := _text(e.get("name")))}}


# -- lookup -------------------------------------------------------------------------------------

@dataclass(slots=True)
class LookupReport:
    found: int = 0
    ambiguous: int = 0
    not_found: int = 0
    errors: int = 0
    message: str = ""  # why something failed, for the user

    def count(self, status: str) -> None:
        setattr(self, status, getattr(self, status) + 1)

    def summary(self) -> str:
        return (f"Online lookup: {self.found} found, {self.ambiguous} ambiguous, "
                f"{self.not_found} not found, {self.errors} error(s).")


def _queries(items: list[MediaItem], settings: Settings) -> set[tuple]:
    """What the analysis would read: a dry run on copies (folder titles and years included)."""
    from cleanname.core.analysis import show_years  # here: both import this module
    from cleanname.core.inplace import analyze_plex
    from cleanname.core.parsing import get_parser

    probe = copy.deepcopy(settings)
    if not probe.collections.active:
        probe.collections.mode = "sequels"
    wanted: set[tuple] = set()
    token = _wanted.set(wanted)
    try:
        analyze_plex(copy.deepcopy(items), probe, get_parser(probe.parsing.second_opinion))
    finally:
        _wanted.reset(token)
    wanted.update(("tv", *show) for show in show_years(items, settings))  # ORGANIZE
    wanted.update(("movie", r.title, r.year) for i in items
                  if (r := i.release) is not None and i.role is FileRole.VIDEO
                  and i.media_type is MediaType.MOVIE and r.title)
    return wanted


def lookup(items: list[MediaItem], settings: Settings, *, cancel: threading.Event | None = None,
           progress: Callable[[int, int], None] | None = None) -> LookupReport:
    """Fill the cache for the films and shows of analysed ``items``. No-op unless enabled."""
    report = LookupReport()
    token = tmdb_token()
    if not settings.metadata.online_enabled or not token:
        return report
    lang = settings.metadata.language
    works: dict[tuple, tuple[str, str, int | None, set[int]]] = {}
    for query in sorted(_queries(items, settings), key=repr):
        kind, title, year = query[:3]
        if not title_key(title):
            continue
        entry = works.setdefault((kind, title_key(title), year), (kind, title, year, set()))
        entry[3].update(query[3:])
    failures = 0
    try:
        client = TmdbClient(token, lang, cancel)
        for done, (kind, title, year, seasons) in enumerate(works.values(), 1):
            if cancel is not None and cancel.is_set():
                break
            try:
                record = _get(kind, title, year, lang)
                if record is None:
                    if kind == "movie":
                        record = client.movie(title, year)
                    else:
                        status, ident = client.match("tv", title, year)
                        record = {"status": status, "id": ident}
                    _put(record, kind, title, year, lang)
                for season in sorted(seasons) if record["status"] == FOUND else ():
                    if _get("season", title, year, lang, season) is None:
                        _put(client.season(record["id"], season), "season", title, year, lang, season)
                report.count(record["status"])
                failures = 0
            except TmdbAuthError:
                raise
            except TmdbError as exc:
                report.errors += 1
                report.message = f"Online lookup failed: {exc}."
                failures += 1
                if failures >= MAX_FAILURES:
                    break
            if progress is not None:
                progress(done, len(works))
    except TmdbAuthError as exc:
        report.errors += 1
        report.message = str(exc)
    return report
