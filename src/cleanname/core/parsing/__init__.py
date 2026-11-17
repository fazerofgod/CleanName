"""Release-name parsers: guessit primary, native rules as fallback."""

from __future__ import annotations

from cleanname.core.models import ReleaseInfo
from cleanname.core.parsing.base import ReleaseParser
from cleanname.core.parsing.guessit_adapter import GuessitParser
from cleanname.core.parsing.rules_parser import RulesParser

__all__ = ["CompositeParser", "GuessitParser", "ReleaseParser", "RulesParser", "get_parser"]


class CompositeParser:
    """Try ``primary``; use ``fallback`` when it returns None or an empty title.

    Never returns None. Not thread-safe by design: use it from a single worker thread.
    """

    name = "composite"

    def __init__(self, primary: ReleaseParser, fallback: ReleaseParser) -> None:
        self.primary = primary
        self.fallback = fallback

    def parse(self, stem: str, *, is_dir: bool = False) -> ReleaseInfo:
        for parser in (self.primary, self.fallback):
            try:
                info = parser.parse(stem, is_dir=is_dir)
            except Exception:  # a broken parser must not break the pipeline
                info = None
            if info is not None and info.title:
                return info
        return ReleaseInfo(title=None, confidence=0.0, warnings=["unrecognized name"])


_PARSER: CompositeParser | None = None


def get_parser() -> CompositeParser:
    """Lazy singleton (guessit's first call is slow). Use from a single worker thread."""
    global _PARSER
    if _PARSER is None:
        _PARSER = CompositeParser(GuessitParser(), RulesParser())
    return _PARSER
