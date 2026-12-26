"""Tests of the execution journal and of undo plans."""

from __future__ import annotations

import hashlib
from pathlib import Path

from cleanname.core.executor import execute
from cleanname.core.history import HistoryStore
from cleanname.core.models import ConflictKind, Mode, OpState
from helpers import REALISTIC_TREE, make_tree, run_pipeline

from test_executor import MATRIX, _fill


def _snapshot(root: Path) -> dict[str, tuple[bool, str]]:
    """Every path with its kind and content hash (mtimes of folders legitimately change)."""
    out: dict[str, tuple[bool, str]] = {}
    for p in sorted(root.rglob("*")):
        digest = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""
        out[str(p.relative_to(root))] = (p.is_dir(), digest)
    return out


def _applied(tmp_path: Path, mode: Mode, remove_dirs: bool = False):
    root = tmp_path / "work"
    make_tree(root, REALISTIC_TREE)
    _fill(root)
    settings, _, _, plan = run_pipeline(root, mode)
    settings.execution.remove_empty_source_dirs = remove_dirs
    store = HistoryStore(tmp_path / "hist")
    snapshot = _snapshot(root)
    report = execute(plan, settings, history=store)
    return root, settings, plan, store, report, snapshot


def test_list_and_load(tmp_path: Path) -> None:
    root, settings, plan, store, report, _ = _applied(tmp_path, Mode.ORGANIZE)
    undo = store.build_undo_plan(report.batch_id, settings)
    undo_report = execute(undo, settings, history=store, kind="undo", undo_of=report.batch_id)
    batches = store.list_batches()
    assert [b.id for b in batches] == [undo_report.batch_id, report.batch_id]  # most recent first
    original = batches[1]
    assert original.kind == "apply" and original.mode == "organize" and original.complete
    assert original.counts["done"] == len(plan.operations) and original.undone
    assert batches[0].kind == "undo" and batches[0].undo_of == report.batch_id
    assert batches[0].path.name.endswith(".jsonl") and batches[0].path.parent == store.root
    record = store.load_batch(report.batch_id)
    assert record.dirs_created and len(record.ops) == len(plan.operations)
    assert HistoryStore(tmp_path / "empty").list_batches() == []


def test_undo_restores_original_tree(tmp_path: Path) -> None:
    root, settings, plan, store, report, snapshot = _applied(tmp_path, Mode.ORGANIZE, remove_dirs=True)
    assert not (root / MATRIX / "Subs").exists()  # source folders were removed by the batch
    assert (root / "library/Movies/The Matrix (1999)").is_dir()

    assert not store.is_undone(report.batch_id)
    undo = store.build_undo_plan(report.batch_id, settings)
    assert not undo.blocking_ops() and len(undo.operations) == len(plan.operations)
    assert undo.dirs_to_create  # vanished source folders
    assert undo.cleanup_dirs == sorted(undo.cleanup_dirs, key=lambda p: -len(p.parts))
    undo_report = execute(undo, settings, history=store, kind="undo", undo_of=report.batch_id)

    assert undo_report.summary()["done"] == len(plan.operations)
    assert _snapshot(root) == snapshot
    assert store.is_undone(report.batch_id)
    undo_record = store.load_batch(undo_report.batch_id)
    assert undo_record.summary.undo_of == report.batch_id and undo_record.summary.kind == "undo"
    assert undo_record.dirs_created  # recreated source folders are journaled
    # source folders are not removed again by an undo, whatever the setting
    assert (root / MATRIX / "Subs").is_dir()


def test_undo_keeps_created_folder_with_foreign_file(tmp_path: Path) -> None:
    root, settings, _, store, report, _ = _applied(tmp_path, Mode.ORGANIZE)
    foreign = root / "library/TV Shows/House of the Dragon/foreign.txt"
    foreign.write_bytes(b"mine")
    undo = store.build_undo_plan(report.batch_id, settings)
    undo_report = execute(undo, settings, history=store, kind="undo", undo_of=report.batch_id)
    house = root / "library/TV Shows/House of the Dragon"
    assert foreign.read_bytes() == b"mine" and house.is_dir()
    assert not (house / "Season 01").exists()  # empty created folder removed
    assert any("not empty" in w and "House of the Dragon" in w for w in undo_report.warnings)
    assert not (root / "library/Movies/The Matrix (1999)").exists()


def test_undo_clean_folder_and_children(tmp_path: Path) -> None:
    root, settings, plan, store, report, snapshot = _applied(tmp_path, Mode.CLEAN)
    assert not (root / MATRIX).exists()
    undo = store.build_undo_plan(report.batch_id, settings)
    assert not undo.blocking_ops()
    execute(undo, settings, history=store, kind="undo", undo_of=report.batch_id)
    assert _snapshot(root) == snapshot


def test_undo_conflict_modified_file(tmp_path: Path) -> None:
    root, settings, plan, store, report, _ = _applied(tmp_path, Mode.ORGANIZE)
    modified = root / "library/Movies/The Matrix (1999)/The Matrix (1999).mkv"
    modified.write_bytes(b"edited by the user, different size")
    undo = store.build_undo_plan(report.batch_id, settings)
    blocked = undo.blocking_ops()
    assert len(blocked) == 1 and blocked[0].source == modified
    (conflict,) = blocked[0].conflicts
    assert conflict.kind is ConflictKind.CHANGED_SINCE_PLAN and conflict.blocking
    execute(undo, settings, history=store, kind="undo", undo_of=report.batch_id)
    assert modified.read_bytes() == b"edited by the user, different size"
    assert blocked[0].state is OpState.SKIPPED
    assert not store.is_undone(report.batch_id)  # partial undo does not count


def test_undo_conflict_missing_target(tmp_path: Path) -> None:
    root, settings, _, store, report, _ = _applied(tmp_path, Mode.ORGANIZE)
    (root / "library/Movies/The Matrix (1999)/The Matrix (1999).nfo").unlink()
    undo = store.build_undo_plan(report.batch_id, settings)
    (op,) = undo.blocking_ops()
    assert op.conflicts[0].kind is ConflictKind.CHANGED_SINCE_PLAN


def test_undo_conflict_original_path_reoccupied(tmp_path: Path) -> None:
    root, settings, _, store, report, _ = _applied(tmp_path, Mode.ORGANIZE)
    occupied = root / "downloads/notes.txt"
    original = root / "downloads/House.of.the.Dragon.S01E01.1080p.WEB-DL.DDP5.1.H.264-GROUP.mkv"
    original.write_bytes(b"newcomer")
    undo = store.build_undo_plan(report.batch_id, settings)
    (op,) = undo.blocking_ops()
    assert op.target == original
    assert any(c.kind is ConflictKind.TARGET_EXISTS and c.blocking for c in op.conflicts)
    execute(undo, settings, history=store, kind="undo", undo_of=report.batch_id)
    assert original.read_bytes() == b"newcomer" and occupied.exists()


def test_truncated_journal_is_still_loaded_and_undoable(tmp_path: Path) -> None:
    root, settings, plan, store, report, snapshot = _applied(tmp_path, Mode.ORGANIZE)
    path = store.load_batch(report.batch_id).summary.path
    lines = path.read_text(encoding="utf-8").splitlines()
    assert '"type": "footer"' in lines[-1]
    path.write_text("\n".join(lines[:-1]) + "\n" + lines[-1][:15], encoding="utf-8")  # cut footer

    record = store.load_batch(report.batch_id)
    assert not record.complete and len(record.ops) == len(plan.operations)
    (summary,) = store.list_batches()
    assert summary.complete is False
    undo = store.build_undo_plan(report.batch_id, settings)
    assert len(undo.operations) == len(plan.operations) and not undo.blocking_ops()
    execute(undo, settings, history=store, kind="undo", undo_of=report.batch_id)
    assert _snapshot(root) == snapshot

    # also tolerate a cut inside the last operation line: that operation is simply unknown
    path.write_text("\n".join(lines[:-2]) + "\n" + lines[-2][:40], encoding="utf-8")
    assert len(store.load_batch(report.batch_id).ops) == len(plan.operations) - 1


def test_unchanged_journals_are_not_parsed_again(tmp_path: Path, monkeypatch) -> None:
    *_, store, report, _ = _applied(tmp_path, Mode.ORGANIZE)
    first = store.load_batch(report.batch_id)
    parsed: list[Path] = []
    read = store._read
    monkeypatch.setattr(store, "_read", lambda p: parsed.append(p) or read(p))
    assert store.load_batch(report.batch_id) == first and not parsed
    with first.summary.path.open("a", encoding="utf-8") as fh:
        fh.write('{"type": "dirs_removed", "dirs": ["/gone"]}\n')
    assert store.load_batch(report.batch_id).dirs_removed[-1] == Path("/gone") and len(parsed) == 1
