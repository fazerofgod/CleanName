"""Which ``… Collection`` folder a film belongs to (pure: no disk access)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import pairwise

from cleanname.core.config import Settings
from cleanname.core.film_info import FilmInfo
from cleanname.core.library import title_key
from cleanname.core.normalize import to_nfc, truncate_name
from cleanname.core.plex import _safe

#: warning prefix of a film that needs a human decision
REVIEW_PREFIX = "collection: "

#: (label, studio names that mean it), ORDERED: the first label matching any studio wins
STUDIOS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Pixar", ("pixar",)),
    ("Marvel Studios", ("marvel",)),
    ("Lucasfilm", ("lucasfilm",)),
    ("Disney", ("disney",)),
    ("DreamWorks Animation", ("dreamworks animation", "dreamworks")),
    ("Illumination", ("illumination",)),
    ("Studio Ghibli", ("ghibli",)),
    ("Warner Bros.", ("warner",)),
    ("Universal", ("universal",)),
    ("Paramount", ("paramount",)),
    ("Sony Pictures", ("sony", "columbia")),
    ("20th Century", ("20th century", "twentieth century")),
    ("Lionsgate", ("lionsgate", "lions gate")),
    ("A24", ("a24",)),
)

_SUFFIX = re.compile(
    r"\s*(?:[-–:]\s*)?(?:\((?:collection|saga|filmreihe)\)|\b(?:collection|saga|filmreihe))\s*$", re.IGNORECASE)
_NUMBER = r"(?:[1-9]|II|III|IV|V|VI|VII|VIII|IX|X)"
_NUMBERED = re.compile(
    rf"^(?P<base>.+?)[\s,:\-–]+(?:(?i:part|chapter|volume|vol\.?)\s*(?:\d{{1,2}}|(?i:[ivx]+|one|two|three|four|five))"
    rf"|{_NUMBER})(?:\s*[:\-–]\s.*)?$")
_SUBTITLE = re.compile(
    r"\s+(?:and\s+the|and|et\s+les|et\s+le|et\s+la|et\s+l['’]|à)(?:\s+|(?<=['’]))|\s*:\s*|\s+[-–]\s+", re.IGNORECASE)
#: longest gap between two films grouped only because their titles start alike ("X and the ...")
MAX_YEAR_GAP = 20
_MINOR = frozenset({"the", "a", "an", "le", "la", "les", "un", "une", "of", "de", "du", "des", "l", "d",
                    "and", "et", "mr", "mrs"})


@dataclass(slots=True)
class Film:
    key: str
    title: str
    year: int | None = None
    info: FilmInfo | None = None
    inside: str | None = None  # collection folder that already holds it: it stays there


@dataclass(slots=True)
class Decision:
    folder: str | None = None
    review: str | None = None
    prefix: str | None = None
    source: str = ""


def _fold(text: str) -> str:
    return to_nfc(text).casefold()


def folder_name(base: str, settings: Settings) -> str | None:
    """``<base> Collection`` as ONE safe path component, or None when nothing usable is left."""
    while (cut := _SUFFIX.sub("", base).strip()) != base:
        base = cut
    if not base.strip(" ./\\_-"):
        return None
    safe = _safe(base, settings)
    sep = "." if settings.clean.word_separator == "dot" else " "
    safe, _ = truncate_name(safe, sep + "Collection")
    return safe + sep + "Collection" if safe.strip("_ .") else None


def _override(film: Film, settings: Settings) -> str | None:
    found: str | None = None
    for key, value in settings.collections.overrides.items():
        m = re.fullmatch(r"(.*?)\s*\((\d{4})\)\s*", key)
        title, year = (m[1], int(m[2])) if m else (key, None)
        if title_key(title) == title_key(film.title):
            if year is not None and year == film.year:
                return value
            if year is None:
                found = value
    return found


def _studio(studios: list[str], settings: Settings) -> str | None:
    named = [(s, f" {title_key(s)} ") for s in studios]
    aliases = [(label, (alias,)) for alias, label in settings.collections.studios.items()]
    for label, names in (*aliases, *STUDIOS):
        if any(f" {title_key(n)} " in text for n in names if title_key(n) for _, text in named):
            return label
    return named[0][0] if len({t for _, t in named}) == 1 else None


def _bases(title: str) -> list[tuple[str, bool]]:
    """``(base, has a sequel marker)`` candidates of a title; the bare title comes last."""
    out: list[tuple[str, bool]] = []
    cut = _SUBTITLE.search(title)
    if cut is not None:
        prefix = title[:cut.start()].strip()
        if len([w for w in title_key(prefix).split() if w not in _MINOR]) >= 2:
            out.append((prefix, True))
    if (m := _NUMBERED.match(title)) is not None:
        out.append((m["base"].strip(), True))
    out.append((title, False))
    return out


def assign(films: list[Film], existing: Iterable[str], settings: Settings) -> dict[str, Decision]:
    """Decision per film key. ``films``: the movies of one place; ``existing``: its collection folders."""
    conf = settings.collections
    out = {f.key: Decision() for f in films}
    if not conf.active:
        return out
    present = {_fold(n): n for n in sorted(existing, reverse=True)}
    present.update({_fold(f.inside): f.inside for f in films if f.inside})
    ids = {f.key: (title_key(f.title), f.year) for f in films}  # versions count as one film
    years: dict[str, set[int]] = {}
    for f in films:
        if f.year is not None:
            years.setdefault(title_key(f.title), set()).add(f.year)

    def lookup(base: str) -> str | None:
        name = folder_name(base, settings)
        return None if name is None else _fold(name)

    # who claims which name base (sequels): distinct films, at least one with a marker
    members: dict[str, set] = {}
    marked: set[str] = set()
    loose: dict[str, list[int | None]] = {}  # base -> years, when only "X and ..." titles claim it
    for f in films:
        for base, mark in _bases(f.title):
            if (key := lookup(base)) is not None:
                members.setdefault(key, set()).add(title_key(f.title))
                if mark:
                    marked.add(key)
                loose.setdefault(key, []).append(
                    f.year if re.match(r"\s*(?:and|et)\b", f.title[len(base):], re.IGNORECASE) else None)

    # folders named by an override or by metadata: a title that fits one joins it
    named: set[str] = set()
    for f in films:
        base = _override(f, settings)
        if base is None and conf.mode == "sequels" and f.info is not None:
            base = f.info.collection
        if base and (key := lookup(base)) is not None:
            named.add(key)

    claims: dict[str, tuple[str, str]] = {}  # film -> (folder, source)
    for f in films:
        if f.inside:
            claims[f.key] = (f.inside, "folder")
            continue
        base, source = _override(f, settings), "override"
        unsure = "several online matches" if f.info is not None and f.info.ambiguous else None
        if base is None and conf.mode == "distributor":
            studios = f.info.studios if f.info else []
            base, source = _studio(studios, settings), f.info.source if f.info else ""
            if base is None:
                out[f.key].review = unsure or (
                    "several unknown studios" if studios else "studio unknown")
                continue
        elif base is None and f.info is not None and f.info.collection:
            base, source = f.info.collection, f.info.source
        elif base is None:
            source = "name"
            known = [(b, m) for b, m in _bases(f.title) if lookup(b) in present or lookup(b) in named]
            grouped = [(b, m) for b, m in _bases(f.title)
                       if (k := lookup(b)) in marked and len(members[k]) >= 2]
            options = known or grouped
            homonym = len(years.get(title_key(f.title), ())) > 1
            if homonym:
                out[f.key].review = "remake or same title"
                continue
            if not options:
                out[f.key].review = unsure
                continue
            base = max(options, key=lambda o: (len(members[lookup(o[0])]), -len(o[0])))[0]
            dates = loose[lookup(base)]
            if not known and None not in dates:
                dates = sorted(dates)
                if any(b - a > MAX_YEAR_GAP for a, b in pairwise(dates)):
                    out[f.key].review = "similar titles, but years far apart"
                    continue
        name = folder_name(base, settings)
        if name is None:
            out[f.key].review = "unusable collection name"
            continue
        claims[f.key] = (name, source)

    counts: dict[str, set] = {}
    spelling: dict[str, str] = {}
    for key, (name, _) in claims.items():
        counts.setdefault(_fold(name), set()).add(ids[key])
        spelling[_fold(name)] = min(name, spelling.get(_fold(name), name))
    for key, (name, source) in list(claims.items()):
        fold = _fold(name)
        # metadata alone: a saga needs two films here (or its folder)
        if (conf.mode == "sequels" and source not in ("override", "folder", "name")
                and fold not in present and len(counts[fold]) < 2
                and len(members.get(fold, ())) < 2):
            out[key].review = f"only film of “{name}” here"
            del claims[key]
            continue
        d = out[key]
        d.folder, d.source = present.get(fold, spelling[fold]), source

    if conf.sort != "date":
        return out
    dated: dict[str, tuple[int | None, object]] = {}
    for f in films:
        when = f.info.release_date if f.info else None
        year = when.year if when else f.year or (f.info.year if f.info else None)
        dated[f.key] = (year, when)
    shared: dict[tuple[str, int], set] = {}
    for f in films:
        year, when = dated[f.key]
        if (d := out[f.key]).folder and year and when:
            shared.setdefault((_fold(d.folder), year), set()).add(ids[f.key])
    for f in films:
        d = out[f.key]
        if not d.folder:
            continue
        year, when = dated[f.key]
        if year is None:
            d.review = "release year unknown"
            if not f.inside:
                d.folder = None
        elif when and len(shared[(_fold(d.folder), year)]) > 1:
            d.prefix = when.isoformat()
        else:
            d.prefix = str(year)
    return out
