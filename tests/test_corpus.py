"""The shared parsing pipeline must score as expected on the release corpus."""

from __future__ import annotations

from typing import Any

import pytest
from corpus_scoring import case_id, load_corpus, mismatches

from cleanname.core.parsing import get_parser

#: Known pipeline failures: corpus case id -> fields that are wrong. Empty = guessit gets them all.
KNOWN_FAILURES: dict[str, set[str]] = {}

CASES = load_corpus()


def test_corpus_is_well_formed() -> None:
    assert len(CASES) >= 100
    ids = [case_id(c) for c in CASES]
    assert len(ids) == len(set(ids))
    assert {c["media_type"] for c in CASES} == {"movie", "episode", "season_pack"}
    assert set(KNOWN_FAILURES) <= set(ids)


@pytest.mark.parametrize("case", CASES, ids=case_id)
def test_pipeline_matches_corpus(case: dict[str, Any]) -> None:
    info = get_parser().parse(case["name"], is_dir=case["is_dir"])
    assert mismatches(info, case) == KNOWN_FAILURES.get(case_id(case), set())
