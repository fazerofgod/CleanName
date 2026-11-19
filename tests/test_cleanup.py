"""Tests of the junk-file cleanup core (detection, plan, execution, history, quarantine)."""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

import pytest

from cleanname.core import cleanup as cu
from cleanname.core.cleanup import (
    CleanupError,
    build_cleanup_plan,
    detect,
    empty_quarantine,
    execute_cleanup,
    list_quarantine,
    run_auto_cleanup,
    select_candidates,
)
from cleanname.core.config import Settings, load_settings, save_settings
from cleanname.core.executor import execute
from cleanname.core.history import KIND_UNDO, PERMANENT_DELETE_NOTE, HistoryStore
from cleanname.core.models import ConflictKind, OpType
from cleanname.core.session import Session

OLD = time.time() - 86400
MAIN = 100_000


def make(root: Path, files: dict[str, int | bytes]) -> Path:
    """Create files (relative path -> size or content) with an old mtime; return ``root``."""
    for rel, spec in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(spec if isinstance(spec, bytes) else os.urandom(1) * spec)
        os.utime(p, (OLD, OLD))
    return root


def snap(root: Path) -> dict[str, tuple[bool, str]]:
    out = {}
    for p in sorted(root.rglob("*")):
        digest = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() and not p.is_symlink() else ""
        out[str(p.relative_to(root))] = (p.is_dir(), digest)
    return out


def by_name(report: cu.CleanupReport) -> dict[str, cu.CleanupCandidate]:
    return {c.name: c for c in report.all_entries()}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "dl"


@pytest.fixture
def settings() -> Settings:
    return Settings()


def test_level1_and_level2_with_extension_case(root: Path, settings: Settings) -> None:
    make(root, {"R/Movie.mkv": MAIN, "R/Link.URL": 10, "R/Notes.Nfo": 10, "R/x.SFV": 5, "R/a.LOG": 5,
                "R/.DS_Store": 5, "R/Thumbs.db": 5, "R/legacy.web": 5})
    rep = detect([root], settings)
    got = by_name(rep)
    assert (got["Link.URL"].level, got["Link.URL"].category) == (1, "web_shortcuts")
    assert (got["Notes.Nfo"].level, got["Notes.Nfo"].category) == (2, "text_metadata")
    assert got["x.SFV"].category == "release_checks" and got["a.LOG"].category == "logs"
    assert got[".DS_Store"].level == 1 and got["Thumbs.db"].level == 1  # hidden name bypasses exclusions
    assert (got["legacy.web"].level, got["legacy.web"].category) == (2, "text_metadata")  # never a shortcut
    assert got["Movie.mkv"].status == "protected"
    assert rep.summary()["level1"] == 5 and rep.summary()["level2"] == 2


def test_protected_extensions_kept(root: Path, settings: Settings) -> None:
    names = ["a.srt", "a.ass", "a.sub", "a.idx", "a.rar", "a.r01", "a.zip", "a.7z", "a.001", "a.iso",
             "a.img", "a.flac", "a.ifo", "info.mkv", "readme.rar"]
    make(root, {f"R/{n}": 10 for n in names})
    rep = detect([root], settings)
    assert not rep.candidates
    assert {c.name for c in rep.protected} == set(names)


def test_plex_artwork_protected(root: Path, settings: Settings) -> None:
    make(root, {"R/poster.jpg": 5, "R/Fanart.PNG": 5, "R/season01-poster.jpg": 5, "R/Movie.mkv": MAIN,
                "R/Movie.jpg": 5, "R/random.jpg": 5})
    got = by_name(detect([root], settings))
    for n in ("poster.jpg", "Fanart.PNG", "season01-poster.jpg", "Movie.jpg"):
        assert got[n].status == "protected" and "Plex artwork" in got[n].message
    assert got["random.jpg"].status == "detected"


def test_sample_folder_and_certified_sample(root: Path, settings: Settings) -> None:
    make(root, {"R/Movie.mkv": MAIN, "R/Sample/movie-sample.mkv": 1000, "R/Sample/shot.jpg": 5})
    rep = detect([root], settings)
    got = by_name(rep)
    assert got["Sample"].is_dir and got["Sample"].status == "detected"
    assert (got["movie-sample.mkv"].status, got["movie-sample.mkv"].category) == ("detected", "samples")
    assert got["movie-sample.mkv"].rule == "certified-sample" and got["movie-sample.mkv"].level == 2


def test_uncertified_samples_protected(root: Path, settings: Settings) -> None:
    make(root, {"A/sample.mkv": 1000,                       # no main video
                "B/Movie.mkv": MAIN, "B/Movie.sample.mkv": MAIN // 5,  # >= 10 %
                "C/Sample/x.mkv": 100})                      # Sample folder but no main video
    got = by_name(detect([root], settings))
    for n in ("sample.mkv", "Movie.sample.mkv", "x.mkv"):
        assert got[n].status == "protected" and "not certified" in got[n].message


def test_sample_size_limit_500mib(root: Path, settings: Settings) -> None:
    ok, _ = cu.sample_certification(499 * 1024 * 1024, 10 * 1024**3)
    bad, _ = cu.sample_certification(600 * 1024 * 1024, 10 * 1024**3)
    assert ok and not bad


def test_weak_patterns_need_context(root: Path, settings: Settings) -> None:
    make(root, {"R/readme.txt": 5, "R/info.mkv": MAIN, "R/Visit-Us.dat": 5, "R/website.bin": 5,
                "R/Proof/p1.jpg": 5, "R/info.dat": 5})
    got = by_name(detect([root], settings))
    assert (got["readme.txt"].category, got["readme.txt"].rule.startswith("weak-pattern:readme")) == ("promo_names", True)
    assert got["info.mkv"].status == "protected"
    assert got["Visit-Us.dat"].category == "promo_names"            # strong pattern alone suffices
    assert "website.bin" not in got and "info.dat" not in got      # weak pattern alone never does
    assert got["p1.jpg"].category == "proofs_screens"


def test_category_disabled_respected(root: Path, settings: Settings) -> None:
    settings.cleanup.categories.logs.enabled = False
    make(root, {"R/a.log": 5, "R/b.nfo": 5})
    got = by_name(detect([root], settings))
    assert got["a.log"].status == "ignored" and "disabled" in got["a.log"].message
    assert got["b.nfo"].status == "detected"


def test_dry_run_changes_nothing(root: Path, settings: Settings, tmp_path: Path) -> None:
    make(root, {"R/Movie.mkv": MAIN, "R/a.url": 5, "R/Sample/s.mkv": 100})
    before = (snap(root), {p: os.lstat(root / p).st_mtime_ns for p in snap(root)})
    rep = detect([root], settings)
    plan = build_cleanup_plan(rep, None, settings)
    assert plan.operations
    assert (snap(root), {p: os.lstat(root / p).st_mtime_ns for p in snap(root)}) == before
    assert not (tmp_path / "cleanname_home").exists()


def test_refused_roots(tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    link = tmp_path / "link"
    link.symlink_to(tmp_path)
    for bad in (Path("/"), Path.home(), Path("/Volumes/X"), tmp_path / "missing", link):
        rep = detect([bad], settings)
        assert not rep.roots and rep.errors and rep.errors[0].rule == "root-refused", bad


def test_symlinks_not_followed(root: Path, settings: Settings, tmp_path: Path) -> None:
    outside = make(tmp_path / "outside", {"junk.nfo": 5, "x.url": 5})
    make(root, {"R/a.url": 5})
    (root / "R" / "dirlink").symlink_to(outside, target_is_directory=True)
    (root / "R" / "filelink.url").symlink_to(outside / "x.url")
    rep = detect([root], settings)
    assert [c.name for c in rep.candidates] == ["a.url"]
    assert {c.name for c in rep.ignored} >= {"dirlink", "filelink.url"}


def test_unreadable_folder_reported(root: Path, settings: Settings) -> None:
    make(root, {"R/ok.url": 5, "locked/b.url": 5})
    locked = root / "locked"
    locked.chmod(0)
    try:
        rep = detect([root], settings)
    finally:
        locked.chmod(0o755)
    assert any(e.name == "locked" for e in rep.errors)
    assert any(c.name == "ok.url" for c in rep.candidates)


def test_partial_marker_skips_folder(root: Path, settings: Settings) -> None:
    make(root, {"busy/a.url": 5, "busy/movie.mkv.part": 5, "busy/Sample/b.nfo": 5, "ok/a.url": 5})
    rep = detect([root], settings)
    assert [c.path.parent.name for c in rep.candidates] == ["ok"]
    assert any(c.name == "busy" and "busy" in c.message for c in rep.ignored)


def test_recent_file_ignored_with_warning(root: Path, settings: Settings) -> None:
    make(root, {"R/old.url": 5})
    fresh = root / "R" / "fresh.url"
    fresh.write_bytes(b"x")
    rep = detect([root], settings)
    assert [c.name for c in rep.candidates] == ["old.url"]
    assert any("recent" in c.message for c in rep.ignored) and rep.warnings


def test_quarantine_and_restore_identical(root: Path, settings: Settings, tmp_path: Path) -> None:
    make(root, {"R/Movie.mkv": MAIN, "R/a.url": 5, "R/b.nfo": 7, "R/Sample/s.mkv": 100,
                "R/Sample/p.jpg": 4, "R/.DS_Store": 3})
    before = snap(root)
    store = HistoryStore(tmp_path / "hist")
    rep = detect([root], settings)
    chosen = select_candidates(rep, settings, levels=(1, 2))
    result = execute_cleanup(rep, chosen, settings, store)
    assert result is not None and rep.batch_id
    s = rep.summary()
    assert s["quarantined"] == 5 and s["errors"] == 0 and s["reclaimed_bytes"] == 0
    assert not (root / "R/Sample").exists()                       # emptied -> removed
    assert (root / "R/Movie.mkv").exists()
    qdir = root / ".cleanname-quarantine"
    assert len(list(qdir.iterdir())) == 1 and (list(qdir.iterdir())[0] / "R/Sample/s.mkv").exists()
    batch = store.load_batch(rep.batch_id)
    assert batch.summary.kind == "cleanup"
    meta = batch.ops[0].meta
    assert {"level", "category", "rule", "date"} <= set(meta)
    undo = store.build_undo_plan(rep.batch_id, settings)
    out = execute(undo, settings, history=store, kind=KIND_UNDO, undo_of=rep.batch_id)
    assert out.summary()["failed"] == 0 and out.summary()["skipped"] == 0
    assert snap(root) == before                                   # quarantine dirs removed too
    assert store.is_undone(rep.batch_id)


def test_sample_folder_kept_when_not_empty(root: Path, settings: Settings, tmp_path: Path) -> None:
    make(root, {"R/Movie.mkv": MAIN, "R/Sample/s.mkv": 100, "R/Sample/keep.xyz": 5})
    rep = detect([root], settings)
    execute_cleanup(rep, select_candidates(rep, settings, levels=(2,)), settings, HistoryStore(tmp_path / "h"))
    assert (root / "R/Sample/keep.xyz").exists() and not (root / "R/Sample/s.mkv").exists()
    assert by_name(rep)["Sample"].status == "protected"


def test_level1_never_removes_folder(root: Path, settings: Settings, tmp_path: Path) -> None:
    make(root, {"R/Sample/only.log": 5})
    rep = detect([root], settings)
    execute_cleanup(rep, select_candidates(rep, settings, levels=(1,)), settings, HistoryStore(tmp_path / "h"))
    assert (root / "R/Sample").is_dir()


def test_restore_collision_blocked(root: Path, settings: Settings, tmp_path: Path) -> None:
    make(root, {"R/a.url": 5, "R/b.url": 5})
    store = HistoryStore(tmp_path / "h")
    rep = detect([root], settings)
    execute_cleanup(rep, None, settings, store)
    (root / "R/a.url").write_text("new")
    undo = store.build_undo_plan(rep.batch_id, settings)
    blocked = [o for o in undo.operations if o.is_blocked]
    assert len(blocked) == 1 and blocked[0].conflicts[0].kind is ConflictKind.TARGET_EXISTS
    out = execute(undo, settings, history=store, kind=KIND_UNDO, undo_of=rep.batch_id)
    assert out.summary()["done"] == 1 and out.summary()["skipped"] == 1
    assert (root / "R/a.url").read_text() == "new"
    assert not store.is_undone(rep.batch_id)


def test_two_cleanups_two_batches(root: Path, settings: Settings, tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "h")
    make(root, {"R/a.url": 5})
    r1 = detect([root], settings)
    execute_cleanup(r1, None, settings, store)
    make(root, {"R/a.url": 5})  # same relative path again
    r2 = detect([root], settings)
    execute_cleanup(r2, None, settings, store)
    assert r1.batch_id != r2.batch_id
    assert r1.summary()["errors"] == 0 and r2.summary()["errors"] == 0
    assert len(list((root / ".cleanname-quarantine").iterdir())) == 2
    assert not detect([root], settings).candidates or all(
        ".cleanname-quarantine" not in str(c.path) for c in detect([root], settings).candidates)


def test_delete_is_irreversible(root: Path, settings: Settings, tmp_path: Path) -> None:
    make(root, {"R/a.url": 5, "R/b.nfo": 5})
    store = HistoryStore(tmp_path / "h")
    rep = detect([root], settings)
    plan = build_cleanup_plan(rep, select_candidates(rep, settings), settings, action="delete")
    assert plan.operations[0].op_type is OpType.DELETE
    execute_cleanup(rep, select_candidates(rep, settings), settings, store, action="delete")
    c = by_name(rep)["a.url"]
    assert c.status == "deleted" and PERMANENT_DELETE_NOTE in c.message
    assert not (root / "R/a.url").exists() and (root / "R/b.nfo").exists()
    assert not (root / ".cleanname-quarantine").exists()
    assert rep.summary()["reclaimed_bytes"] == 5
    undo = store.build_undo_plan(rep.batch_id, settings)
    assert not undo.operations
    assert any("permanently deleted — cannot be restored" in w for w in undo.warnings)


def test_delete_refuses_folder(root: Path, settings: Settings, tmp_path: Path) -> None:
    make(root, {"R/a.url": 5})
    victim = root / "R" / "dir"
    victim.mkdir()
    rep = detect([root], settings)
    plan = build_cleanup_plan(rep, None, settings, action="delete")
    plan.operations[0].source = plan.operations[0].target = victim
    out = execute(plan, settings, history=HistoryStore(tmp_path / "h"), kind="cleanup")
    assert out.summary()["failed"] + out.summary()["skipped"] == 1 and victim.is_dir()


def test_invalid_action(root: Path, settings: Settings) -> None:
    with pytest.raises(CleanupError):
        build_cleanup_plan(detect([root], settings), None, settings, action="shred")


def test_auto_mode_levels(root: Path, settings: Settings, tmp_path: Path) -> None:
    make(root, {"R/a.url": 5, "R/b.nfo": 5, "R/Movie.mkv": MAIN})
    store = HistoryStore(tmp_path / "h")
    with pytest.raises(CleanupError):
        run_auto_cleanup([root], settings, store)            # mode is dry_run
    settings.cleanup.mode = "auto"
    rep, res = run_auto_cleanup([root], settings, store)
    assert res is not None
    assert (root / "R/b.nfo").exists() and not (root / "R/a.url").exists()   # level 2 untouched
    assert rep.summary()["quarantined"] == 1
    # level 2 only when its own `auto` is explicitly enabled
    settings.cleanup.categories.text_metadata.auto = True
    rep, _ = run_auto_cleanup([root], settings, store)
    assert not (root / "R/b.nfo").exists() and (root / "R/Movie.mkv").exists()


def test_auto_skips_disabled_category(root: Path, settings: Settings, tmp_path: Path) -> None:
    make(root, {"R/a.url": 5})
    settings.cleanup.mode = "auto"
    settings.cleanup.categories.web_shortcuts.enabled = False
    _, res = run_auto_cleanup([root], settings, HistoryStore(tmp_path / "h"))
    assert res is None and (root / "R/a.url").exists()


def test_empty_quarantine(root: Path, settings: Settings, tmp_path: Path) -> None:
    make(root, {"R/a.url": 5, "R/b.nfo": 7})
    store = HistoryStore(tmp_path / "h")
    rep = detect([root], settings)
    execute_cleanup(rep, None, settings, store)
    listing = list_quarantine(root, settings)
    assert len(listing.files) == 2 and listing.total_size == 12
    listing2, res = empty_quarantine(root, settings, store)
    assert res is not None and res.summary()["done"] == 2
    assert not (root / ".cleanname-quarantine").exists() and root.is_dir()
    batch = store.load_batch(res.batch_id)
    assert batch.summary.kind == "empty_quarantine" and all(o.op_type == "delete" for o in batch.ops)
    assert empty_quarantine(root, settings, store)[1] is None


def test_session_methods(root: Path, tmp_path: Path) -> None:
    make(root, {"R/a.url": 5})
    session = Session(Settings())
    session.input_paths = [root]
    rep = session.cleanup_detect()
    assert [c.name for c in rep.candidates] == ["a.url"]
    store = HistoryStore(tmp_path / "h")
    assert session.cleanup_execute(rep, None, "quarantine", store) is not None
    listing, res = session.empty_quarantine(root, store)
    assert res is not None and len(listing.files) == 1


def test_settings_persisted(tmp_path: Path) -> None:
    s = Settings()
    s.cleanup.mode = "auto"
    s.cleanup.categories.text_metadata.auto = True
    path = tmp_path / "s.json"
    save_settings(s, path)
    back = load_settings(path)
    assert back.cleanup.mode == "auto" and back.cleanup.categories.text_metadata.auto
    assert back.cleanup.categories.logs.auto and not back.cleanup.categories.images.auto
    assert back.cleanup.quarantine_dir_name == ".cleanname-quarantine" and back.cleanup.recent_seconds == 120
    defaults = Settings().cleanup
    assert defaults.mode == "dry_run" and defaults.action == "quarantine"
    assert all(getattr(defaults.categories, n).enabled for n in cu.rules.CATEGORIES)


def test_quarantine_and_partial_dirs_ignored(root: Path, settings: Settings) -> None:
    make(root, {".cleanname-quarantine/x/a.url": 5, ".cleanname-partial-ab-z.url": 5, "R/b.url": 5})
    assert [c.name for c in detect([root], settings).candidates] == ["b.url"]


def test_depth_limit(root: Path, settings: Settings) -> None:
    settings.cleanup.max_depth = 3
    settings.scan.max_depth = 20  # independent of the main scan depth
    make(root, {"a/b/ok.url": 5, "a/b/c/deep.url": 5})
    assert [c.name for c in detect([root], settings).candidates] == ["ok.url"]


def test_depth_unlimited_by_default(root: Path, settings: Settings) -> None:
    assert settings.cleanup.max_depth == 0 and settings.cleanup.max_entries == 200_000
    settings.scan.max_depth = 1
    make(root, {"a/b/c/d/e/f/g/h/deep.url": 5})  # 8 levels below the root
    rep = detect([root], settings)
    assert [c.name for c in rep.candidates] == ["deep.url"] and not rep.partial


def test_max_entries_gives_partial_report(root: Path, settings: Settings) -> None:
    settings.cleanup.max_entries = 5
    make(root, {f"R/f{i}.url": 5 for i in range(20)})
    rep = detect([root], settings)
    assert rep.partial and "safety limit" in rep.partial_reason and rep.to_dict()["partial"]
    assert len(rep.candidates) < 20
    with pytest.raises(CleanupError, match="partial"):
        build_cleanup_plan(rep, None, settings)
    rep.partial_confirmed = True
    assert build_cleanup_plan(rep, None, settings).operations
    settings.cleanup.max_entries = 0  # no cap
    assert not detect([root], settings).partial


@pytest.fixture
def fake_volume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A tmp folder standing for ``/Volumes/X`` (the real /Volumes is never touched)."""
    vol = tmp_path / "Films"
    vol.mkdir()
    real = os.path.realpath(vol)
    monkeypatch.setattr(cu, "_is_volume_root", lambda r: r == real)
    return vol


def test_volume_root_refused_then_accepted(fake_volume: Path, settings: Settings) -> None:
    make(fake_volume, {"top.url": 5, "A/B/C/D/deep.url": 5, "A/Movie.mkv": 500_000})
    res = cu.resolve_root(fake_volume, settings)
    assert res.refusal and "volume root" in res.refusal and not res.roots
    rep = detect([fake_volume], settings)
    assert not rep.roots and rep.errors[0].rule == "root-refused"
    ok = cu.resolve_root(fake_volume, settings, allow_volume_root=True)
    assert not ok.refusal and ok.roots == [fake_volume] and ok.note == "whole volume — confirmed"
    rep = detect([fake_volume], settings, allow_volume_root=True)
    assert rep.roots == [fake_volume] and rep.root_notes[str(fake_volume)] == "whole volume — confirmed"
    assert {c.name for c in rep.candidates} == {"top.url", "deep.url"}  # root files too
    assert any(c.name == "Movie.mkv" for c in rep.protected)  # file protections stay


def test_volume_root_quarantine_restore_and_root_kept(fake_volume: Path, settings: Settings,
                                                     tmp_path: Path) -> None:
    make(fake_volume, {"top.url": 5, "A/Sample/s.mkv": 100, "A/Sample/p.png": 4, "A/Movie.mkv": 500_000})
    before = snap(fake_volume)
    store = HistoryStore(tmp_path / "h")
    rep = detect([fake_volume], settings, allow_volume_root=True)
    execute_cleanup(rep, None, settings, store)
    assert not (fake_volume / "top.url").exists() and (fake_volume / ".cleanname-quarantine").is_dir()
    assert fake_volume.is_dir() and (fake_volume / "A/Movie.mkv").exists()
    assert cu.quarantine_roots([fake_volume], settings) == []
    assert cu.quarantine_roots([fake_volume], settings, allow_volume_root=True) == [fake_volume]
    assert len(list_quarantine(fake_volume, settings).files) >= 1
    undo = store.build_undo_plan(rep.batch_id, settings)
    execute(undo, settings, history=store, kind=KIND_UNDO, undo_of=rep.batch_id)
    assert snap(fake_volume) == before


def test_volume_root_never_removed_when_emptied(fake_volume: Path, settings: Settings, tmp_path: Path) -> None:
    make(fake_volume, {"only.url": 5})
    store = HistoryStore(tmp_path / "h")
    settings.cleanup.action = "delete"
    rep = detect([fake_volume], settings, allow_volume_root=True)
    execute_cleanup(rep, None, settings, store)
    assert fake_volume.is_dir() and not (fake_volume / "only.url").exists()
    empty_quarantine(fake_volume, settings, store)
    assert fake_volume.is_dir()


def test_protected_root_whole_only_when_allowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    dl = make(tmp_path / "home" / "Downloads", {"loose.url": 5, "R/a.url": 5})
    s = Settings()
    assert cu.resolve_root(dl, s).container
    res = cu.resolve_root(dl, s, allow_volume_root=True)
    assert res.roots == [dl] and not res.container and not res.refusal
    assert {c.name for c in detect([dl], s, allow_volume_root=True).candidates} == {"loose.url", "a.url"}
    assert cu.whole_root_kind(dl, s) == "protected"


def test_always_refused_even_when_allowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    s = Settings()
    for bad in (Path("/"), Path("/Users"), Path("/System"), Path("/Library"), Path("/usr"), Path("/etc"),
                Path("/Volumes"), home, home.parent, Path("/System/Library")):
        for allow in (False, True):
            res = cu.resolve_root(bad, s, allow_volume_root=allow)
            assert res.refusal.startswith("refused") and not res.roots, (bad, allow)
            assert cu.whole_root_kind(bad, s) == ""


def test_auto_cleanup_refuses_volume_root(fake_volume: Path, settings: Settings, tmp_path: Path) -> None:
    make(fake_volume, {"top.url": 5})
    settings.cleanup.mode = "auto"
    rep, result = run_auto_cleanup([fake_volume], settings, HistoryStore(tmp_path / "h"))
    assert not rep.roots and result is None and (fake_volume / "top.url").exists()


def test_restore_in_any_order_leaves_no_quarantine(root: Path, settings: Settings, tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "h")
    ids = []
    for name in ("a.url", "b.url"):
        make(root, {f"R/{name}": 5})
        rep = detect([root], settings)
        execute_cleanup(rep, None, settings, store)
        ids.append(rep.batch_id)
    for batch_id in ids:  # oldest first: the batch that created the quarantine folder goes first
        undo = store.build_undo_plan(batch_id, settings)
        execute(undo, settings, history=store, kind=KIND_UNDO, undo_of=batch_id)
    assert not (root / ".cleanname-quarantine").exists()
