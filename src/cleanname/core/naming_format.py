"""Configurable naming formats (Sonarr/Radarr-like tokens), pure: no Qt, no disk.

Syntax of a format string (``{...}`` groups, everything else is literal text):

* ``{Token}``          the value of a token (``{Movie Title}``, ``{season:00}``...).
* ``{ - Episode Title}`` a group with exactly ONE known token plus literal prefix/suffix: the whole
  group (prefix and suffix included) disappears when the token is empty.
* ``{ {Edition Tags}}`` nested braces: the outer group disappears when a token inside is empty.
* Number tokens take a zero padding: ``{season}``, ``{season:0}``, ``{season:00}``,
  ``{episode:00}``, ``{episode:000}``, ``{Absolute:000}``. A multi-episode file renders
  ``{episode:00}`` as ``01-E02`` (so ``S{season:00}E{episode:00}`` gives ``S01E01-E02``).
* When a token is empty, an emptied ``()`` / ``[]`` and doubled spaces are removed
  (``Show ({Series Year})`` gives ``Show`` without a year).
* ``/`` is not allowed: a format is ONE folder or file name.

``render`` is the raw text; sanitising and the word separator stay in the Plex builders (``plex.py``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict
from functools import lru_cache
from typing import Any

from cleanname.core import formatting
from cleanname.core.config import CleanSettings, NamingSettings, Settings
from cleanname.core.formatting import apply_word_separator, format_edition_tag
from cleanname.core.normalize import sanitize_component

KINDS = ("movie_folder", "movie_file", "series_folder", "season_folder", "episode_file")
KIND_LABELS = {
    "movie_folder": "Movie folder", "movie_file": "Movie file", "series_folder": "Series folder",
    "season_folder": "Season folder", "episode_file": "Episode file",
}
DEFAULTS: dict[str, str] = {k: v for k, v in asdict(NamingSettings()).items() if k in KINDS}

# lower-case token name -> (field key, availability group)
_FIXED: dict[str, tuple[str, str]] = {
    "movie title": ("title", "movie"), "movie cleantitle": ("clean_title", "movie"),
    "release year": ("year", "movie"), "edition tags": ("edition", "movie"),
    "series title": ("title", "series"), "series cleantitle": ("clean_title", "series"),
    "series year": ("year", "series"), "episode title": ("episode_title", "episode"),
    "imdb-id": ("imdb", "ids"), "tmdb-id": ("tmdb", "ids"), "tvdb-id": ("tvdb", "ids"),
    "quality full": ("quality_full", "ids"), "resolution": ("resolution", "ids"),
    "language": ("language", "ids"),
}
_NUMERIC = {"season": "season", "episode": "episode", "absolute": "episode"}
_ALLOWED = {
    "movie_folder": {"movie", "ids"}, "movie_file": {"movie", "ids"},
    "series_folder": {"series", "ids"}, "season_folder": {"series", "season"},
    "episode_file": {"series", "season", "episode", "ids"},
}
_GROUP_LABEL = {"movie": "movie", "series": "series", "season": "season", "episode": "episode",
                "ids": "quality/ids"}

#: menu catalogue: submenu -> [(token inserted, description)]
TOKENS: dict[str, list[tuple[str, str]]] = {
    "Movie": [
        ("{Movie Title}", "Title of the movie"),
        ("{Movie CleanTitle}", "Title without punctuation"),
        ("{Release Year}", "Release year"),
        ("{Edition Tags}", "Edition, e.g. {edition-Director's Cut}"),
    ],
    "Series": [
        ("{Series Title}", "Title of the series"),
        ("{Series CleanTitle}", "Title without punctuation"),
        ("{Series Year}", "First air year"),
    ],
    "Episode": [
        ("{season}", "Season number"),
        ("{season:0}", "Season number, 1 digit minimum"),
        ("{season:00}", "Season number, 2 digits minimum"),
        ("{episode:00}", "Episode number, 2 digits (01-E02 for a double episode)"),
        ("{episode:000}", "Episode number, 3 digits"),
        ("{Episode Title}", "Title of the episode"),
        ("{Absolute:000}", "Absolute episode number (anime)"),
    ],
    "Quality & IDs": [
        ("{Quality Full}", "Source and resolution, e.g. BluRay 1080p"),
        ("{Resolution}", "Resolution, e.g. 1080p"),
        ("{imdb-id}", "IMDb id, e.g. {imdb-tt0133093}"),
        ("{tmdb-id}", "TMDb id, e.g. {tmdb-603}"),
        ("{tvdb-id}", "TVDB id, e.g. {tvdb-71663}"),
        ("{Language}", "Language of the release"),
    ],
}

#: built-in presets: templates and the word separator they imply (None: unchanged)
PRESETS: dict[str, dict[str, Any]] = {
    "Default": {"templates": dict(DEFAULTS), "word_separator": "space"},
    "Plex (Season 01)": {"templates": {**DEFAULTS, "season_folder": "Season {season:00}"},
                         "word_separator": "space"},
    "Plex with dots": {"templates": dict(DEFAULTS), "word_separator": "dot"},
    "Compact (Show.Saison1/Show.S01E01)": {
        "templates": {**DEFAULTS,
                      "season_folder": "{Series Title}.Saison{season:0}",
                      "episode_file": "{Series Title}.S{season:00}E{episode:00}"},
        "word_separator": None,
    },
    "Season folders (Saison 01/01 - 01 - Title)": {
        "templates": {**DEFAULTS, "season_folder": "Saison {season:00}",
                      "episode_file": "{season:00} - {episode:00}{ - Episode Title}"},
        "word_separator": "space",
    },
}
#: short names accepted on the command line
PRESET_ALIASES = {"seasons": "Season folders (Saison 01/01 - 01 - Title)"}


def apply_preset(settings: Settings, name: str) -> None:
    """Set the formats (and word separator) of the preset ``name`` (or alias) in ``settings``."""
    data = PRESETS[PRESET_ALIASES.get(name, name)]
    for kind, template in data["templates"].items():
        setattr(settings.naming, kind, template)
    if data["word_separator"] is not None:
        settings.clean.word_separator = data["word_separator"]

_NAMES = sorted(_FIXED, key=len, reverse=True)
_NAME_RE = re.compile(
    r"(?<![\w-])(?:(" + "|".join(re.escape(n) for n in _NAMES) + r")"
    r"|(season|episode|absolute)(?::(0{1,4}))?)(?![\w-])", re.I)
_EMPTY_BRACKETS = re.compile(r"\s*(?:\(\s*\)|\[\s*\])")
_SPACES = re.compile(r"\s{2,}")
_NON_WORD = re.compile(r"[^\w\s-]")


class _Tok:
    __slots__ = ("key", "group", "width", "prefix", "suffix", "raw")

    def __init__(self, key: str, group: str, width: int | None, prefix: str, suffix: str,
                 raw: str) -> None:
        self.key, self.group, self.width = key, group, width
        self.prefix, self.suffix, self.raw = prefix, suffix, raw


class _Grp:
    __slots__ = ("children",)

    def __init__(self, children: list) -> None:
        self.children = children


def _matching(text: str, start: int) -> int:
    """Index of the ``}`` closing the ``{`` at ``start``, or -1."""
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _parse_nodes(text: str, errors: list[str]) -> list:
    nodes: list = []
    lit: list[str] = []
    i = 0
    while i < len(text):
        c = text[i]
        if c == "}":
            errors.append("Unbalanced '}'")
            i += 1
        elif c == "{":
            end = _matching(text, i)
            if end < 0:
                errors.append("Missing closing '}'")
                break
            if lit:
                nodes.append("".join(lit))
                lit = []
            inner = text[i + 1:end]
            if "{" in inner:
                nodes.append(_Grp(_parse_nodes(inner, errors)))
            else:
                nodes.append(_simple_group(inner, errors))
            i = end + 1
        else:
            lit.append(c)
            i += 1
    if lit:
        nodes.append("".join(lit))
    return nodes


def _simple_group(inner: str, errors: list[str]) -> Any:
    found = list(_NAME_RE.finditer(inner))
    if not found:
        errors.append(f"Unknown token {{{inner}}}")
        return ""
    if len(found) > 1:
        errors.append(f"Only one token per group allowed: {{{inner}}}")
        return ""
    m = found[0]
    if m.group(1):
        key, group = _FIXED[m.group(1).lower()]
        width = None
    else:
        name = m.group(2).lower()
        key, group = name, _NUMERIC[name]
        width = len(m.group(3)) if m.group(3) else None
    return _Tok(key, group, width, inner[:m.start()], inner[m.end():], inner)


@lru_cache(maxsize=256)
def _parse(template: str) -> tuple[tuple, tuple[str, ...]]:
    errors: list[str] = []
    nodes = _parse_nodes(template, errors)
    return tuple(nodes), tuple(dict.fromkeys(errors))


def _walk(nodes: Any):  # noqa: ANN202
    for n in nodes:
        if isinstance(n, _Tok):
            yield n
        elif isinstance(n, _Grp):
            yield from _walk(n.children)


def validate(template: str, kind: str) -> list[str]:
    """Error messages of ``template`` for ``kind`` (empty list: valid)."""
    if not template.strip():
        return ["The format is empty"]
    errors: list[str] = []
    if "/" in template or "\\" in template:
        errors.append("A format is one name: '/' is not allowed")
    nodes, parse_errors = _parse(template)
    errors.extend(parse_errors)
    allowed = _ALLOWED.get(kind, set())
    toks = list(_walk(nodes))
    for t in toks:
        if t.group not in allowed:
            errors.append(f"{{{t.raw.strip()}}} ({_GROUP_LABEL[t.group]}) is not available in "
                          f"the {KIND_LABELS.get(kind, kind).lower()} format")
    if not errors:
        keys = {t.key for t in toks}
        if kind == "season_folder" and "season" not in keys:
            errors.append("The season folder needs {season:00}")
        if kind == "episode_file" and not keys & {"episode", "absolute"}:
            errors.append("The episode file needs {episode:00}")
    return list(dict.fromkeys(errors))


def plex_warnings(templates: Mapping[str, str]) -> list[str]:
    """Non-blocking notes when a format departs from the Plex naming."""
    out: list[str] = []
    season = templates.get("season_folder", "")
    if not re.fullmatch(r"(?:.+\s-\s)?(?:Season|Saison)\s\{season(?::0+)?\}", season.strip(), re.I):
        out.append("Plex may not recognise this season folder (expected \"Season 01\" or "
                   "\"Show - Saison 1\").")
    ep = templates.get("episode_file", "")
    if not re.search(r"S\{season:0+\}E\{episode:0+\}", ep):
        out.append("Plex may not recognise this episode file: Plex documents S01E01 names in "
                   "\"Season 01\" folders.")
    return out


def _clean_title(title: str) -> str:
    return " ".join(_NON_WORD.sub("", title).split())


def _pad(n: int, width: int | None) -> str:
    return str(n) if width is None else f"{n:0{width}d}"


def _value(t: _Tok, fields: Mapping[str, Any]) -> str:
    key = t.key
    if key == "season":
        n = fields.get("season")
        return "" if n is None else _pad(int(n), t.width)
    if key == "episode":
        eps = fields.get("episodes") or []
        if not eps:
            return ""
        out = _pad(int(eps[0]), t.width)
        if len(eps) > 1:
            out += f"-E{_pad(int(eps[-1]), t.width)}"
        return out
    if key == "absolute":
        n = fields.get("absolute")
        return "" if n is None else _pad(int(n), t.width)
    if key == "clean_title":
        return _clean_title(str(fields.get("title") or ""))
    if key == "edition":
        ed = fields.get("edition")
        return format_edition_tag(str(ed))[0] if ed else ""
    if key in ("imdb", "tmdb", "tvdb"):
        ids = fields.get("ids") or {}
        return "{%s-%s}" % (key, ids[key]) if ids.get(key) else ""
    value = fields.get(key)
    return "" if value is None else str(value)


class _State:
    __slots__ = ("empty",)

    def __init__(self) -> None:
        self.empty = 0


def _render_nodes(nodes: Any, fields: Mapping[str, Any], st: _State) -> str:
    out: list[str] = []
    for n in nodes:
        if isinstance(n, str):
            out.append(n)
        elif isinstance(n, _Tok):
            v = _value(n, fields)
            if v:
                out.append(n.prefix + v + n.suffix)
            else:
                st.empty += 1
        else:
            before = st.empty
            text = _render_nodes(n.children, fields, st)
            if st.empty == before:
                out.append(text)
    return "".join(out)


def render(template: str, fields: Mapping[str, Any]) -> str:
    """Raw text of ``template`` for ``fields`` (invalid parts render as nothing).

    Field keys: ``title year edition ids(dict imdb/tmdb/tvdb) quality_full resolution language
    season(int) episodes(list[int]) episode_title absolute``.
    """
    nodes, _ = _parse(template)
    st = _State()
    text = _render_nodes(nodes, fields, st)
    if st.empty:
        text = _SPACES.sub(" ", _EMPTY_BRACKETS.sub("", text))
    return text.strip()


def template_for(naming: NamingSettings, kind: str) -> str:
    """The configured format of ``kind``; the default when it is blank or invalid."""
    value = getattr(naming, kind, "")
    return value if value and not validate(value, kind) else DEFAULTS[kind]


def render_kind(naming: NamingSettings, kind: str, fields: Mapping[str, Any]) -> str:
    return render(template_for(naming, kind), fields)


def movie_stem(naming: NamingSettings, fields: Mapping[str, Any], *, part: str | None = None,
               version: str | None = None) -> str:
    """Movie file stem; ``- ptN`` (always) and ``- version`` (unless the format has quality tokens)."""
    tpl = template_for(naming, "movie_file")
    out = render(tpl, {**fields, "resolution": fields.get("resolution") or version})
    if part:
        out += " - " + (part if part.lower().startswith("pt") else f"pt{part}")
    if version and not any(t.key in ("quality_full", "resolution") for t in _walk(_parse(tpl)[0])):
        out += f" - {version}"
    return out


def episode_stem(naming: NamingSettings, fields: Mapping[str, Any], *,
                 part: str | None = None) -> str:
    """Episode file stem; ``- ptN`` goes before the episode title (or at the end)."""
    tpl = template_for(naming, "episode_file")
    full = render(tpl, fields)
    if not part:
        return full
    label = " - " + (part if part.lower().startswith("pt") else f"pt{part}")
    base = render(tpl, {**fields, "episode_title": None})
    if base and full.startswith(base):
        return base + label + full[len(base):]
    return full + label


def season_folder_name(naming: NamingSettings, fields: Mapping[str, Any],
                       clean: CleanSettings) -> str:
    """Season folder: sanitised; the word separator applies only when the format names the show."""
    tpl = template_for(naming, "season_folder")
    out = sanitize_component(render(tpl, fields), portable=clean.portable_names,
                             colon_replacement=clean.colon_replacement)
    if any(t.group == "series" for t in _walk(_parse(tpl)[0])):
        out = apply_word_separator(out, clean.word_separator)
    return out


def display_name(template: str, fields: Mapping[str, Any], clean: CleanSettings, *,
                 separator: bool = True) -> str:
    """Sanitised (and separated) rendering, as the planner would name it (used by previews)."""
    out = sanitize_component(render(template, fields), portable=clean.portable_names,
                             colon_replacement=clean.colon_replacement)
    return apply_word_separator(out, clean.word_separator) if separator else out


SAMPLES: dict[str, dict[str, Any]] = {
    "movie": {"title": "The Matrix", "year": 1999, "edition": None, "ids": {"imdb": "tt0133093"},
              "resolution": "1080p", "quality_full": "BluRay 1080p", "language": "English"},
    "series": {"title": "Marsupilami", "year": 1993, "season": 1, "episodes": [1],
               "episode_title": "Pilot", "ids": {"tvdb": "71663"}, "resolution": "720p",
               "quality_full": "WEB-DL 720p", "language": "French", "absolute": 1},
}


def sample_for(kind: str) -> dict[str, Any]:
    return dict(SAMPLES["movie" if kind.startswith("movie") else "series"])


def preview(templates: Mapping[str, str], sample: Mapping[str, Mapping[str, Any]] | None = None,
            clean: CleanSettings | None = None) -> dict[str, str]:
    """Rendered name per kind ("" when the template is invalid); ``sample``: fields by kind."""
    clean = clean or CleanSettings()
    out: dict[str, str] = {}
    for kind in KINDS:
        tpl = templates.get(kind, "")
        if validate(tpl, kind):
            out[kind] = ""
            continue
        fields = (sample or {}).get(kind) or sample_for(kind)
        out[kind] = display_name(tpl, fields, clean, separator=kind != "season_folder" or
                                 any(t.group == "series" for t in _walk(_parse(tpl)[0])))
    return out


@lru_cache(maxsize=32)
def _season_pattern(template: str) -> re.Pattern[str] | None:
    nodes, errors = _parse(template)
    if errors or "season" not in {t.key for t in _walk(nodes)}:
        return None
    seen = [False]

    def rx(items: Any) -> str:
        parts: list[str] = []
        for n in items:
            if isinstance(n, str):
                parts.append("".join(r"[\s._-]*" if c in " ._-" else re.escape(c) for c in n))
            elif isinstance(n, _Tok):
                if n.key == "season":
                    body = r"\d{1,3}" if seen[0] else r"(?P<n>\d{1,3})"
                    seen[0] = True
                elif n.key in ("title", "clean_title"):
                    body = r".+?"
                else:
                    body = r".*?"
                pre = re.escape(n.prefix) if n.prefix else ""
                suf = re.escape(n.suffix) if n.suffix else ""
                parts.append(f"(?:{pre}{body}{suf})" if n.key != "season" else pre + body + suf)
            else:
                parts.append(f"(?:{rx(n.children)})?")
        return "".join(parts)

    try:
        return re.compile("^" + rx(nodes) + "$", re.I)
    except re.error:
        return None


def activate(naming: NamingSettings | None) -> None:
    """Make season folders named by ``naming.season_folder`` recognisable as season folders."""
    pattern = _season_pattern(template_for(naming, "season_folder")) if naming else None
    formatting.SEASON_DIR_RE.activate((pattern,) if pattern is not None else ())


def fields_for(title: str | None, year: int | None, *, ids: Mapping[str, str] | None = None,
               edition: str | None = None, resolution: str | None = None,
               source: str | None = None, languages: list[str] | None = None,
               season: int | None = None, episodes: list[int] | None = None,
               episode_title: str | None = None) -> dict[str, Any]:
    """Token fields from parsed release data."""
    quality = " ".join(x for x in (source, resolution) if x)
    return {
        "title": title or "", "year": year, "edition": edition, "ids": dict(ids or {}),
        "resolution": resolution, "quality_full": quality or None,
        "language": " ".join(languages) if languages else None,
        "season": season, "episodes": list(episodes or []), "episode_title": episode_title,
        "absolute": (episodes[0] if episodes and season is None else None),
    }
