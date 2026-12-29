"""Sidecar suffix parsing and video/sidecar association (no disk access)."""

from __future__ import annotations

import re
from pathlib import Path

from babelfish import Language

from cleanname.core.models import FileRole, MediaItem, RuleTrace, SidecarInfo
from cleanname.core.normalize import to_nfc
from cleanname.core.tokens import TokenKind, classify_token

SIDECAR_FLAGS: frozenset[str] = frozenset({"forced", "sdh", "cc"})
SUBS_FOLDERS: frozenset[str] = frozenset({"subs", "subtitles"})

CONF_SAME_STEM = 0.95
CONF_SUBS_FOLDER = 0.85
CONF_SUBS_STEM_FOLDER = 0.9

#: ``<video stem>-poster.jpg``, ``<video stem>-fanart-2.png``: artworks named after the video
ARTWORK_SUFFIX_RE = re.compile(
    r"^(?P<base>.+?)(?P<suffix>-(?:poster|fanart|banner|landscape|thumb|background|backdrop|"
    r"clearlogo|logo|art|cover|folder|square|squareart|backgroundsquare)(?:-\d+)?)$", re.I)

_IETF = re.compile(r"^[A-Za-z]{2}-[A-Za-z]{2}$")
_WORD = re.compile(r"[A-Za-z]+(?:-[A-Za-z]{2})?")


def _parse_language(text: str) -> Language | None:
    """Validate ``text`` as ISO 639-1/-2 (B or T), IETF ``pt-BR`` or an English name."""
    try:
        if len(text) == 2 and text.isalpha():
            return Language.fromalpha2(text.lower())
        if len(text) == 3 and text.isalpha():
            low = text.lower()
            try:
                return Language.fromalpha3b(low)
            except Exception:
                return Language.fromalpha3t(low)
        if _IETF.match(text):
            return Language.fromietf(text)
        if len(text) >= 4 and text.isalpha():
            return Language.fromname(text)
    except Exception:  # babelfish raises LanguageReverseError / ValueError subclasses
        return None
    return None


def _language_code(lang: Language) -> str:
    """Shortest code of ``lang``: alpha-2, else alpha-3 (``und``, ``mul``... have no alpha-2)."""
    try:
        base = lang.alpha2
    except Exception:  # babelfish raises LanguageConvertError (str: the alpha-3 code) without alpha-2
        base = lang.alpha3
    return f"{base}-{lang.country.alpha2}" if lang.country else base


def split_sidecar_suffix(stem: str) -> tuple[str, SidecarInfo]:
    """Split trailing ``.lang`` / ``.forced`` / ``.sdh`` / ``.cc`` segments off a subtitle stem.

    The language is kept as written (``eng``, ``pt-BR``); flags are lower-cased.
    """
    parts = stem.split(".")
    lang: str | None = None
    flags: list[str] = []
    while len(parts) > 1 and parts[-1]:
        seg = parts[-1]
        if seg.lower() in SIDECAR_FLAGS:
            flag = seg.lower()
            if flag not in flags:
                flags.insert(0, flag)
        elif lang is None and _parse_language(seg) is not None and (
            classify_token(seg) in (None, TokenKind.LANGUAGE)
        ):
            lang = seg
        else:
            break
        parts.pop()
    return ".".join(parts), SidecarInfo(lang=lang, flags=flags)


def language_from_name(text: str) -> str | None:
    """Find a language in free text (``2_English`` -> ``en``, ``French`` -> ``fr``)."""
    words = _WORD.findall(text.replace("_", " "))
    for idx, word in enumerate(words):
        # short codes ("fr", "eng") are only trusted as the last word
        is_name = len(word) > 3 or "-" in word or idx == len(words) - 1
        lang = _parse_language(word) if is_name else None
        if lang is not None:
            return _language_code(lang)
    return None


def _key(text: str) -> str:
    return to_nfc(text).casefold()


def _link(sidecar: MediaItem, video: MediaItem, info: SidecarInfo, rule: str, conf: float) -> None:
    sidecar.parent_id = video.id
    if sidecar.id not in video.linked_ids:
        video.linked_ids.append(sidecar.id)
    sidecar.sidecar = info
    sidecar.confidence = conf if sidecar.confidence == 0.0 else min(sidecar.confidence, conf)
    sidecar.traces.append(RuleTrace("associate", sidecar.source.name, video.source.name,
                                    f"rule {rule}, confidence={conf}"))


def link_sidecar(sidecar: MediaItem, video: MediaItem, info: SidecarInfo, rule: str, conf: float) -> None:
    """Public wrapper: link a sidecar to a video (used for in-place Plex analysis)."""
    _link(sidecar, video, info, rule, conf)


def associate(items: list[MediaItem]) -> None:
    """Link subtitles/NFO/images to their video. Only the given list is considered."""
    videos = [i for i in items if i.role is FileRole.VIDEO and not i.is_dir]
    by_dir: dict[Path, list[MediaItem]] = {}
    for v in videos:
        by_dir.setdefault(v.source.parent, []).append(v)

    for item in items:
        if item.is_dir or item.role not in (FileRole.SUBTITLE, FileRole.METADATA, FileRole.IMAGE):
            continue
        path = item.source
        is_sub = item.role is FileRole.SUBTITLE
        stem = path.stem
        base, info = split_sidecar_suffix(stem) if is_sub else (stem, SidecarInfo())

        # a) same folder, same base stem; the full stem first, so Dr.No.srt next to Dr.No.mkv is not "Dr" in Norwegian
        same = [v for v in by_dir.get(path.parent, []) if _key(v.source.stem) == _key(stem)] if is_sub else []
        if same:
            info = SidecarInfo()
        else:
            same = [v for v in by_dir.get(path.parent, []) if _key(v.source.stem) == _key(base)]
        if same:
            _link(item, same[0], info, "a", CONF_SAME_STEM)
            continue
        if item.role is FileRole.IMAGE:
            # a') <video stem>-poster.jpg: the artwork follows the renamed video, suffix kept
            m = ARTWORK_SUFFIX_RE.match(stem)
            if m is not None:
                art = [v for v in by_dir.get(path.parent, []) if _key(v.source.stem) == _key(m["base"])]
                if art:
                    _link(item, art[0], SidecarInfo(suffix=m["suffix"].lower()), "a", CONF_SAME_STEM)
            continue
        if not is_sub:
            continue  # d) NFO and images: rule a only

        parent = path.parent
        # c) <F>/Subs/<video stem>/*.srt
        if parent.parent.name.casefold() in SUBS_FOLDERS:
            f_dir = parent.parent.parent
            match = [v for v in by_dir.get(f_dir, []) if _key(v.source.stem) == _key(parent.name)]
            if match:
                lang = language_from_name(stem) if info.lang is None else info.lang
                _link(item, match[0], SidecarInfo(lang=lang, flags=info.flags), "c", CONF_SUBS_STEM_FOLDER)
                continue
        # b) <F>/Subs/*.srt with exactly one video in F
        if parent.name.casefold() in SUBS_FOLDERS:
            candidates = by_dir.get(parent.parent, [])
            # several videos (episodes): only the one the subtitle is named after
            named = [v for v in candidates if _key(v.source.stem) in (_key(stem), _key(base))]
            candidates = named or candidates
            if len(candidates) == 1:
                lang = info.lang or language_from_name(stem)
                _link(item, candidates[0], SidecarInfo(lang=lang, flags=info.flags), "b", CONF_SUBS_FOLDER)
        # e) otherwise: stays standalone
