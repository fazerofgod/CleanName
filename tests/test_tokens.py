from __future__ import annotations

import pytest

from cleanname.core.tokens import TokenKind, canonical_edition, classify_token, protect_compounds, restore_compounds


@pytest.mark.parametrize(("token", "kind"), [
    ("1080p", TokenKind.RESOLUTION), ("2160P", TokenKind.RESOLUTION), ("UHD", TokenKind.RESOLUTION),
    ("BluRay", TokenKind.SOURCE), ("Blu-ray", TokenKind.SOURCE), ("WEB-DL", TokenKind.SOURCE),
    ("hdtv", TokenKind.SOURCE), ("x264", TokenKind.VIDEO_CODEC), ("H.264", TokenKind.VIDEO_CODEC),
    ("HEVC", TokenKind.VIDEO_CODEC), ("HDR10+", TokenKind.HDR), ("DoVi", TokenKind.HDR),
    ("TrueHD", TokenKind.AUDIO), ("DDP5.1", TokenKind.AUDIO), ("DD+5.1", TokenKind.AUDIO),
    ("DTS-HD.MA", TokenKind.AUDIO), ("5.1", TokenKind.CHANNELS), ("PROPER", TokenKind.FLAG),
    ("10bit", TokenKind.FLAG), ("TRUEFRENCH", TokenKind.LANGUAGE), ("MULTi", TokenKind.LANGUAGE),
    ("AMZN", TokenKind.STREAMING), ("mkv", TokenKind.CONTAINER),
])
def test_classify_token(token: str, kind: TokenKind) -> None:
    assert classify_token(token) is kind


@pytest.mark.parametrize("token", ["Matrix", "Dune", "1999", "", "Spider-Man"])
def test_classify_token_none(token: str) -> None:
    assert classify_token(token) is None


@pytest.mark.parametrize(("value", "expected"), [
    ("Directors Cut", "Director's Cut"), ("Director's Cut", "Director's Cut"),
    ("Extended", "Extended Edition"), ("Theatrical", "Theatrical Cut"), ("Unrated", "Unrated"),
    ("IMAX", "IMAX"), ("Ultimate", "Ultimate Edition"), ("Special", "Special Edition"),
    ("Collector", "Collector's Edition"), ("Criterion", "Criterion Collection"),
    ("Deluxe", "Deluxe Edition"), ("Alternative Cut", "Alternative Cut"),
    ("Limited", None), ("Fan", None), ("whatever", None),
])
def test_canonical_edition(value: str, expected: str | None) -> None:
    assert canonical_edition(value) == expected


def test_protect_restore_roundtrip() -> None:
    text = "A.B.DDP5.1.H.264-GROUP.TrueHD.7.1"
    protected = protect_compounds(text)
    assert "DDP5.1" not in protected
    assert restore_compounds(protected) == text
