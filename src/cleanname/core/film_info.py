"""Film metadata read from Kodi ``.nfo`` files (read-only). The content is untrusted."""

from __future__ import annotations

import logging
import os
import re
import stat
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from cleanname.core import tmdb
from cleanname.core.config import Settings
from cleanname.core.models import MediaItem

log = logging.getLogger(__name__)

MAX_NFO_BYTES = 1_000_000


@dataclass(slots=True)
class FilmInfo:
    title: str | None = None
    year: int | None = None
    release_date: date | None = None
    collection: str | None = None
    studios: list[str] = field(default_factory=list)
    source: str = "nfo"
    ambiguous: bool = False  # several online matches: nothing is certain


def film_info(video: MediaItem, linked_nfo: list[Path], settings: Settings, *,
              own_folder: Path | None = None) -> FilmInfo | None:
    """Metadata of ``video``: its linked ``.nfo``, else the same stem, else (only in the film's
    ``own_folder``) ``movie.nfo`` or the single ``.nfo`` there; else :func:`cached_info`."""
    candidates = list(linked_nfo) or [video.source.with_suffix(".nfo")]
    if own_folder is not None:
        candidates.append(own_folder / "movie.nfo")
        try:
            with os.scandir(own_folder) as it:
                nfos = [e.path for e in it if e.name.lower().endswith(".nfo")]
        except OSError:
            nfos = []
        if len(nfos) == 1:
            candidates.append(Path(nfos[0]))
    for path in dict.fromkeys(candidates):
        info = read_nfo(path)
        if info is not None:
            return _completed(info, video, settings)
    return cached_info(video, settings)


def _completed(info: FilmInfo, video: MediaItem, settings: Settings) -> FilmInfo:
    """Fill what a partial ``.nfo`` lacks from the online cache."""
    if info.collection and info.release_date:
        return info
    online = cached_info(video, settings)
    if online is None or online.ambiguous:
        return info
    if (not info.collection and online.collection) or (not info.studios and online.studios):
        info.source = online.source
    info.collection = info.collection or online.collection
    info.release_date = info.release_date or online.release_date
    info.year = info.year or online.year
    info.studios = info.studios or online.studios
    return info


def cached_info(video: MediaItem, settings: Settings) -> FilmInfo | None:
    """Fallback source: the local cache of the online lookup (never the network)."""
    return tmdb.cached_film(video.release, settings)


def read_nfo(path: Path) -> FilmInfo | None:
    try:
        st = os.lstat(path)  # symbolic links are not followed
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_NFO_BYTES:
            log.debug("nfo ignored (not a small regular file): %s", path)
            return None
        with open(path, "rb") as fh:
            raw = fh.read(MAX_NFO_BYTES + 1)
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = raw.decode("utf-16")
        else:
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("latin-1")
        if len(raw) > MAX_NFO_BYTES or re.search(r"<!\s*(DOCTYPE|ENTITY)", text, re.IGNORECASE):
            log.debug("nfo refused: %s", path)
            return None
        # only the <movie> element: declaration before it and URLs or text after it are dropped
        found = re.search(r"<movie[\s>].*</movie\s*>", text, re.DOTALL)
        if found is None:
            return None
        root = ET.fromstring(found.group(0))
    except (OSError, ValueError, ET.ParseError) as exc:
        log.debug("nfo unreadable: %s (%s)", path, exc)
        return None

    def value(tag: str) -> str | None:
        return (root.findtext(tag) or "").strip() or None

    released = None
    for tag in ("premiered", "releasedate"):
        try:
            released = date.fromisoformat((value(tag) or "")[:10])
            break
        except ValueError:
            continue
    year = value("year")
    node = root.find("set")
    collection = None
    if node is not None:
        collection = (node.findtext("name") or node.text or "").strip() or None
    return FilmInfo(
        title=value("title"), year=int(year) if year and re.fullmatch(r"(19|20)\d\d", year) else None,
        release_date=released, collection=collection,
        studios=[s.text.strip() for s in root.findall("studio") if s.text and s.text.strip()])
