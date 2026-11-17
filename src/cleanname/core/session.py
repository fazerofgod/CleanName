"""Pure working state of a CleanName session (no Qt): items, mode, overrides, plan."""

from __future__ import annotations

import threading
import unicodedata
from collections.abc import Callable, Iterable
from pathlib import Path

from cleanname.core.analysis import AnalysisContext, analyze_items, make_context, refresh_item_proposal
from cleanname.core.config import Settings
from cleanname.core.models import ItemStatus, MediaItem, Mode, OperationPlan
from cleanname.core.normalize import sanitize_component
from cleanname.core.planner import build_plan, protected_dirs_for
from cleanname.core.rename_rules import Rule
from cleanname.core.scanner import ScanResult, scan

_TOGGLEABLE = (ItemStatus.READY, ItemStatus.REVIEW)


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


class Session:
    """Items being worked on, with manual overrides that survive re-analysis."""

    def __init__(self, settings: Settings, mode: Mode, rename_rules: list[Rule] | None = None) -> None:
        self.settings = settings
        self.mode = mode
        self.rename_rules: list[Rule] = list(rename_rules or [])
        self.items: list[MediaItem] = []
        self.input_paths: list[Path] = []
        self.inclusion_overrides: dict[str, bool] = {}
        self._previous_status: dict[str, ItemStatus] = {}
        self._ctx: AnalysisContext | None = None

    # -- configuration -----------------------------------------------------------------------
    def set_mode(self, mode: Mode) -> None:
        """Change the mode; the caller re-runs :meth:`analyze`."""
        self.mode = mode
        self._ctx = None

    def set_rules(self, rules: list[Rule]) -> None:
        """Replace the rename rules; the caller re-runs :meth:`analyze`."""
        self.rename_rules = list(rules)
        self._ctx = None

    def _context(self) -> AnalysisContext:
        if self._ctx is None:
            self._ctx = make_context(self.settings, self.mode, self.rename_rules)
        return self._ctx

    # -- content -----------------------------------------------------------------------------
    def scan_paths(
        self, paths: list[Path], *, allow_exceed_limit: bool = False,
        cancel: threading.Event | None = None,
        progress: Callable[[int], None] | None = None,
    ) -> ScanResult:
        """Scan ``paths`` into new items (not yet added to the session)."""
        return scan(list(paths), self.settings, self.mode,
                    existing={i.source for i in self.items}, cancel=cancel, progress=progress,
                    allow_exceed_limit=allow_exceed_limit)

    def add_items(self, items: list[MediaItem], paths: Iterable[Path]) -> None:
        self.items.extend(items)
        for path in paths:
            if path not in self.input_paths:
                self.input_paths.append(path)

    def analyze(
        self, *, cancel: threading.Event | None = None,
        progress: Callable[[int, int], None] | None = None,
    ) -> bool:
        """Analyse every item; keep user names and inclusion overrides. False if cancelled."""
        self._ctx = None
        self._previous_status.clear()
        if not analyze_items(self.items, self._context(), cancel=cancel, progress=progress):
            return False
        self._reapply_overrides(self.items)
        return True

    def remove(self, ids: Iterable[str]) -> None:
        """Drop items and their linked sidecars from the session (disk untouched)."""
        doomed = set(ids)
        by_id = {i.id: i for i in self.items}
        for item_id in list(doomed):
            item = by_id.get(item_id)
            if item is not None:
                doomed.update(item.linked_ids)
        self.items = [i for i in self.items if i.id not in doomed]
        for item_id in doomed:
            self.inclusion_overrides.pop(item_id, None)
            self._previous_status.pop(item_id, None)
        for item in self.items:
            item.linked_ids = [s for s in item.linked_ids if s not in doomed]
            if item.parent_id in doomed:
                item.parent_id = None

    def discard_manual_changes(self, ids: Iterable[str]) -> None:
        """Forget user names and inclusion overrides of items (and sidecars); re-analyse after."""
        by_id = {i.id: i for i in self.items}
        targets: set[str] = set()
        for item_id in ids:
            item = by_id.get(item_id)
            if item is not None:
                targets.add(item_id)
                targets.update(item.linked_ids)
        for item_id in targets:
            by_id[item_id].user_name = None
            self.inclusion_overrides.pop(item_id, None)

    def clear(self) -> None:
        self.items = []
        self.input_paths = []
        self.inclusion_overrides.clear()
        self._previous_status.clear()

    # -- views -------------------------------------------------------------------------------
    def primary_items(self) -> list[MediaItem]:
        return [i for i in self.items if i.parent_id is None]

    def linked(self, item: MediaItem) -> list[MediaItem]:
        by_id = {i.id: i for i in self.items}
        return [by_id[s] for s in item.linked_ids if s in by_id]

    def counts(self) -> dict[str, int]:
        rows = self.primary_items()
        count = lambda *statuses: sum(1 for i in rows if i.status in statuses)  # noqa: E731
        return {
            "total": len(rows),
            "ready": count(ItemStatus.READY),
            "review": count(ItemStatus.REVIEW),
            "error": count(ItemStatus.ERROR, ItemStatus.CONFLICT),
            "unchanged": count(ItemStatus.UNCHANGED),
            "excluded": count(ItemStatus.EXCLUDED),
        }

    # -- manual edits ------------------------------------------------------------------------
    def _fingerprint(self, item: MediaItem) -> tuple:
        return (item.proposed_name, item.user_name, item.target_path, item.status, item.included,
                tuple(item.warnings), tuple(item.errors))

    def set_user_name(self, item_id: str, name: str | None) -> list[MediaItem]:
        """Set (or clear) the manual name; return every item whose proposal changed."""
        item = next((i for i in self.items if i.id == item_id), None)
        if item is None:
            return []
        clean = (name or "").strip()
        if clean:
            clean = sanitize_component(clean, portable=self.settings.clean.portable_names,
                                       colon_replacement=self.settings.clean.colon_replacement)
        before = {i.id: self._fingerprint(i) for i in self.items}
        item.user_name = clean or None
        refresh_item_proposal(item, self.items, self._context())
        self._fix_status_after_rename(item)
        affected = [item, *self.linked(item)]
        self._reapply_overrides(self.items)
        changed = [i for i in self.items if self._fingerprint(i) != before[i.id]]
        for extra in affected:
            if extra not in changed:
                changed.append(extra)
        return changed

    def _fix_status_after_rename(self, item: MediaItem) -> None:
        if self.mode is Mode.ORGANIZE or item.status not in (ItemStatus.READY, ItemStatus.UNCHANGED):
            return
        same = _nfc(item.final_name) == _nfc(item.source.name)
        item.status = ItemStatus.UNCHANGED if same else ItemStatus.READY

    def set_included(self, item_id: str, value: bool) -> None:
        """Manually include/exclude an item (a main item carries its sidecars along)."""
        item = next((i for i in self.items if i.id == item_id), None)
        if item is None:
            return
        self.inclusion_overrides[item_id] = value
        self._apply_flag(item, value)
        for sidecar in self.linked(item):
            self.inclusion_overrides.pop(sidecar.id, None)
            self._apply_flag(sidecar, value)

    def _apply_flag(self, item: MediaItem, value: bool) -> None:
        if value:
            if item.status is ItemStatus.ERROR or item.errors:
                return
            item.included = True
            if item.status is ItemStatus.EXCLUDED:
                item.status = self._previous_status.pop(item.id, None) or self._fallback_status(item)
        else:
            if item.status in _TOGGLEABLE:
                self._previous_status[item.id] = item.status
                item.status = ItemStatus.EXCLUDED
            item.included = False

    def _fallback_status(self, item: MediaItem) -> ItemStatus:
        if item.target_path is None and _nfc(item.final_name) == _nfc(item.source.name):
            return ItemStatus.UNCHANGED
        low = item.confidence < self.settings.review_threshold
        return ItemStatus.REVIEW if low else ItemStatus.READY

    def _reapply_overrides(self, items: list[MediaItem]) -> None:
        by_id = {i.id: i for i in items}
        ordered = sorted(self.inclusion_overrides.items(),
                         key=lambda kv: by_id[kv[0]].parent_id is not None if kv[0] in by_id else True)
        for item_id, value in ordered:
            item = by_id.get(item_id)
            if item is None:
                continue
            self._apply_flag(item, value)
            if item.parent_id is None:
                for sidecar in self.linked(item):
                    if sidecar.id not in self.inclusion_overrides:
                        self._apply_flag(sidecar, value)

    # -- plan --------------------------------------------------------------------------------
    def build_plan(self) -> OperationPlan:
        plan = build_plan(self.items, self.mode, self.settings)
        plan.protected_dirs = protected_dirs_for(self.input_paths, self.settings)
        return plan
