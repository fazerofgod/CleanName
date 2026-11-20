"""Clean mode: turn a release name into a tidy Plex-friendly name (pure, no disk access)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from cleanname.core.associations import split_sidecar_suffix
from cleanname.core.classify import known_extensions, role_from_suffix
from cleanname.core.config import Settings
from cleanname.core.formatting import (
    format_episode_stem,
    format_movie_folder,
    format_movie_stem,
    format_season_pack_stem,
    format_show_folder,
    apply_word_separator,
    format_sidecar_name,
)
from cleanname.core.models import (
    FileRole,
    MediaItem,
    MediaType,
    ReleaseInfo,
    RuleTrace,
    SidecarInfo,
)
from cleanname.core.normalize import (
    apply_title_case,
    collapse_spaces,
    normalize_separators,
    sanitize_component,
    split_extension,
    to_nfc,
    truncate_name,
)
from cleanname.core.parsing import ReleaseParser, get_parser
from cleanname.core.tokens import is_strong_technical, protect_compounds, restore_compounds

_WORD_SPLIT = re.compile(r"[\s._\[\]()]+")
_YEAR_MARK = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
_EPISODE_MARK = re.compile(r"(?<![A-Za-z])S\d{1,3}\s?E\d{1,3}(?!\d)", re.I)
_DATE_MARK = re.compile(r"(?<!\d)\d{4}[-. ]\d{2}[-. ]\d{2}(?!\d)")
_DOTTED_WORDS = re.compile(r"[^\W_][._][^\W_]")


def looks_like_release(stem: str) -> bool:
    """True when ``stem`` carries release traits: a technical token, a year, an SxxEyy or date
    marker, or a ``.`` / ``_`` separator between words. Plain human names return False."""
    if _YEAR_MARK.search(stem) or _EPISODE_MARK.search(stem) or _DATE_MARK.search(stem):
        return True
    if _DOTTED_WORDS.search(stem):
        return True
    protected = protect_compounds(stem)
    for raw in _WORD_SPLIT.split(protected):
        token = restore_compounds(raw)
        if token and any(is_strong_technical(t) for t in (token, *token.split("-"))):
            return True
    return False


@dataclass(slots=True)
class CleanResult:
    new_name: str
    release: ReleaseInfo | None = None
    traces: list[RuleTrace] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    confidence: float = 0.0
    changed: bool = False


def _unchanged(name: str, release: ReleaseInfo | None, traces: list[RuleTrace],
               warnings: list[str], confidence: float) -> CleanResult:
    return CleanResult(name, release, traces, warnings, confidence, changed=False)


def display_title(
    release: ReleaseInfo, settings: Settings, traces: list[RuleTrace] | None = None
) -> ReleaseInfo:
    """Apply the case policy of ``settings`` to the title and episode title, in place.

    Shared by the cleaner and the Plex path builder; returns ``release`` for chaining.
    """
    policy = settings.clean.title_case
    if release.title:
        cased = apply_title_case(release.title, policy)
        if cased != release.title:
            if traces is not None:
                traces.append(RuleTrace("title-case", release.title, cased, f"policy={policy}"))
            release.title = cased
    if release.episode_title:
        release.episode_title = apply_title_case(release.episode_title, policy)
    return release


def _build_stem(release: ReleaseInfo, is_dir: bool, settings: Settings) -> str:
    """Format the core name (without sidecar suffix or extension) for a parsed release."""
    title = release.title or ""
    ids = release.provider_ids
    if release.media_type is MediaType.SEASON_PACK and release.season is not None:
        return format_season_pack_stem(title, release.year, release.season, ids)
    if release.media_type is MediaType.EPISODE:
        return format_episode_stem(
            title, release.year, release.season, release.episodes,
            episode_title=release.episode_title, air_date=release.air_date, provider_ids=ids,
        )
    if is_dir:
        if release.is_complete and release.season is None:
            return format_show_folder(title, release.year, ids)
        return format_movie_folder(title, release.year, ids)
    clean = settings.clean
    return format_movie_stem(
        title, release.year,
        edition=release.edition if clean.keep_edition_tags else None,
        part=release.part,
        version=release.resolution if clean.keep_quality_suffix else None,
        provider_ids=ids,
    )


def _finish(core: str, mid: str, ext: str, settings: Settings,
            traces: list[RuleTrace]) -> tuple[str, bool]:
    """Sanitise and truncate ``core``; return ``(new_name, truncated)``."""
    clean = settings.clean
    safe = sanitize_component(core, portable=clean.portable_names,
                              colon_replacement=clean.colon_replacement)
    if safe != core:
        traces.append(RuleTrace("sanitize", core, safe, "unsafe characters removed or replaced"))
    dotted = apply_word_separator(safe, clean.word_separator)
    if dotted != safe:
        traces.append(RuleTrace("separator", safe, dotted, "words joined with dots"))
        safe = dotted
    safe, truncated = truncate_name(safe, mid + ext)
    return safe + mid + ext, truncated


def _clean(
    name: str, is_dir: bool, settings: Settings, parser: ReleaseParser | None,
    release: ReleaseInfo | None = None, sidecar: SidecarInfo | None = None,
) -> CleanResult:
    traces: list[RuleTrace] = []
    warnings: list[str] = []
    stem, ext = split_extension(name, is_dir, known_extensions(settings))
    role = role_from_suffix(ext, is_dir, settings)

    if role not in (FileRole.VIDEO, FileRole.SUBTITLE, FileRole.FOLDER):
        if not settings.clean.clean_unknown_files:
            return _unchanged(name, None, traces, warnings, 1.0)
        new_stem = collapse_spaces(stem.replace(".", " ").replace("_", " ")) or stem
        new_name, _ = _finish(new_stem, "", ext, settings, traces)
        if new_stem != stem:
            traces.append(RuleTrace("normalize", stem, new_stem, "separators and spaces"))
        return CleanResult(new_name, None, traces, warnings, 1.0, to_nfc(new_name) != to_nfc(name))

    mid = ""
    parse_stem = stem
    if role is FileRole.SUBTITLE:
        parse_stem, split_info = split_sidecar_suffix(stem)
        sidecar = sidecar or split_info
        mid = format_sidecar_name("", sidecar, "")
    if release is None:
        release = (parser or get_parser(settings.parsing.second_opinion)).parse(parse_stem, is_dir=is_dir)
    if not looks_like_release(parse_stem):
        traces.append(RuleTrace("keep", name, name, "no release pattern: name kept"))
        return _unchanged(name, release, traces, warnings, release.confidence)
    traces.extend(release.traces)
    warnings.extend(release.warnings)
    if not release.title:
        warnings.append("no title recognized: name kept")
        return _unchanged(name, release, traces, warnings, release.confidence)

    traces.append(RuleTrace("normalize", parse_stem, release.title, "separators normalised"))
    release = display_title(release, settings, traces)
    core = _build_stem(release, is_dir, settings)
    if release.edition and not settings.clean.keep_edition_tags:
        traces.append(RuleTrace("edition", release.edition, "", "edition tag dropped by settings"))
    new_name, truncated = _finish(core, mid, ext, settings, traces)
    if truncated:
        warnings.append("name truncated to fit 255 bytes")
        traces.append(RuleTrace("truncate", core, new_name, "255 byte limit"))
    if not new_name[: len(new_name) - len(mid) - len(ext)].strip("_ "):
        warnings.append("empty result: name kept")
        return _unchanged(name, release, traces, warnings, release.confidence)
    return CleanResult(
        new_name, release, traces, warnings, release.confidence, to_nfc(new_name) != to_nfc(name)
    )


def clean_name(
    name: str,
    *,
    is_dir: bool = False,
    settings: Settings | None = None,
    parser: ReleaseParser | None = None,
) -> CleanResult:
    """Clean one file or folder name (``name`` is a bare name, not a path)."""
    return _clean(name, is_dir, settings or Settings(), parser)


def clean_item(item: MediaItem, settings: Settings) -> CleanResult:
    """Clean a classified item; extras and samples are left untouched."""
    name = Path(item.source).name
    if item.media_type in (MediaType.EXTRA, MediaType.SAMPLE):
        trace = RuleTrace("skip", name, name, f"{item.media_type.value}: name kept in clean mode")
        return _unchanged(name, item.release, [trace], list(item.warnings), item.confidence)
    return _clean(name, item.is_dir, settings, None, release=item.release, sidecar=item.sidecar)
