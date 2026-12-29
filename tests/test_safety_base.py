"""Intent journal and crash recovery, inter-process apply lock, ``apply`` / ``undo`` commands."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from helpers import BB, MATRIX, build_plex_tree, file_contents, make_tree, snapshot_tree

from cleanname.cli import main
from cleanname.core import executor
from cleanname.core.config import Settings, app_support_dir
from cleanname.core.executor import execute
from cleanname.core.history import BatchJournal, HistoryStore
from cleanname.core.models import Mode, Operation, OperationPlan, OpType
from cleanname.core.pipeline import hold_review, make_plan


class Crash(BaseException):
    pass


def _plan(*pairs: tuple[Path, Path]) -> OperationPlan:
    plan = OperationPlan(Mode.CLEAN)
    plan.operations = [Operation(source=s, target=t, op_type=OpType.RENAME, proposed_name=t.name)
                       for s, t in pairs]
    return plan


def _names(root: Path) -> set[str]:
    return set(snapshot_tree(root))


def _crash_after_rename(monkeypatch: pytest.MonkeyPatch, plan: OperationPlan, nth: int) -> str:
    """Run ``plan`` and die when journaling operation ``nth``, its rename already done."""
    real, calls = BatchJournal.record_op, []

    def record_op(self, op, **kw):
        calls.append(op)
        if len(calls) == nth:
            raise Crash
        real(self, op, **kw)

    monkeypatch.setattr(BatchJournal, "record_op", record_op)
    with pytest.raises(Crash):
        execute(plan, Settings(), history=HistoryStore())
    monkeypatch.setattr(BatchJournal, "record_op", real)
    return HistoryStore().list_batches()[0].id


@pytest.mark.parametrize("renamed", ["b.txt", "A.txt"])  # plain and case-only
def test_crash_then_undo_restores_the_tree(tmp_path: Path, monkeypatch, renamed: str) -> None:
    root = tmp_path / "media"
    make_tree(root, ["x.txt", "a.txt"])
    before = _names(root)
    batch = _crash_after_rename(
        monkeypatch, _plan((root / "x.txt", root / "y.txt"), (root / "a.txt", root / renamed)), 2)
    assert set(os.listdir(root)) == {"y.txt", renamed}
    store = HistoryStore()
    assert len(store.load_batch(batch).planned) == 2
    undo = store.build_undo_plan(batch, Settings())
    assert any("recovered after an interruption" in w for w in undo.warnings)
    execute(undo, Settings(), history=store, kind="undo", undo_of=batch)
    assert _names(root) == before and store.is_undone(batch)


@pytest.mark.parametrize("renamed", ["b.txt", "A.txt"])
def test_interrupted_before_the_rename_undoes_nothing(tmp_path: Path, monkeypatch, renamed) -> None:
    make_tree(tmp_path, ["a.txt"])
    monkeypatch.setattr(executor.fsops, "move_path", lambda *a, **k: (_ for _ in ()).throw(Crash()))
    with pytest.raises(Crash):
        execute(_plan((tmp_path / "a.txt", tmp_path / renamed)), Settings(), history=HistoryStore())
    store = HistoryStore()
    assert store.build_undo_plan(store.list_batches()[0].id, Settings()).operations == []


def test_both_paths_present_is_only_reported(tmp_path: Path, monkeypatch) -> None:
    make_tree(tmp_path, ["a.txt"])
    batch = _crash_after_rename(monkeypatch, _plan((tmp_path / "a.txt", tmp_path / "b.txt")), 1)
    (tmp_path / "a.txt").write_text("copy still there")
    undo = HistoryStore().build_undo_plan(batch, Settings())
    assert undo.operations == [] and any("both paths" in w for w in undo.warnings)


def test_journal_without_planned_line(tmp_path: Path) -> None:
    make_tree(tmp_path, ["a.txt"])
    store = HistoryStore()
    report = execute(_plan((tmp_path / "a.txt", tmp_path / "b.txt")), Settings(), history=store)
    path = store.load_batch(report.batch_id).summary.path
    lines = [ln for ln in path.read_text().splitlines() if '"type": "planned"' not in ln]
    path.write_text("\n".join(lines[:-1]) + "\n")  # old format, no footer
    record = HistoryStore().load_batch(report.batch_id)
    assert record.planned == [] and len(record.ops) == 1
    assert len(HistoryStore().build_undo_plan(report.batch_id, Settings()).operations) == 1


_HOLDER = """
import fcntl, sys
fh = open(sys.argv[1], "a")
fcntl.flock(fh, fcntl.LOCK_EX)
print("locked", flush=True)
sys.stdin.read()
"""


def test_lock_held_by_another_process(tmp_path: Path, monkeypatch, capsys) -> None:
    make_tree(tmp_path / "m", ["The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv"])
    lock = app_support_dir() / "apply.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(executor, "LOCK_TIMEOUT", 0.3)
    holder = subprocess.Popen([sys.executable, "-c", _HOLDER, str(lock)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "locked"
        before = snapshot_tree(tmp_path / "m")
        source = next((tmp_path / "m").iterdir())
        with pytest.raises(OSError, match="another CleanName is moving files"):
            execute(_plan((source, source.with_name("x.mkv"))), Settings(), history=HistoryStore())
        assert main(["apply", str(tmp_path / "m"), "--mode", "clean", "--yes", "--include-review"]) == 1
        assert "another CleanName" in capsys.readouterr().err
        assert snapshot_tree(tmp_path / "m") == before and HistoryStore().list_batches() == []
    finally:
        holder.communicate()


def test_lock_released_after_success_and_after_error(tmp_path: Path, monkeypatch) -> None:
    make_tree(tmp_path, ["a.txt"])
    monkeypatch.setattr(executor, "LOCK_TIMEOUT", 0.0)
    execute(_plan((tmp_path / "a.txt", tmp_path / "b.txt")), Settings(), history=HistoryStore())
    _crash_after_rename(monkeypatch, _plan((tmp_path / "b.txt", tmp_path / "c.txt")), 1)
    execute(_plan((tmp_path / "c.txt", tmp_path / "d.txt")), Settings(), history=HistoryStore())
    assert (tmp_path / "d.txt").exists()


def test_apply_dry_run_writes_nothing_then_apply_and_undo(tmp_path: Path, capsys) -> None:
    dl = build_plex_tree(tmp_path)
    before = file_contents(dl), _names(dl)
    args = ["apply", str(dl), "--mode", "plex", "--include-review"]
    assert main([*args, "--dry-run"]) == 0
    assert (file_contents(dl), _names(dl)) == before and HistoryStore().list_batches() == []
    assert not (app_support_dir() / "apply.lock").exists()
    capsys.readouterr()
    assert main([*args, "--yes"]) == 0
    out = capsys.readouterr().out
    assert _names(dl) != before[1]
    batch = out.split("cleanname-cli undo ")[1].split()[0]
    assert main(["restore", batch]) == 2 and "not a cleanup batch" in capsys.readouterr().err
    assert main(["undo", batch]) == 0
    assert (file_contents(dl), _names(dl)) == before
    assert main(["undo", batch]) == 2
    undo_id = next(b.id for b in HistoryStore().list_batches() if b.kind == "undo")
    assert main(["undo", undo_id]) == 2


def test_apply_refused_at_the_prompt_and_json_stdout(tmp_path: Path, capsys, monkeypatch) -> None:
    dl = build_plex_tree(tmp_path)
    before = _names(dl)
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("n\n"))
    assert main(["apply", str(dl), "--mode", "plex", "--include-review", "--json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["mode"] == "plex" and "Proceed?" in captured.err
    assert _names(dl) == before


def test_review_is_held_with_its_group_and_folders(tmp_path: Path) -> None:
    from cleanname.core.models import ItemStatus

    dl = build_plex_tree(tmp_path)
    planned = make_plan([dl], Settings(), Mode.PLEX)
    assert any(o.source.is_relative_to(dl / MATRIX) for o in planned.plan.selected_ops())
    video = next(i for i in planned.scan.items if i.source == dl / MATRIX / f"{MATRIX}.mkv")
    video.status = ItemStatus.REVIEW
    held = {i.source for i in hold_review(planned)}
    assert video.source in held and dl / MATRIX / "Subs/English.srt" in held
    selected = planned.plan.selected_ops()
    assert selected and not any(o.source.is_relative_to(dl / MATRIX) for o in selected)
    assert any(o.source.is_relative_to(dl / BB) for o in selected)
    ids = {o.id for o in selected}
    assert all(o.depends_on in ids for o in selected if o.depends_on)
    execute(planned.plan, Settings(), history=HistoryStore())
    assert all(p.exists() for p in held)


def test_cli_import_does_not_load_qt() -> None:
    code = "import sys, cleanname.cli; sys.exit(any(m.startswith('PySide6') for m in sys.modules))"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def test_interrupted_undo_can_be_finished(tmp_path: Path, monkeypatch) -> None:
    make_tree(tmp_path / "d", ["a.mkv", "b.mkv", "c.mkv"])
    before = _names(tmp_path / "d")
    store, settings = HistoryStore(), Settings()
    d = tmp_path / "d"
    batch = execute(_plan(*((d / f"{n}.mkv", d / f"{n}2.mkv") for n in "abc")), settings, history=store).batch_id
    real, calls = BatchJournal.record_op, []

    def crash(self, op, **kwargs):
        calls.append(op)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(self, op, **kwargs)

    monkeypatch.setattr(BatchJournal, "record_op", crash)
    with pytest.raises(KeyboardInterrupt):
        execute(store.build_undo_plan(batch, settings), settings, history=store, kind="undo", undo_of=batch)
    monkeypatch.setattr(BatchJournal, "record_op", real)
    report = execute(store.build_undo_plan(batch, settings), settings, history=store, kind="undo", undo_of=batch)
    assert report.summary()["done"] == 1 and report.summary()["skipped"] == 0
    assert _names(tmp_path / "d") == before
    assert store.is_undone(batch)
