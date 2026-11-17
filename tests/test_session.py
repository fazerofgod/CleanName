"""Tests of the Qt-free Session."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from cleanname.core.models import ItemStatus, Mode
from cleanname.core.rename_rules import ReplaceRule
from cleanname.core.session import Session
from helpers import REALISTIC_TREE, make_tree, realistic_settings, snapshot_tree

BB = "Breaking.Bad.S02.1080p.BluRay.x264-GROUP"
EP3 = f"{BB}/Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.mkv"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    make_tree(tmp_path, REALISTIC_TREE)
    return tmp_path


def _loaded(root: Path, mode: Mode = Mode.CLEAN) -> Session:
    s = Session(realistic_settings(root), mode)
    result = s.scan_paths([root / "downloads"])
    s.add_items(result.items, [root / "downloads"])
    assert s.analyze()
    return s


def _find(s: Session, rel: str):
    return next(i for i in s.items if i.source.name == Path(rel).name)


def test_scan_add_analyze(root: Path) -> None:
    s = _loaded(root)
    assert s.input_paths == [root / "downloads"]
    assert s.items and all(i.proposed_name is not None or i.status is not ItemStatus.PENDING
                           for i in s.items)
    primary = s.primary_items()
    assert all(i.parent_id is None for i in primary) and len(primary) < len(s.items)
    again = s.scan_paths([root / "downloads"])
    assert again.items == [] and again.duplicates  # existing paths are not re-added


def test_counts(root: Path) -> None:
    c = _loaded(root).counts()
    assert c["total"] == sum(c[k] for k in ("ready", "review", "error", "unchanged", "excluded"))
    assert c["ready"] > 0


def test_linked_and_user_name_refreshes_sidecars(root: Path) -> None:
    s = _loaded(root)
    ep = _find(s, EP3)
    sidecars = s.linked(ep)
    assert len(sidecars) == 2
    changed = s.set_user_name(ep.id, "My Episode.mkv")
    assert ep.user_name == "My Episode.mkv"
    assert {c.id for c in changed} >= {ep.id, *(x.id for x in sidecars)}
    assert all(x.proposed_name.startswith("My Episode") for x in sidecars)
    s.set_user_name(ep.id, "   ")
    assert ep.user_name is None


def test_user_name_is_sanitized(root: Path) -> None:
    s = _loaded(root)
    ep = _find(s, EP3)
    s.set_user_name(ep.id, "a/b:c?.mkv")
    assert "/" not in ep.user_name and "?" not in ep.user_name


def test_user_name_survives_reanalysis(root: Path) -> None:
    s = _loaded(root)
    ep = _find(s, EP3)
    s.set_user_name(ep.id, "Keep.mkv")
    assert s.analyze()
    assert _find(s, EP3).user_name == "Keep.mkv"


def test_inclusion_override_survives_and_propagates(root: Path) -> None:
    s = _loaded(root)
    ep = _find(s, EP3)
    s.set_included(ep.id, False)
    assert ep.status is ItemStatus.EXCLUDED
    assert all(not x.included for x in s.linked(ep))
    assert s.analyze()
    assert not ep.included and ep.status is ItemStatus.EXCLUDED
    s.set_included(ep.id, True)
    assert ep.included and ep.status is not ItemStatus.EXCLUDED


def test_excluded_item_not_in_selected_plan(root: Path) -> None:
    s = _loaded(root)
    ep = _find(s, EP3)
    s.set_included(ep.id, False)
    plan = s.build_plan()
    assert all(op.source != ep.source for op in plan.selected_ops())


def test_sidecar_override_only_affects_itself(root: Path) -> None:
    s = _loaded(root)
    ep = _find(s, EP3)
    sub = s.linked(ep)[0]
    s.set_included(sub.id, False)
    assert ep.included and not sub.included
    assert s.analyze()
    assert not sub.included and ep.included


def test_remove_drops_sidecars_without_touching_disk(root: Path) -> None:
    s = _loaded(root)
    before = snapshot_tree(root)
    ep = _find(s, EP3)
    sub_ids = set(ep.linked_ids)
    n = len(s.items)
    s.remove([ep.id])
    assert len(s.items) == n - 1 - len(sub_ids)
    assert all(i.id != ep.id and i.id not in sub_ids for i in s.items)
    assert snapshot_tree(root) == before
    s.clear()
    assert s.items == [] and s.input_paths == []


def test_set_mode_and_rules_do_not_analyze(root: Path) -> None:
    s = _loaded(root)
    ep = _find(s, EP3)
    name = ep.proposed_name
    s.set_mode(Mode.RENAME)
    s.set_rules([ReplaceRule(find="Breaking", replace="Fixed")])
    assert ep.proposed_name == name
    assert s.analyze()
    assert ep.proposed_name.startswith("Fixed")


def test_organize_mode_and_plan_protected_dirs(root: Path) -> None:
    s = _loaded(root, Mode.ORGANIZE)
    plan = s.build_plan()
    assert plan.mode is Mode.ORGANIZE and plan.operations
    protected = {str(p) for p in plan.protected_dirs}
    assert str(root / "downloads") in protected
    assert s.settings.roots.movies in protected and s.settings.roots.tv in protected


def test_analyze_cancelled(root: Path) -> None:
    s = Session(realistic_settings(root), Mode.CLEAN)
    s.add_items(s.scan_paths([root / "downloads"]).items, [root / "downloads"])
    cancel = threading.Event()
    cancel.set()
    assert s.analyze(cancel=cancel) is False


def test_discard_manual_changes(root: Path) -> None:
    s = _loaded(root)
    ep = _find(s, EP3)
    s.set_user_name(ep.id, "Mine.mkv")
    s.set_included(ep.id, False)
    s.discard_manual_changes([ep.id])
    assert ep.user_name is None and not s.inclusion_overrides
    assert s.analyze()
    assert ep.included and ep.status is not ItemStatus.EXCLUDED
