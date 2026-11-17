"""Metadata provider contract.

No implementation exists yet (TMDB is planned for later) and nothing in this module
performs network access. It only defines the shapes exchanged with a future provider.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from cleanname.core.models import MediaType


@dataclass(slots=True)
class MetadataCandidate:
    """One search result returned by a metadata provider."""

    title: str
    year: int | None
    media_type: MediaType
    provider: str
    provider_id: str
    overview: str = ""


class MetadataProvider(Protocol):
    """Searches an online catalogue; implementations must be explicit opt-in."""

    def search_movie(self, title: str, year: int | None = None) -> list[MetadataCandidate]: ...

    def search_show(self, title: str, year: int | None = None) -> list[MetadataCandidate]: ...
