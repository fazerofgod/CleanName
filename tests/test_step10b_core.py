"""Step 10b core fixes: strict batch ids, honest dry-run markers, protected roots that descend."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from cleanname.cli import main
from cleanname.core.cleanup import detect, execute_cleanup, quarantine_roots, select_candidates
from cleanname.core.config import Settings
from cleanname.core.history import BatchIdError, HistoryStore
from cleanname.core.session import Session

OLD = time.time() - 86400


def make(root: Path, files: dict[str, int]) -> Path:
    for rel, size in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)
        os.utime(p, (OLD, OLD))
    return root


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    return make(tmp_path / "dl", {"R/Movie.mkv": 50, "R/a.url": 5, "R/b.nfo": 5})


# -- A1: batch identifiers ------------------------------------------------------------------------

def _one_batch(tree: Path) -> str:
    s = Settings()
    rep = detect([tree], s)
    execute_cleanup(rep, None, s, HistoryStore())
    assert rep.batch_id
    return rep.batch_id


@pytest.mark.parametrize("bad", ["", "   ", "abc", "12345"])
def test_cli_restore_refuses_empty_or_short(tree: Path, bad: str, capsys: pytest.CaptureFixture[str]) -> None:
    _one_batch(tree)
    assert main(["restore", bad]) == 2
    assert capsys.readouterr().err.strip()
    assert not (tree / "R/a.url").exists()  # nothing was restored


def test_cli_restore_ambiguous_prefix(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = HistoryStore()
    s = Settings()
    ids = []
    for n in range(2):
        t = make(tree.parent / f"d{n}", {"R/a.url": 5})
        rep = detect([t], s)
        execute_cleanup(rep, None, s, store)
        ids.append(rep.batch_id)
    # the ambiguity branch is checked on a fake store (real ids are random)
    class Fake(HistoryStore):
        def list_batches(self):  # noqa: ANN202
            return [type("B", (), {"id": "abcdef0001"})(), type("B", (), {"id": "abcdef0002"})()]
    with pytest.raises(BatchIdError, match="ambiguous"):
        Fake().resolve_batch("abcdef")
    assert store.resolve_batch(ids[0][:8]).id == ids[0]
    assert store.resolve_batch(ids[0]).id == ids[0]


def test_session_restore_validates_ids(tree: Path) -> None:
    batch = _one_batch(tree)
    session, store = Session(Settings()), HistoryStore()
    for bad in ("", "abc"):
        with pytest.raises(BatchIdError):
            session.restore_cleanup_batch(store, bad)
    assert not (tree / "R/a.url").exists()
    session.restore_cleanup_batch(store, batch[:8])
    assert (tree / "R/a.url").exists()
    with pytest.raises(ValueError, match="already restored"):
        session.restore_cleanup_batch(store, batch)


# -- A2: dry-run markers ----------------------------------------------------------------------------

def test_dry_run_markers_follow_selection(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["clean", str(tree)]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert any(ln.startswith("[x] L1") and "a.url" in ln for ln in lines)
    assert any(ln.startswith("[ ] L2") and "b.nfo" in ln for ln in lines)
    assert "would be applied" in out
    assert main(["clean", str(tree), "--level", "all"]) == 0
    assert any(ln.startswith("[x] L2") and "b.nfo" in ln for ln in capsys.readouterr().out.splitlines())
    assert main(["clean", str(tree), "--level", "2"]) == 0
    out = capsys.readouterr().out
    assert any(ln.startswith("[ ] L1") and "a.url" in ln for ln in out.splitlines())


# -- A3: protected roots ------------------------------------------------------------------------------

@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    return h


def test_protected_root_descends_into_releases(home: Path) -> None:
    dl = home / "Downloads"
    make(dl, {
        "loose.url": 5, "loose.nfo": 5, ".DS_Store": 3,                      # directly in the root
        "Film.2020.1080p.BluRay-GRP/Film.mkv": 500, "Film.2020.1080p.BluRay-GRP/a.url": 5,
        "My Holiday/clip.mp4": 500, "My Holiday/b.log": 5,                     # no release traits, has video
        "Stuff/readme.txt": 5, "Stuff/x.url": 5,                               # neither: left alone
    })
    rep = detect([dl], Settings())
    assert not rep.errors
    assert {p.name for p in rep.roots} == {"Film.2020.1080p.BluRay-GRP", "My Holiday"}
    assert {c.name for c in rep.candidates} == {"a.url", "b.log"}
    assert all(c.path.parent != dl for c in rep.all_entries())
    assert str(dl) in rep.root_notes and "protected folder" in rep.root_notes[str(dl)]
    assert not any(c.name.startswith("loose") for c in rep.all_entries())


def test_protected_root_executes_and_keeps_root(home: Path) -> None:
    dl = home / "Downloads"
    make(dl, {"loose.url": 5, "Film.2020.1080p-GRP/F.mkv": 500, "Film.2020.1080p-GRP/a.url": 5})
    s = Settings()
    rep = detect([dl], s)
    execute_cleanup(rep, select_candidates(rep, s), s, HistoryStore())
    assert (dl / "loose.url").exists() and not (dl / "Film.2020.1080p-GRP/a.url").exists()
    assert (dl / "Film.2020.1080p-GRP/.cleanname-quarantine").exists()
    assert not (dl / ".cleanname-quarantine").exists()
    assert quarantine_roots([dl], s) == [dl / "Film.2020.1080p-GRP"]


def test_configured_library_root_descends(tmp_path: Path, home: Path) -> None:
    lib = make(tmp_path / "Movies", {"Film (2020)/F.mkv": 500, "Film (2020)/a.url": 5, "top.url": 5})
    s = Settings()
    s.roots.movies = str(lib)
    rep = detect([lib], s)
    assert [c.name for c in rep.candidates] == ["a.url"]


def test_protected_root_without_release(home: Path) -> None:
    dl = make(home / "Downloads", {"loose.url": 5, "Docs/a.url": 5})
    rep = detect([dl], Settings())
    assert not rep.candidates and not rep.roots and rep.root_notes[str(dl)]


def test_hard_refusals_stay(home: Path, tmp_path: Path) -> None:
    for bad in (Path("/"), Path("/Volumes/X"), Path("/System"), Path("/Users"), home, home.parent):
        for allow in (False, True):
            rep = detect([bad], Settings(), allow_volume_root=allow)
            assert not rep.roots and rep.errors[0].rule == "root-refused", (bad, allow)
