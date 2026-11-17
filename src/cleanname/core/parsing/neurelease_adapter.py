"""Optional neural parser (neurelease), meant to be used as a *second opinion* only."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import date
from typing import Any

from cleanname.core.models import MediaType, ReleaseInfo, RuleTrace
from cleanname.core.normalize import apply_title_case, normalize_separators
from cleanname.core.parsing.base import extract_provider_ids, resolve_media_type
from cleanname.core.tokens import canonical_edition

log = logging.getLogger(__name__)

#: Upper bound of the confidence this parser reports (it never overrules guessit by itself).
_MAX_CONFIDENCE = 0.95
_NO_YEAR_CAP = 0.7


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _opt_str(value: Any) -> str | None:
    text = None if value is None else str(value).strip()
    return text or None


def _confidence(value: Any) -> float | None:
    conf = getattr(value, "confidence", None)
    return float(conf) if isinstance(conf, (int, float)) else None


def _first_text(items: Iterable[Any]) -> str | None:
    for item in items:
        text = _opt_str(item)
        if text:
            return text
    return None


class NeureleaseParser:
    """Release parser backed by the optional ``neurelease`` package.

    The package is imported lazily; use :meth:`is_available` to probe for it. ``parse``
    returns None when the package is missing, fails, or finds no title. Not thread-safe:
    use one instance per worker thread.
    """

    name = "neurelease"

    def __init__(self, title_case: str | None = None) -> None:
        self.title_case = title_case
        self._parser: Any = None

    @staticmethod
    def is_available() -> bool:
        """True if ``neurelease`` can be imported (package installed and native library loadable)."""
        try:
            import neurelease  # noqa: F401
        except Exception:  # ImportError, but also native-library loading errors
            return False
        return True

    def close(self) -> None:
        """Release the native parser, if one was created."""
        parser, self._parser = self._parser, None
        if parser is not None:
            parser.close()

    def parse(self, stem: str, *, is_dir: bool = False) -> ReleaseInfo | None:
        try:
            return self._parse(stem, is_dir)
        except Exception:  # missing package, model error, odd input: no second opinion
            log.debug("neurelease failed on %r", stem, exc_info=True)
            return None

    # -- helpers -------------------------------------------------------------

    def _engine(self) -> Any:
        if self._parser is None:
            from neurelease import Parser  # lazy: loads the native model

            self._parser = Parser()
        return self._parser

    def _case(self, text: str) -> str:
        return apply_title_case(text, self.title_case) if self.title_case else text

    def _parse(self, stem: str, is_dir: bool) -> ReleaseInfo | None:
        work, ids = extract_provider_ids(stem)
        if not work:
            return None
        res = self._engine().parse(work)
        raw_title = _opt_str(res.title)
        if not raw_title:
            return None
        prefix = _opt_str(res.franchise_prefix)  # "Marvels" + "Agents of S H I E L D"
        title = self._case(normalize_separators(f"{prefix} {raw_title}" if prefix else raw_title))
        if not title:
            return None
        data: dict[str, Any] = res.to_dict()

        info = ReleaseInfo(parser=self.name, provider_ids=ids, title=title)
        info.year = int(res.year) if res.year is not None else None
        if res.season is not None:
            info.season = int(res.season)
        # `res.episode` only holds the first number: the full list lives in to_dict().
        numbers = _as_list(data.get("episode")) or _as_list(data.get("absolute_episode"))
        info.episodes = [int(n) for n in dict.fromkeys(numbers)]
        air = res.date
        if air is not None:
            try:
                info.air_date = date(int(air.year), int(air.month), int(air.day))
            except (ValueError, TypeError, AttributeError):
                info.air_date = None
            if info.air_date is not None and info.year == info.air_date.year:
                info.year = None  # the "year" is the one of the air date (guessit does the same)
        info.episode_title = _opt_str(res.episode_title)
        info.alternative_title = _opt_str(res.alternative_title)
        info.is_complete = str(data.get("other", "")).lower() == "complete" or (
            str(res.pack_scope).lower() == "complete"
        )

        for value in res.edition:
            canon = canonical_edition(str(value))
            if canon and info.edition is None:
                info.edition = canon
            elif not canon:
                info.other_tags.append(str(value))
        info.release_group = _first_text(res.release_group)
        info.resolution = _opt_str(res.screen_size)
        info.source = _opt_str(res.source)
        info.video_codec = _opt_str(res.video_codec)
        info.streaming_service = _opt_str(res.streaming_service)
        info.languages = [str(v) for v in _as_list(res.language)]
        info.subtitle_languages = [str(v) for v in _as_list(res.subtitle_language)]
        info.traces.append(RuleTrace("neurelease", work, title, "neural second opinion"))

        # --- media type: structure first (same rules as guessit), `content` as a signal ---
        ambiguous = resolve_media_type(info, is_dir)
        content = str(res.content or "").lower()
        if info.media_type is MediaType.MOVIE and "series" in content:
            info.warnings.append("content reads as series but no episode number found")
        info.confidence = self._global_confidence(res, info, ambiguous)
        return info

    @staticmethod
    def _global_confidence(res: Any, info: ReleaseInfo, ambiguous: bool) -> float:
        """Lowest confidence among the key fields, scaled and capped."""
        key_fields = [res.title]
        if info.year is not None:
            key_fields.append(res.year)
        if info.season is not None:
            key_fields.append(res.season)
        if info.episodes:
            key_fields.append(res.episode if res.episode is not None else res.absolute_episode)
        confs = [c for c in (_confidence(f) for f in key_fields) if c is not None]
        value = _MAX_CONFIDENCE * min(confs, default=0.5)
        if info.media_type is MediaType.MOVIE and info.year is None:
            value = min(value, _NO_YEAR_CAP)
            info.warnings.append("year missing")
        if ambiguous:
            value -= 0.15
        return round(max(0.0, min(1.0, value)), 2)
