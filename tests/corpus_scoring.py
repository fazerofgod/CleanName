"""Shared loading and scoring of the release-name corpus (used by test_corpus and the bench)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cleanname.core.library import title_key
from cleanname.core.models import ReleaseInfo

CORPUS_PATH = Path(__file__).parent / "data" / "release_corpus.json"
#: Scored fields. A field missing from a corpus case is not scored for that case.
FIELDS: tuple[str, ...] = ("title", "year", "season", "episodes", "media_type")


def load_corpus() -> list[dict[str, Any]]:
    return json.loads(CORPUS_PATH.read_text(encoding="utf-8"))["cases"]


def case_id(case: dict[str, Any]) -> str:
    return ("[dir] " if case["is_dir"] else "") + case["name"]


def field_results(info: ReleaseInfo | None, case: dict[str, Any]) -> dict[str, bool]:
    """Per-field correctness for the fields the case defines (all False when ``info`` is None)."""
    results: dict[str, bool] = {}
    for name in FIELDS:
        if name not in case:
            continue
        if info is None or info.title is None:
            results[name] = False
            continue
        if name == "title":
            results[name] = title_key(info.title) == title_key(case["title"])
        elif name == "episodes":
            results[name] = list(info.episodes) == case["episodes"]
        elif name == "media_type":
            results[name] = info.media_type.value == case["media_type"]
        else:
            results[name] = getattr(info, name) == case[name]
    return results


def mismatches(info: ReleaseInfo | None, case: dict[str, Any]) -> set[str]:
    return {name for name, ok in field_results(info, case).items() if not ok}
