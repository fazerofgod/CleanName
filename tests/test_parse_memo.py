"""Parse memo: L1 copies, L2 persistence and versioning, resilience, inline vs process pool."""

from __future__ import annotations

import dataclasses
import sqlite3
from pathlib import Path

import pytest

from cleanname.core.models import ReleaseInfo
from cleanname.core.parsing import GuessitParser, get_parser, memo


def _names(count: int = 200) -> list[tuple[bool, str]]:
    out: list[tuple[bool, str]] = []
    for n in range(count):
        kind = n % 4
        if kind == 0:
            out.append((False, f"Some.Movie.Number.{n}.{1990 + n % 30}.1080p.BluRay.x264-GRP{n}"))
        elif kind == 1:
            out.append((False, f"Great.Show.{n}.S{n % 9 + 1:02d}E{n % 20 + 1:02d}.720p.WEB-DL.AAC2.0.H.264-TEAM"))
        elif kind == 2:
            out.append((True, f"Another Film {n} ({1980 + n % 40})"))
        else:
            out.append((True, f"Series Name {n} Saison {n % 5 + 1}"))
    return out


def _bare(info: ReleaseInfo) -> ReleaseInfo:
    return dataclasses.replace(info, traces=[])  # L2 does not keep the rule traces


def test_l1_returns_independent_copies() -> None:
    parser = get_parser(False)
    first = parser.parse("Dune.2021.2160p.BluRay-GRP")
    title = first.title
    first.title = "MUTATED"
    first.warnings.append("mutated")
    second = parser.parse("Dune.2021.2160p.BluRay-GRP")
    assert second.title == title and "mutated" not in second.warnings
    assert second is not first


def test_l2_survives_a_fresh_l1_and_is_wiped_on_version_change(monkeypatch) -> None:
    parser = get_parser(False)
    names = _names(12)
    expected = {k: _bare(parser.parse(k[1], is_dir=k[0])) for k in names}
    memo.flush()
    memo.reset()  # simulated restart: L1 is empty, the file stays

    calls: list[str] = []
    real = GuessitParser.parse

    def counting(self, stem, **kwargs):
        calls.append(stem)
        return real(self, stem, **kwargs)

    monkeypatch.setattr(GuessitParser, "parse", counting)
    for (is_dir, stem), info in expected.items():
        assert _bare(parser.parse(stem, is_dir=is_dir)) == info
    assert calls == []  # everything came from L2

    monkeypatch.setattr(memo, "PARSE_CACHE_VERSION", "other")
    memo.reset()
    parser.parse(names[0][1], is_dir=names[0][0])
    assert calls == [names[0][1]]  # the table was wiped: parsed again


def test_broken_or_locked_l2_never_breaks_parsing(tmp_path: Path, monkeypatch) -> None:
    path = memo.cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"this is not a database" * 100)
    memo.reset()
    parser = get_parser(False)
    assert parser.parse("Dune.2021.2160p.BluRay-GRP").title
    memo.flush()  # must not raise either

    path.unlink()
    memo.reset()
    parser.parse("Heat.1995.1080p.BluRay-GRP")
    memo.flush()
    monkeypatch.setattr(memo, "L2_TIMEOUT", 0.05)
    memo.reset()
    locker = sqlite3.connect(path)
    try:
        locker.execute("BEGIN EXCLUSIVE")
        assert parser.parse("Alien.1979.1080p.BluRay-GRP").title
        memo.flush()
    finally:
        locker.rollback()
        locker.close()


def test_pool_and_inline_prefetch_give_the_same_releases(monkeypatch, tmp_path: Path) -> None:
    parser = get_parser(False)
    names = _names(200)
    reference = {k: parser.parse_raw(k[1], is_dir=k[0]) for k in names}

    monkeypatch.setattr(memo, "PARALLEL_ENABLED", True)
    progress: list[tuple[int, int]] = []
    try:
        assert memo.prefetch(parser, names, progress=lambda d, t: progress.append((d, t)))
        assert memo._POOL is not None  # 200 misses >= PARALLEL_MIN: the pool did the work
        assert progress and progress[-1] == (len(names), len(names))
        for (is_dir, stem), expected in reference.items():
            assert memo.lookup(False, is_dir, stem) == expected
    finally:
        memo.shutdown_pool()
    assert memo._POOL is None

    monkeypatch.setenv("CLEANNAME_HOME", str(tmp_path / "other_home"))  # an empty L2
    memo.reset()
    monkeypatch.setattr(memo, "PARALLEL_ENABLED", False)
    assert memo.prefetch(parser, names)
    for (is_dir, stem), expected in reference.items():
        assert memo.lookup(False, is_dir, stem) == expected


def test_prefetch_cancel_returns_false() -> None:
    import threading

    cancel = threading.Event()
    cancel.set()
    assert memo.prefetch(get_parser(False), _names(20), cancel=cancel) is False


@pytest.mark.parametrize("kind", ["video", "subtitle", "folder", "image"])
def test_parser_inputs_match_what_classify_parses(kind: str, tmp_path: Path) -> None:
    from cleanname.core.classify import classify_item, parser_inputs
    from cleanname.core.config import Settings
    from cleanname.core.models import MediaItem

    name = {"video": "Dune.2021.1080p-GRP.mkv", "subtitle": "Dune.2021.1080p-GRP.en.forced.srt",
            "folder": "Dune.2021.1080p-GRP", "image": "poster.jpg"}[kind]
    item = MediaItem(source=tmp_path / name, is_dir=kind == "folder")
    settings = Settings()
    keys = parser_inputs(item, settings)
    assert len(keys) == (0 if kind == "image" else 1)
    seen: list[tuple[bool, str]] = []

    class Spy:
        name = "spy"

        def parse(self, stem, *, is_dir=False):
            seen.append((is_dir, stem))
            return get_parser(False).parse_raw(stem, is_dir=is_dir)

    classify_item(item, settings, Spy())  # type: ignore[arg-type]
    assert seen == keys
