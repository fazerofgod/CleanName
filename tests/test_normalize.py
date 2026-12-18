from __future__ import annotations

import unicodedata

import pytest

from cleanname.core.normalize import (
    apply_title_case,
    collapse_spaces,
    normalize_separators,
    sanitize_component,
    split_extension,
    to_nfc,
    truncate_name,
)

KNOWN = {"mkv", "srt", "nfo", "txt"}


@pytest.mark.parametrize(("raw", "expected"), [
    ("The.Matrix", "The Matrix"), ("The_Matrix", "The Matrix"), ("Spider-Man.No.Way.Home", "Spider-Man No Way Home"),
    ("9-1-1.", "9-1-1"), ("S.H.I.E.L.D", "S.H.I.E.L.D."), ("Marvels.Agents.of.S.H.I.E.L.D.", "Marvels Agents of S.H.I.E.L.D."),
    ("d'Amélie.Poulain", "d'Amélie Poulain"),
])
def test_normalize_separators(raw: str, expected: str) -> None:
    assert normalize_separators(raw) == expected


def test_collapse_and_nfc() -> None:
    assert collapse_spaces("  a   b \n c ") == "a b c"
    assert to_nfc(unicodedata.normalize("NFD", "é")) == "é"


@pytest.mark.parametrize(("text", "policy", "expected"), [
    ("the dark knight", "auto", "The Dark Knight"), ("INCEPTION", "auto", "Inception"),
    ("The Matrix", "auto", "The Matrix"), ("iPhone Story", "auto", "iPhone Story"),
    ("USA", "auto", "USA"),  # fewer than 4 letters upper stays
    ("lord of the rings", "preserve", "lord of the rings"), ("lord of the rings", "title", "Lord of the Rings"),
    ("star wars ii", "auto", "Star Wars II"), ("le fabuleux destin d'amélie", "auto", "Le Fabuleux Destin d'Amélie"),
    ("blade runner 2049", "auto", "Blade Runner 2049"), ("spider-man", "auto", "Spider-Man"),
    ("THE END OF DAYS", "title", "The End of Days"),
])
def test_apply_title_case(text: str, policy: str, expected: str) -> None:
    assert apply_title_case(text, policy) == expected


@pytest.mark.parametrize(("name", "kwargs", "expected"), [
    ("Star Trek: Voyager", {}, "Star Trek - Voyager"),
    ("a/b\\c", {}, "a-b-c"),
    ('What? *Is* <this> | "x"', {}, "What Is this 'x'"),
    ('What?', {"portable": False}, "What?"),
    ("..", {}, "_"), (".", {}, "_"), ("", {}, "_"),
    (" .hidden. ", {}, "hidden"), ("a\x00b\x1fc", {}, "abc"),
    ("A: B", {"colon_replacement": "_"}, "A_ B"),
])
def test_sanitize_component(name: str, kwargs: dict, expected: str) -> None:
    assert sanitize_component(name, **kwargs) == expected


def test_truncate_name_ascii_and_accents() -> None:
    stem, cut = truncate_name("a" * 300, ".mkv")
    assert cut and len((stem + ".mkv").encode()) <= 255
    stem, cut = truncate_name("é" * 300, ".mkv")
    assert cut and len((stem + ".mkv").encode()) <= 255
    assert set(stem) == {"é"}
    assert truncate_name("short", ".mkv") == ("short", False)


@pytest.mark.parametrize(("name", "is_dir", "expected"), [
    ("Movie.2019.1080p", False, ("Movie.2019.1080p", "")),
    ("Show.S01E01.HDTV", False, ("Show.S01E01.HDTV", "")),
    ("The.Matrix.MKV", False, ("The.Matrix", ".MKV")),
    ("a.srt", False, ("a", ".srt")), ("Movie.2019", False, ("Movie.2019", "")),
    ("Folder.With.Dots.mkv", True, ("Folder.With.Dots.mkv", "")),
    ("data.abcd", False, ("data", ".abcd")), ("noext", False, ("noext", "")),
    ("x264-GROUP", False, ("x264-GROUP", "")),
])
def test_split_extension(name: str, is_dir: bool, expected: tuple[str, str]) -> None:
    assert split_extension(name, is_dir, KNOWN) == expected


def test_sanitize_component_drops_invisible_format_marks() -> None:
    assert sanitize_component("Film\u200b\u202egpj\ufeff.mkv") == "Filmgpj.mkv"
    assert sanitize_component("\U0001F468\u200d\U0001F469") == "\U0001F468\u200d\U0001F469"  # ZWJ emoji kept
