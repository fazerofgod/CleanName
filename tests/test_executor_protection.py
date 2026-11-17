"""The executor never removes protected folders, configured roots or system locations."""

from __future__ import annotations

from pathlib import Path

import pytest

from cleanname.core.config import Settings
from cleanname.core.executor import execute, is_protected_dir
from cleanname.core.history import HistoryStore
from cleanname.core.models import Mode, Operation, OperationPlan, OpType
from cleanname.core.planner import protected_dirs_for


def _move_plan(src_dir: Path, dst_dir: Path) -> OperationPlan:
    src = src_dir / "a.txt"
    src.write_text("x")
    dst_dir.mkdir(exist_ok=True)
    plan = OperationPlan(Mode.ORGANIZE)
    plan.operations.append(Operation(src, dst_dir / "a.txt", OpType.MOVE, proposed_name="a.txt"))
    return plan


def _settings(**roots: str) -> Settings:
    s = Settings()
    s.execution.remove_empty_source_dirs = True
    for k, v in roots.items():
        setattr(s.roots, k, v)
    return s


def test_dropped_folder_is_kept_when_emptied(tmp_path: Path) -> None:
    drop = tmp_path / "drop"
    sub = drop / "sub"
    sub.mkdir(parents=True)
    plan = _move_plan(sub, tmp_path / "lib")
    plan.protected_dirs = [drop]
    execute(plan, _settings(movies=str(tmp_path / "lib")), history=HistoryStore(tmp_path / "h"))
    assert not sub.exists()  # unprotected inner folder removed
    assert drop.is_dir()


def test_ancestor_of_protected_dir_is_kept(tmp_path: Path) -> None:
    outer = tmp_path / "outer"
    inner = outer / "inner"
    inner.mkdir(parents=True)
    plan = OperationPlan(Mode.ORGANIZE)
    plan.protected_dirs = [inner]
    assert is_protected_dir(outer, plan, Settings())
    assert is_protected_dir(inner, plan, Settings())
    assert not is_protected_dir(tmp_path / "other", plan, Settings())


def test_source_dir_without_protection_is_removed(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    plan = _move_plan(src, tmp_path / "lib")
    execute(plan, _settings(movies=str(tmp_path / "lib")), history=HistoryStore(tmp_path / "h"))
    assert not src.exists()


@pytest.mark.parametrize("root", ["movies", "tv", "downloads", "staging"])
def test_configured_roots_are_never_removed(tmp_path: Path, root: str) -> None:
    src = tmp_path / "root"
    src.mkdir()
    plan = _move_plan(src, tmp_path / "lib")
    execute(plan, _settings(**{"movies": str(tmp_path / "lib"), root: str(src)}), history=HistoryStore(tmp_path / "h"))
    assert src.is_dir()


def test_cleanup_dirs_respect_protection(tmp_path: Path) -> None:
    keep, drop = tmp_path / "keep", tmp_path / "drop"
    keep.mkdir()
    drop.mkdir()
    plan = OperationPlan(Mode.CLEAN, cleanup_dirs=[keep, drop], protected_dirs=[keep])
    execute(plan, Settings(), history=HistoryStore(tmp_path / "h"))
    assert keep.is_dir() and not drop.exists()


def test_system_locations_protected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    for name in ("Downloads", "Desktop", "Documents"):
        (home / name).mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    plan = OperationPlan(Mode.CLEAN)
    s = Settings()
    for p in (home, home / "Downloads", home / "Desktop", home / "Documents", Path("/"),
              Path("/Volumes/Backup")):
        assert is_protected_dir(p, plan, s), p
    assert not is_protected_dir(home / "Downloads" / "x", plan, s)
    assert not is_protected_dir(Path("/Volumes/Backup/Movies"), plan, s)


def test_protected_dirs_for_includes_inputs_and_roots() -> None:
    s = _settings(movies="/m", tv="/t")
    assert protected_dirs_for([Path("/in")], s) == [Path("/in"), Path("/m"), Path("/t")]
