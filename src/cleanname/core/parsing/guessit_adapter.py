"""Primary parser: guessit for detection, raw text for the title (no guessit rewriting)."""

from __future__ import annotations

import logging
import re
from datetime import date
from typing import Any

from cleanname.core.models import MediaType, ReleaseInfo, RuleTrace
from cleanname.core.normalize import apply_title_case, normalize_separators
from cleanname.core.parsing.base import extract_provider_ids, resolve_media_type
from cleanname.core.tokens import canonical_edition, is_strong_technical

log = logging.getLogger(__name__)

#: guessit properties that mark the end of the title when they come first.
TECH_KEYS: tuple[str, ...] = (
    "screen_size", "source", "video_codec", "audio_codec", "other", "streaming_service",
)
#: Technical properties reported in the "removed tokens" trace.
REMOVED_KEYS: tuple[str, ...] = TECH_KEYS + (
    "audio_channels", "release_group", "language", "subtitle_language", "crc32",
    "video_profile", "audio_profile",
)
_REINTEGRATE_KEYS: tuple[str, ...] = ("part", "country", "language", "volume", "alternative_title")
#: Words guessit leaves out of a part/episode/volume match span.
_PREFIX_WORDS: frozenset[str] = frozenset({
    "part", "pt", "episode", "ep", "e", "s", "season", "vol", "volume", "cd", "disc", "chapter",
})
_HDR_VALUES: dict[str, str] = {"hdr10": "HDR10", "hdr10+": "HDR10+", "dolby vision": "Dolby Vision", "hlg": "HLG"}
_SEPARATORS = re.compile(r"[\s._\-]+")


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _gap_ok(gap: str) -> bool:
    """True if ``gap`` holds only separators and part/episode prefix words."""
    words = _SEPARATORS.sub(" ", gap).strip().split()
    return all(w.lower() in _PREFIX_WORDS for w in words)


class GuessitParser:
    """Release parser backed by guessit.

    ``title_case`` is applied to titles when set (None keeps the text as written;
    the cleaner applies the user policy itself).
    """

    name = "guessit"

    def __init__(self, title_case: str | None = None) -> None:
        self.title_case = title_case

    def parse(self, stem: str, *, is_dir: bool = False) -> ReleaseInfo | None:
        try:
            return self._parse(stem, is_dir)
        except Exception:  # guessit/rebulk can raise on odd inputs: let the fallback try
            log.exception("guessit failed on %r", stem)
            return None

    # -- helpers -------------------------------------------------------------

    def _case(self, text: str) -> str:
        return apply_title_case(text, self.title_case) if self.title_case else text

    def _parse(self, stem: str, is_dir: bool) -> ReleaseInfo | None:
        from guessit import guessit  # lazy: the first call is slow

        work, ids = extract_provider_ids(stem)
        if not work:
            return None
        result = guessit(work, {"name_only": True})
        matches = result.matches
        titles = matches.get("title") or []
        if not titles:
            return None
        tm = titles[0]

        info = ReleaseInfo(parser=self.name, provider_ids=ids)
        confidence = 0.9

        # "Spider-Man.2002": guessit takes the first word for a release group ("sparks-inception.2010")
        title_start = tm.start
        first = (matches.get("release_group") or [None])[0]
        if first is not None and first.start == 0 and work[first.end:tm.start] == "-" and work[0].isalnum():
            if first.raw.istitle():
                title_start = 0
            else:
                confidence = 0.55  # below the review threshold: the user decides
                info.warnings.append(f"“{first.raw}” was read as a release group, not as part of the title")

        # --- structural fields ---
        year_val = _as_list(result.get("year"))
        year = year_val[-1] if year_val else None
        info.year = year
        year_starts = [m.start for m in matches.get("year", []) if m.value == year]
        seasons = _as_list(result.get("season"))
        if seasons:
            info.season = int(seasons[0])
            if len(seasons) > 1:
                info.warnings.append(f"multiple seasons {seasons}: using first")
        info.episodes = [int(e) for e in dict.fromkeys(_as_list(result.get("episode")))]
        air = result.get("date")
        info.air_date = air if isinstance(air, date) else None

        # --- title zone ---
        episodes_are_title = bool(info.episodes) and info.season is None and year is not None \
            and info.air_date is None
        struct = list(year_starts)
        for key in ("season", "date"):
            struct += [m.start for m in matches.get(key, [])]
        if not episodes_are_title:
            struct += [m.start for m in matches.get("episode", [])]
        tech = [m.start for k in TECH_KEYS for m in matches.get(k, [])]
        struct = [s for s in struct if s >= tm.end]
        tech = [s for s in tech if s >= tm.end]
        struct_end = min(struct) if struct else None
        zone_end = min(struct + tech) if (struct or tech) else len(work)
        keys = _REINTEGRATE_KEYS + (("episode",) if episodes_are_title else ())
        seen: set[tuple[int, int]] = set()
        cands = []
        for key in keys:
            for m in matches.get(key, []):
                span = (m.start, m.end)
                if m.start < tm.end or m.end > zone_end or span in seen:
                    continue
                if key == "language" and struct_end is None:
                    continue  # "Movie.FRENCH.1080p": the language is a tag, not a title word
                seen.add(span)
                cands.append((key, m))
        cands.sort(key=lambda km: km[1].start)
        chosen: list[tuple[str, Any]] = []
        pos = tm.end
        for key, m in cands:
            if not _gap_ok(work[pos:m.start]):
                break
            chosen.append((key, m))
            pos = m.end
        country_suffix = None
        if chosen and chosen[-1][0] == "country" and _gap_ok(work[chosen[-1][1].end:zone_end]):
            country_suffix = chosen.pop()[1].raw
        new_end = chosen[-1][1].end if chosen else tm.end
        reconciled = bool(chosen) or country_suffix is not None

        title = normalize_separators(work[title_start:new_end])
        if country_suffix:
            title += f" ({country_suffix.upper()})"
        title = self._case(title)
        if not title:
            return None
        info.title = title
        info.traces.append(RuleTrace(
            "title-zone", work[tm.start:tm.end], title,
            f"zone_end={zone_end}; reintegrated="
            + (", ".join(f"{k}:{m.raw}" for k, m in chosen) or "none")
            + (f"; country=({country_suffix})" if country_suffix else ""),
        ))
        if reconciled:
            confidence -= 0.05
        used = {(m.start, m.end) for _k, m in chosen}

        # --- episode title ---
        for em in (matches.get("episode_title") or [])[:1]:
            ep_title = normalize_separators(work[em.start:em.end])
            ep_title = self._case(ep_title.strip(" -"))
            info.episode_title = ep_title or None

        # --- other properties ---
        info.alternative_title = (
            normalize_separators(matches["alternative_title"][0].raw)
            if matches.get("alternative_title") else None
        )
        if info.air_date and not info.episode_title and info.alternative_title:
            # "Show (2005) - 2011-11-15 - Guest": with a year guessit calls the guest an alternative title
            dates = matches.get("date") or []
            alt = matches["alternative_title"][0]
            if dates and alt.start >= dates[0].end:
                info.episode_title = self._case(info.alternative_title.strip(" -")) or None
                info.alternative_title = None
        details = {str(v).lower() for v in _as_list(result.get("episode_details"))}
        info.is_special = "special" in details
        for val in _as_list(result.get("other")):
            low = str(val).lower()
            if low == "complete":
                info.is_complete = True
            elif low in _HDR_VALUES:
                info.hdr.append(_HDR_VALUES[low])
            else:
                info.other_tags.append(str(val))
        parts = [m for m in matches.get("part", []) if (m.start, m.end) not in used]
        if parts:
            info.part = str(parts[0].value)
        elif result.get("cd") is not None:
            info.part = str(_as_list(result.get("cd"))[0])
        else:  # disc / disk / dvd N at the end of the name (guessit only knows cd, part, pt)
            tail = _DISC_TAIL.search(work)
            if tail is not None and tail.start() > 0:
                info.part = tail.group(1).lstrip("0") or "0"
                if info.episode_title and info.episode_title.lower().replace(" ", "") == tail.group(0).strip(" ._-[()]").lower().replace(" ", ""):
                    info.episode_title = None
        for val in _as_list(result.get("edition")):
            canon = canonical_edition(str(val))
            if canon and info.edition is None:
                info.edition = canon
            elif not canon:
                info.other_tags.append(str(val))
        first = lambda key: (_as_list(result.get(key)) or [None])[0]  # noqa: E731
        info.resolution = _opt_str(first("screen_size"))
        info.source = _opt_str(first("source"))
        info.video_codec = _opt_str(first("video_codec"))
        info.audio_codecs = [str(v) for v in _as_list(result.get("audio_codec"))]
        info.audio_channels = _opt_str(first("audio_channels"))
        info.languages = [str(v) for v in _as_list(result.get("language"))]
        info.subtitle_languages = [str(v) for v in _as_list(result.get("subtitle_language"))]
        info.release_group = _opt_str(first("release_group")) if title_start == tm.start else None
        info.streaming_service = _opt_str(first("streaming_service"))
        if matches.get("country"):
            info.country = matches["country"][0].raw

        # --- removed tokens trace ---
        removed = sorted(
            (m for k in REMOVED_KEYS for m in matches.get(k, []) if m.start >= new_end and m.raw),
            key=lambda m: m.start,
        )
        raws = list(dict.fromkeys(m.raw.strip("[]() ") for m in removed))
        if raws:
            info.traces.append(RuleTrace(
                "technical-tokens", work, title, "removed technical tokens: " + ", ".join(raws)
            ))

        # --- media type and confidence ---
        ambiguous = resolve_media_type(info, is_dir)
        if info.media_type is MediaType.MOVIE:
            if year is None:
                confidence = min(confidence, 0.7) - (0.05 if reconciled else 0.0)
                info.warnings.append("year missing")
            if re.search(r"\bepisode\b", title, re.I):
                info.warnings.append("title contains 'Episode': treated as a movie")
        if title.replace(" ", "").isdigit():
            confidence -= 0.1
            info.warnings.append("numeric title")
        leftovers = [w for w in title.split() if is_strong_technical(w)]
        if leftovers:
            confidence -= 0.2
            info.warnings.append("technical token left in title: " + ", ".join(leftovers))
        if ambiguous:
            confidence -= 0.15
        if any(w.startswith("absolute numbering") for w in info.warnings):
            confidence = min(confidence, 0.5)
        info.confidence = round(max(0.0, min(1.0, confidence)), 2)
        return info


_DISC_TAIL = re.compile(r"[\s._\-\[(](?:disc|disk|dvd)[\s._-]?(\d{1,2})[\s.)\]]*$", re.I)


def _opt_str(value: Any) -> str | None:
    return None if value is None else str(value)
