"""Tests of preflight and execute: safety invariants, failures, cancellation, journaling."""

from __future__ import annotations

import errno
import os
import threading
from pathlib import Path

import pytest

from cleanname.core import fsops
from cleanname.core.config import Settings
from cleanname.core.executor import CANCELLED, PARENT_FAILED, ExecutionReport, execute, preflight
from cleanname.core.history import HistoryStore
from cleanname.core.models import Mode, Operation, OperationPlan, OpState, OpType
from helpers import REALISTIC_TREE, make_tree, run_pipeline

BB = "downloads/Breaking.Bad.S02.1080p.BluRay.x264-GROUP"
MATRIX = "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP"


def _fill(root: Path) -> dict[str, bytes]:
    """Give every file distinct content; return relpath -> bytes."""
    out: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            data = f"content of {path.relative_to(root)}".encode() * 3
            path.write_bytes(data)
            out[str(path.relative_to(root))] = data
    return out


def _files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _tree(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*")}


def _setup(tmp_path: Path, mode: Mode, **settings_kw: object):
    root = tmp_path / "work"
    make_tree(root, REALISTIC_TREE)
    before = _fill(root)
    settings, items, ctx, plan = run_pipeline(root, mode)
    for key, value in settings_kw.items():
        setattr(settings.execution, key, value)
    return root, before, settings, plan, HistoryStore(tmp_path / "hist")


def _op(plan: OperationPlan, root: Path, rel_source: str) -> Operation:
    return next(o for o in plan.operations if o.source == root / rel_source)


def _states(report: ExecutionReport) -> dict[str, OpState]:
    return {r.op_id: r.state for r in report.results}


def test_organize_end_to_end(tmp_path: Path) -> None:
    root, before, settings, plan, store = _setup(tmp_path, Mode.ORGANIZE)
    tree_before = _tree(root)
    sources = {o.id: o.source for o in plan.operations}
    targets = {o.id: o.target for o in plan.operations}
    report = execute(plan, settings, history=store)

    assert report.summary()["done"] == len(plan.operations) and not report.cancelled
    assert all(o.state is OpState.DONE for o in plan.operations)
    after = _files(root)
    for op_id, src in sources.items():
        assert not src.exists()
        assert targets[op_id].read_bytes() == before[str(src.relative_to(root))]
    assert (root / "library/Movies/The Matrix (1999)/The Matrix (1999).en.srt").exists()
    assert (root / "library/Movies/The Matrix (1999)/The Matrix (1999).nfo").exists()
    assert set(report.created_dirs) == set(plan.dirs_to_create) and report.created_dirs
    # nothing written outside the planned targets and their folders
    new_paths = _tree(root) - tree_before
    allowed = {str(t.relative_to(root)) for t in targets.values()} | {
        str(d.relative_to(root)) for d in report.created_dirs}
    assert new_paths == allowed
    # untouched files keep their content
    assert after["downloads/notes.txt"] == before["downloads/notes.txt"]
    # journal
    (summary,) = store.list_batches()
    record = store.load_batch(summary.id)
    assert summary.complete and record.complete and len(record.ops) == len(plan.operations)
    assert all(r.state == "done" and r.signature for r in record.ops)
    assert report.batch_id == summary.id and summary.path.exists()


def test_target_created_after_planning_is_skipped_by_preflight(tmp_path: Path) -> None:
    root, before, settings, plan, store = _setup(tmp_path, Mode.ORGANIZE)
    op = _op(plan, root, f"{MATRIX}/{MATRIX.split('/')[1]}.mkv")
    op.target.parent.mkdir(parents=True)
    op.target.write_bytes(b"precious")
    report = execute(plan, settings, history=store)
    assert op.state is OpState.SKIPPED and op.target.read_bytes() == b"precious"
    assert op.source.read_bytes() == before[str(op.source.relative_to(root))]
    assert "already exists" in next(r.message for r in report.results if r.op_id == op.id)


def test_target_appearing_during_execution_fails_without_overwrite(tmp_path: Path) -> None:
    root, before, settings, plan, store = _setup(tmp_path, Mode.ORGANIZE)
    first, late = plan.operations[0], _op(plan, root, "downloads/" + REALISTIC_TREE[9].split("/")[1])

    def sabotage(pos: int, _total: int, op: Operation) -> None:
        if op is first:
            late.target.parent.mkdir(parents=True, exist_ok=True)
            late.target.write_bytes(b"precious")

    report = execute(plan, settings, history=store, progress=sabotage)
    assert late.state is OpState.FAILED and late.target.read_bytes() == b"precious"
    assert late.source.exists()
    assert first.state is OpState.DONE
    assert any(r.state is OpState.FAILED and "exists" in r.message for r in report.results)
    record = store.load_batch(report.batch_id)
    assert {r.op_id for r in record.ops} == {r.op_id for r in report.results}


def test_source_removed_after_planning(tmp_path: Path) -> None:
    root, before, settings, plan, store = _setup(tmp_path, Mode.ORGANIZE)
    victim = _op(plan, root, "downloads/" + REALISTIC_TREE[9].split("/")[1])
    victim.source.unlink()
    report = execute(plan, settings, history=store)
    assert victim.state is OpState.SKIPPED and not victim.target.exists()
    assert any("no longer exists" in r.message for r in report.results if r.op_id == victim.id)

    # same thing, but the source vanishes while the batch is running: FAILED
    root2 = tmp_path / "w2"
    make_tree(root2, REALISTIC_TREE)
    _fill(root2)
    settings2, _, _, plan2 = run_pipeline(root2, Mode.ORGANIZE)
    first2 = plan2.operations[0]
    victim2 = _op(plan2, root2, "downloads/" + REALISTIC_TREE[9].split("/")[1])

    def vanish(_pos: int, _total: int, op: Operation) -> None:
        if op is first2:
            victim2.source.unlink()

    execute(plan2, settings2, history=store, progress=vanish)
    assert victim2.state is OpState.FAILED and first2.state is OpState.DONE


def test_sidecar_skipped_when_video_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, before, settings, plan, store = _setup(tmp_path, Mode.ORGANIZE)
    video = _op(plan, root, f"{BB}/Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.mkv")
    real = fsops.move_path

    def flaky(src: Path, dst: Path, **kw: object) -> str:
        if src == video.source:
            raise OSError(errno.EIO, "disk error")
        return real(src, dst, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(fsops, "move_path", flaky)
    report = execute(plan, settings, history=store)
    sidecars = [o for o in plan.operations if o.depends_on == video.id]
    assert video.state is OpState.FAILED and len(sidecars) == 2
    for sc in sidecars:
        assert sc.state is OpState.SKIPPED and sc.source.exists() and not sc.target.exists()
        assert next(r.message for r in report.results if r.op_id == sc.id) == PARENT_FAILED
    assert video.source.exists()
    other = _op(plan, root, f"{BB}/Breaking.Bad.S02E04.1080p.BluRay.x264-GROUP.mkv")
    assert other.state is OpState.DONE


def test_permission_error_fails_one_op_and_others_continue(tmp_path: Path) -> None:
    root, before, settings, plan, store = _setup(tmp_path, Mode.ORGANIZE)
    bb_dir = root / BB
    first = plan.operations[0]
    assert first.source.parent == bb_dir

    def lock(_pos: int, _total: int, op: Operation) -> None:
        if op is first:
            bb_dir.chmod(0o500)

    try:
        execute(plan, settings, history=store, progress=lock)
    finally:
        bb_dir.chmod(0o700)
    e04 = _op(plan, root, f"{BB}/Breaking.Bad.S02E04.1080p.BluRay.x264-GROUP.mkv")
    assert first.state is OpState.DONE
    assert e04.state is OpState.FAILED and e04.source.exists() and not e04.target.exists()
    assert _op(plan, root, f"{MATRIX}/{MATRIX.split('/')[1]}.mkv").state is OpState.DONE


def test_permission_blocked_in_preflight_is_skipped(tmp_path: Path) -> None:
    root, before, settings, plan, store = _setup(tmp_path, Mode.ORGANIZE)
    bb_dir = root / BB
    bb_dir.chmod(0o500)
    try:
        report = preflight(plan, settings)
        execute(plan, settings, history=store)
    finally:
        bb_dir.chmod(0o700)
    assert report.blocking
    e04 = _op(plan, root, f"{BB}/Breaking.Bad.S02E04.1080p.BluRay.x264-GROUP.mkv")
    assert e04.state is OpState.SKIPPED and e04.source.exists()


def test_cross_volume_copy_is_verified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, before, settings, plan, store = _setup(tmp_path, Mode.ORGANIZE)
    real = fsops._renamex

    def exdev_unless_partial(src: bytes, dst: bytes, flags: int) -> None:
        if fsops.PARTIAL_PREFIX.encode() in src:
            real(src, dst, flags)
        else:
            raise OSError(errno.EXDEV, "cross-device")

    monkeypatch.setattr(fsops, "_renamex", exdev_unless_partial)
    report = execute(plan, settings, history=store)
    assert all(r.method == "copy" and r.state is OpState.DONE for r in report.results)
    for op in plan.operations:
        assert op.target.read_bytes() == before[str(op.source.relative_to(root))]
        assert not op.source.exists()
    assert not [p for p in root.rglob("*") if p.name.startswith(fsops.PARTIAL_PREFIX)]
    assert {r.method for r in store.load_batch(report.batch_id).ops} == {"copy"}


def test_failed_copy_keeps_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, before, settings, plan, store = _setup(tmp_path, Mode.ORGANIZE)

    def exdev(*_a: object) -> None:
        raise OSError(errno.EXDEV, "cross-device")

    def broken_copy(*_a: object, **_k: object) -> None:
        raise OSError(errno.EIO, "verification failed")

    monkeypatch.setattr(fsops, "_renamex", exdev)
    monkeypatch.setattr(fsops, "copy_verify_move", broken_copy)
    report = execute(plan, settings, history=store)
    assert all(r.state in (OpState.FAILED, OpState.SKIPPED) for r in report.results)
    assert _files(root) == before


def test_cancel_skips_remaining_operations(tmp_path: Path) -> None:
    root, before, settings, plan, store = _setup(tmp_path, Mode.ORGANIZE)
    cancel = threading.Event()

    def stop_after_two(pos: int, _total: int, _op: Operation) -> None:
        if pos == 2:
            cancel.set()

    report = execute(plan, settings, history=store, progress=stop_after_two, cancel=cancel)
    states = [o.state for o in plan.operations]
    assert states[:2] == [OpState.DONE, OpState.DONE]
    assert all(s is OpState.SKIPPED for s in states[2:]) and report.cancelled
    assert all(r.message == CANCELLED for r in report.results[2:])
    for op in plan.operations[2:]:
        assert op.source.exists() and not op.target.exists()
    (summary,) = store.list_batches()
    assert summary.complete and store.load_batch(summary.id).footer["cancelled"] is True  # type: ignore[index]


def test_remove_empty_source_dirs_enabled_and_disabled(tmp_path: Path) -> None:
    root, _, settings, plan, store = _setup(tmp_path, Mode.ORGANIZE, remove_empty_source_dirs=True)
    report = execute(plan, settings, history=store)
    assert not (root / BB).exists() and not (root / MATRIX / "Subs").exists()
    assert not (root / MATRIX / "Featurettes").exists()
    assert (root / MATRIX / "Sample").is_dir()  # still holds a file
    assert (root / "downloads/notes.txt").exists()
    assert root / BB in report.removed_dirs
    assert set(store.load_batch(report.batch_id).dirs_removed) == set(report.removed_dirs)

    tmp2 = tmp_path / "second"
    tmp2.mkdir()
    root2, _, settings2, plan2, store2 = _setup(tmp2, Mode.ORGANIZE, remove_empty_source_dirs=False)
    execute(plan2, settings2, history=store2)
    assert (root2 / BB).is_dir() and (root2 / MATRIX / "Subs").is_dir()


def test_clean_folder_and_children(tmp_path: Path) -> None:
    root, before, settings, plan, store = _setup(tmp_path, Mode.CLEAN)
    execute(plan, settings, history=store)
    after = _files(root)
    bb = "downloads/Breaking Bad - Season 02"
    assert after[f"{bb}/Breaking Bad - S02E03.mkv"] == before[f"{BB}/Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.mkv"]
    assert f"{bb}/Breaking Bad - S02E03.en.srt" in after and f"{bb}/Breaking Bad - S02E04.mkv" in after
    mx = "downloads/The Matrix (1999)"
    assert f"{mx}/The Matrix (1999).mkv" in after and f"{mx}/Subs/English.srt" in after
    assert not (root / BB).exists() and not (root / MATRIX).exists()
    assert "downloads/House of the Dragon - S01E01.mkv" in after
    # unselected (review) item untouched
    assert "downloads/[SubsPlease] Frieren - 01 (1080p) [ABCD1234].mkv" in after


def test_case_only_rename(tmp_path: Path) -> None:
    src = tmp_path / "movie.txt"
    src.write_bytes(b"M")
    plan = OperationPlan(Mode.RENAME)
    plan.operations.append(Operation(src, tmp_path / "Movie.txt", OpType.RENAME, proposed_name="Movie.txt"))
    store = HistoryStore(tmp_path / "hist")
    report = execute(plan, Settings(), history=store)
    assert report.results[0].state is OpState.DONE, report.results[0].message
    assert "Movie.txt" in os.listdir(tmp_path) and "movie.txt" not in os.listdir(tmp_path)
    assert (tmp_path / "Movie.txt").read_bytes() == b"M"


def test_journal_failure_aborts_before_any_change(tmp_path: Path) -> None:
    root, before, settings, plan, _ = _setup(tmp_path, Mode.ORGANIZE)
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x")
    tree = _tree(root)
    with pytest.raises(OSError):
        execute(plan, settings, history=HistoryStore(blocker / "hist"))
    assert _tree(root) == tree and _files(root) == before


def test_unselected_operations_are_ignored(tmp_path: Path) -> None:
    root, before, settings, plan, store = _setup(tmp_path, Mode.ORGANIZE)
    off = plan.operations[-1]
    off.selected = False
    report = execute(plan, settings, history=store)
    assert off.source.exists() and not off.target.exists()
    assert off.id not in {r.op_id for r in report.results}
    assert off.state is not OpState.DONE


def test_preflight_flags_missing_free_space_and_volumes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from cleanname.core import executor

    root, before, settings, plan, store = _setup(tmp_path, Mode.ORGANIZE)
    clean = preflight(plan, settings)
    assert clean.blocking == [] and clean.warnings == []

    monkeypatch.setattr(executor, "_device", lambda _p: -1)
    warned = preflight(plan, settings)
    assert warned.warnings and "across volumes" in warned.warnings[0]

    import collections

    usage = collections.namedtuple("usage", "total used free")
    monkeypatch.setattr(executor.shutil, "disk_usage", lambda _p: usage(1, 1, 0))
    blocked = preflight(plan, settings)
    assert blocked.blocking and "free space" in blocked.blocking[0][1]
    report = execute(plan, settings, history=store)
    assert all(r.state is OpState.SKIPPED for r in report.results)
    assert _files(root) == before
