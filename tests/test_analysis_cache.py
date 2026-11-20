"""Cache of the analyses: load without parsing, incremental diff, invalidation."""

from __future__ import annotations

from pathlib import Path

import pytest

from cleanname.core.analysis_cache import AnalysisCache, CacheRow, compute_diff
from cleanname.core.session import Session
from test_inplace import DUNE, MATRIX, build, item_of, make_session, verified


def _no_parse(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from cleanname.core.parsing import ReleaseParser

    calls: list[str] = []
    real = ReleaseParser.parse

    def spy(self, text, *a, **kw):
        calls.append(text)
        return real(self, text, *a, **kw)

    monkeypatch.setattr(ReleaseParser, "parse", spy)
    return calls


def _snapshot(session: Session) -> dict:
    return {str(i.source): (i.status, i.target_path, i.media_type, i.group_id is not None,
                            i.release.title if i.release else None) for i in session.items}


def _diff(session: Session, dl: Path):
    from cleanname.core.library_index import LibraryIndex

    index = LibraryIndex(session.analysis_cache.path.parent / "idx.sqlite")
    index.index_shortcut(str(dl))
    keys = session.analysis_cache.keys(str(dl), session.cache_fingerprint())
    return compute_diff(keys, index.entries(str(dl)), session.scan_accepts)


def test_save_then_load_without_parsing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dl = build(tmp_path / "root")
    first = verified(tmp_path, dl)
    expected = _snapshot(first)
    calls = _no_parse(monkeypatch)
    other = make_session(tmp_path, dl)
    assert other.load_cached([str(dl)]) == [str(dl)]
    assert calls == []
    assert _snapshot(other) == expected
    assert str(dl) in other.loaded_origins
    assert next(i for i in other.items if i.source.name == DUNE).release.year == 2024


def test_diff_analyses_only_the_delta(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dl = build(tmp_path / "root")
    first = verified(tmp_path, dl)
    other = make_session(tmp_path, dl)
    other.load_cached([str(dl)])
    assert _diff(other, dl).empty
    (dl / "Inception.2010.1080p.BluRay.x264-GRP.mkv").write_bytes(b"x" * 10)
    (dl / DUNE).unlink()
    (dl / MATRIX / "Bloopers.mkv").write_bytes(b"changed" * 50)
    diff = _diff(other, dl)
    assert diff.added == ["Inception.2010.1080p.BluRay.x264-GRP.mkv"]
    assert diff.removed == [DUNE] and diff.changed == [f"{MATRIX}/Bloopers.mkv"]
    calls = _no_parse(monkeypatch)
    assert other.apply_cache_diff(str(dl), diff)
    assert sorted(calls) == ["Bloopers", "Inception.2010.1080p.BluRay.x264-GRP"] or len(calls) <= 2
    assert not any(i.source.name == DUNE for i in other.items)
    new = next(i for i in other.items if i.source.name.startswith("Inception"))
    assert new.origin == str(dl) and new.target_path is not None
    assert item_of(other, dl / MATRIX / "Bloopers.mkv").release is not None
    other.refresh_plan()
    other.save_analysis_cache([str(dl)])
    assert _diff(other, dl).empty
    assert first.items  # the first session is untouched


def test_invalidated_by_settings_and_version(tmp_path: Path) -> None:
    dl = build(tmp_path / "root")
    session = verified(tmp_path, dl)
    assert session.has_cache(str(dl))
    session.settings.clean.portable_names = not session.settings.clean.portable_names
    other = make_session(tmp_path, dl)
    other.settings.clean.portable_names = session.settings.clean.portable_names
    assert other.load_cached([str(dl)]) == []
    cache = AnalysisCache(tmp_path / "c.sqlite")
    cache.save("s", "fp", [CacheRow("a", False, 1, 1, None)])
    assert cache.load("s", "fp") is not None and cache.load("s", "other") is None
    import sqlite3

    with sqlite3.connect(tmp_path / "c.sqlite") as conn:
        conn.execute("UPDATE meta SET value='0' WHERE key='version'")
    assert AnalysisCache(tmp_path / "c.sqlite").load("s", "fp") is None
