"""Release-name parsers: guessit primary, native rules as fallback, optional neural second opinion."""

from __future__ import annotations

import threading

from cleanname.core.models import ReleaseInfo
from cleanname.core.parsing import memo
from cleanname.core.parsing.base import ReleaseParser, extract_edition_tag, reading_key
from cleanname.core.parsing.guessit_adapter import GuessitParser
from cleanname.core.parsing.neurelease_adapter import NeureleaseParser
from cleanname.core.parsing.rules_parser import RulesParser

__all__ = [
    "CompositeParser", "GuessitParser", "NeureleaseParser", "ReleaseParser", "RulesParser", "get_parser",
]

#: Confidence ceiling when the second opinion disagrees (below the 0.6 review threshold).
DISAGREEMENT_CAP = 0.59
#: Confidence bonus when the second opinion agrees.
AGREEMENT_BONUS = 0.05
MAX_CONFIDENCE = 0.99


def describe_reading(info: ReleaseInfo) -> str:
    """Short human form of a reading: ``Title (Year) S01E02``."""
    text = info.title or "?"
    if info.year is not None:
        text += f" ({info.year})"
    if info.season is not None:
        text += f" S{info.season:02d}"
    if info.episodes:
        text += "".join(f"E{e:02d}" for e in info.episodes)
    elif info.air_date is not None:
        text += f" {info.air_date.isoformat()}"
    return text


class CompositeParser:
    """Try ``primary``; use ``fallback`` when it returns None or an empty title.

    An optional ``second_opinion`` parser reads the same name when ``primary`` succeeded: it never
    changes the reading, only the confidence (and a warning on disagreement). Never returns None.
    guessit / rebulk keep shared mutable state: ``parse`` is serialised by a lock, so two sessions
    (two windows, a leftover worker thread) can never run the engine at the same time.
    """

    name = "composite"

    def __init__(
        self,
        primary: ReleaseParser,
        fallback: ReleaseParser,
        second_opinion: ReleaseParser | None = None,
        second_opinion_enabled: bool = True,
        memoize: bool = False,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.second_opinion = second_opinion
        self.second_opinion_enabled = second_opinion_enabled
        #: remember results by (second opinion active, is_dir, stem), see :mod:`.memo`; only the
        #: shared parser (:func:`get_parser`) does, a hand-built one may use arbitrary parsers
        self.memoize = memoize
        self._lock = threading.RLock()

    @property
    def second_opinion_active(self) -> bool:
        """Does the second opinion take part in the readings right now?"""
        return self.second_opinion is not None and self.second_opinion_enabled

    def parse(self, stem: str, *, is_dir: bool = False) -> ReleaseInfo:
        """The reading of ``stem`` (a private object: callers may mutate it)."""
        if not self.memoize:
            return self.parse_raw(stem, is_dir=is_dir)
        active = self.second_opinion_active
        info = memo.lookup(active, is_dir, stem)
        if info is None:
            info = self.parse_raw(stem, is_dir=is_dir)
            memo.store(active, is_dir, stem, info)  # a copy: stored before any caller can mutate it
        return info

    def parse_raw(self, stem: str, *, is_dir: bool = False) -> ReleaseInfo:
        """Parse without any memo."""
        with self._lock:
            return self._parse(stem, is_dir)

    def _parse(self, stem: str, is_dir: bool) -> ReleaseInfo:
        stem, edition = extract_edition_tag(stem)
        info = self._parse_untagged(stem, is_dir)
        info.edition = edition or info.edition
        return info

    def _parse_untagged(self, stem: str, is_dir: bool) -> ReleaseInfo:
        for parser in (self.primary, self.fallback):
            try:
                info = parser.parse(stem, is_dir=is_dir)
            except Exception:  # a broken parser must not break the pipeline
                info = None
            if info is not None and info.title:
                if parser is self.primary:
                    self._apply_second_opinion(info, stem, is_dir)
                return info
        return ReleaseInfo(title=None, confidence=0.0, warnings=["unrecognized name"])

    def _apply_second_opinion(self, info: ReleaseInfo, stem: str, is_dir: bool) -> None:
        if self.second_opinion is None or not self.second_opinion_enabled:
            return
        try:
            other = self.second_opinion.parse(stem, is_dir=is_dir)
        except Exception:  # the second opinion is optional: ignore its failures
            return
        if other is None or not other.title:
            return
        if reading_key(info) == reading_key(other):
            info.confidence = round(min(MAX_CONFIDENCE, info.confidence + AGREEMENT_BONUS), 2)
        else:
            info.warnings.append(
                f"second opinion ({self.second_opinion.name}) reads: {describe_reading(other)}"
            )
            info.confidence = min(info.confidence, DISAGREEMENT_CAP)


_PARSER: CompositeParser | None = None


def _make_second_opinion() -> ReleaseParser | None:
    """The neural second opinion, or None when ``neurelease`` is not installed."""
    return NeureleaseParser() if NeureleaseParser.is_available() else None


def get_parser(second_opinion: bool = True) -> CompositeParser:
    """Lazy singleton (guessit's first call is slow); its ``parse`` is thread-safe (serialised).

    ``second_opinion`` (``Settings.parsing.second_opinion``) switches the optional neurelease
    second opinion on or off; it has no effect when neurelease is not installed.
    """
    global _PARSER
    if _PARSER is None:
        _PARSER = CompositeParser(GuessitParser(), RulesParser(), _make_second_opinion(), memoize=True)
    _PARSER.second_opinion_enabled = second_opinion
    return _PARSER
