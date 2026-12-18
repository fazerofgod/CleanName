"""A verify parses each name once, never re-analyses the other shortcuts, and reports honest progress."""

from __future__ import annotations

from pathlib import Path

from cleanname.core import session as session_mod
from cleanname.core.config import Settings
from cleanname.core.parsing import GuessitParser, memo
from cleanname.core.session import Session

COUNT = 300


def _library(root: Path, name: str, count: int = COUNT) -> Path:
    """``count`` movie folders, each with a video and a subtitle (distinct names)."""
    base = root / name
    for n in range(count):
        folder = base / f"{name} Movie {n:03d} ({1950 + n % 70}) 1080p-GRP"
        folder.mkdir(parents=True)
        (folder / f"{folder.name}.mkv").write_bytes(b"x")
        (folder / f"{folder.name}.en.srt").write_bytes(b"x")
    return base


def _session(*shortcuts: Path) -> Session:
    return Session(Settings(bookmarks=[str(p) for p in shortcuts]))


def test_verify_parses_each_name_once_and_leaves_the_other_shortcut_alone(
        tmp_path: Path, monkeypatch) -> None:
    other, mine = _library(tmp_path, "Other"), _library(tmp_path, "Mine")
    session = _session(other, mine)
    session.verify([str(other)])
    assert str(other) in session.loaded_origins
    monkeypatch.setenv("CLEANNAME_HOME", str(tmp_path / "fresh_home"))  # no L2 to hide a re-parse
    memo.reset()

    calls: list[tuple[bool, str]] = []
    real = GuessitParser.parse

    def counting(self, stem, *, is_dir=False):
        calls.append((is_dir, stem))
        return real(self, stem, is_dir=is_dir)

    analysed: list[int] = []
    real_analyze = session_mod.analyze_plex

    def spy(items, *args, **kwargs):
        analysed.append(len(items))
        return real_analyze(items, *args, **kwargs)

    monkeypatch.setattr(GuessitParser, "parse", counting)
    monkeypatch.setattr(session_mod, "analyze_plex", spy)

    result = session.verify([str(mine)])
    assert len(result.added) >= COUNT
    assert len(calls) == len(set(calls))  # at most one guessit call per distinct name
    assert not [c for c in calls if "Other" in c[1]]  # the other shortcut was not parsed
    # one pass over the scanned items (+1: the shortcut folder, analysed but not listed), no global pass
    assert max(analysed) <= len([i for i in session.items if i.origin == str(mine)]) + 1

    calls.clear()
    session.verify([str(mine)])  # same shortcut again: every name is memoised
    assert calls == []


def test_verify_progress_ends_complete_and_never_goes_backwards(tmp_path: Path) -> None:
    mine = _library(tmp_path, "Mine", 60)
    session = _session(mine)
    seen: list[tuple[int, int]] = []
    session.verify([str(mine)], progress=lambda d, t: seen.append((d, t)))
    assert seen and seen[-1][0] == seen[-1][1] > 0
    assert len({t for _d, t in seen}) == 1  # one scale for the whole analysis
    assert [d for d, _t in seen] == sorted(d for d, _t in seen)


def test_refresh_of_a_loaded_shortcut_reanalyses_only_its_own_items(tmp_path: Path, monkeypatch) -> None:
    other, mine = _library(tmp_path, "Other", 40), _library(tmp_path, "Mine", 40)
    session = _session(other, mine)
    session.verify([str(other), str(mine)])
    new = mine / "Mine Movie 999 (2001) 1080p-GRP"
    new.mkdir()
    (new / f"{new.name}.mkv").write_bytes(b"x")

    analysed: list[int] = []
    real_analyze = session_mod.analyze_plex

    def spy(items, *args, **kwargs):
        analysed.append(len(items))
        return real_analyze(items, *args, **kwargs)

    monkeypatch.setattr(session_mod, "analyze_plex", spy)
    session.verify([str(mine)])
    mine_count = len([i for i in session.items if i.origin == str(mine)])
    assert max(analysed) <= 2 * mine_count  # the fresh scan, then the shortcut's own items
    assert all(i.group_id for i in session.items if i.origin == str(other) and i.role.value == "video")
