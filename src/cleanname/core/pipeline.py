"""Headless scan -> analysis -> plan chain, shared by the command line and unattended runs."""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from cleanname.core import tmdb
from cleanname.core.analysis import analyze_items, make_context
from cleanname.core.config import Settings, tmdb_token
from cleanname.core.inplace import analyze_plex
from cleanname.core.models import (
    FileRole,
    ItemStatus,
    MediaItem,
    MediaType,
    Mode,
    OperationPlan,
)
from cleanname.core.parsing import get_parser
from cleanname.core.planner import PlanCancelled, build_plan, protected_dirs_for
from cleanname.core.rename_rules import Rule
from cleanname.core.scanner import ScanResult, scan

log = logging.getLogger(__name__)


@dataclass(slots=True)
class PlanResult:
    scan: ScanResult
    plan: OperationPlan
    settings: Settings


def make_plan(paths: list[Path], settings: Settings, mode: Mode, rules: Sequence[Rule] = (), *,
              cancel: threading.Event | None = None, online: bool = True) -> PlanResult:
    """Read-only plan for ``paths`` (absolute); raises PlanCancelled when ``cancel`` gets set.

    ``online``: with online metadata enabled and a token, look up what the first analysis found
    and analyse again."""
    def check() -> None:
        if cancel is not None and cancel.is_set():
            raise PlanCancelled()

    if mode is Mode.PLEX:  # in place: every dropped path is analysed within its parent folder
        result = ScanResult()
        for path in paths:
            part = scan([path], settings, mode, existing={i.source for i in result.items}, cancel=cancel)
            for item in part.items:
                item.scope_root = path.parent
            result.items.extend(part.items)
            result.skipped.extend(part.skipped)
            result.duplicates.extend(part.duplicates)
            result.warnings.extend(part.warnings)
            result.limit_exceeded = result.limit_exceeded or part.limit_exceeded
    else:
        result = scan(paths, settings, mode, cancel=cancel)
    check()
    for warning in result.warnings:
        log.warning("%s", warning)
    if result.limit_exceeded:
        log.warning("item limit (%d) reached: scan truncated", settings.scan.max_items)
    def analyse() -> None:
        if mode is Mode.PLEX:
            analyze_plex(result.items, settings, get_parser(settings.parsing.second_opinion), cancel=cancel)
        else:
            analyze_items(result.items, make_context(settings, mode, list(rules)), cancel=cancel)
        check()

    analyse()
    if online and mode is not Mode.RENAME and settings.metadata.online_enabled and tmdb_token():
        report = tmdb.lookup(result.items, settings, cancel=cancel)
        check()
        if report.message:
            log.warning("%s", report.message)
        analyse()
    plan = build_plan(result.items, mode, settings)
    plan.protected_dirs = protected_dirs_for(
        sorted({i.scope_root for i in result.items if i.scope_root}, key=str) if mode is Mode.PLEX
        else paths, settings)
    return PlanResult(result, plan, settings)


def hold_review(result: PlanResult) -> list[MediaItem]:
    """Deselect what needs a human: REVIEW items, everything grouped or linked with them, and the
    folders above them. ``result.plan`` is rebuilt; returns the held items."""
    items = result.scan.items
    related: dict[str, list[MediaItem]] = {}
    for item in items:
        keys = [item.id, item.parent_id, *item.linked_ids,
                f"group:{item.group_id}" if item.group_id else None]
        for key in filter(None, keys):
            related.setdefault(key, []).append(item)
    held: set[str] = set()
    todo = [i for i in items if i.status is ItemStatus.REVIEW]
    # ORGANIZE has no groups: the extras found in or under the folder of a held movie wait with it
    folders = {i.source.parent for i in todo if i.role is FileRole.VIDEO and not i.is_dir}
    todo += [i for i in items if i.media_type is MediaType.EXTRA and folders & set(i.source.parents)]
    while todo:
        item = todo.pop()
        if item.id in held:
            continue
        held.add(item.id)
        for key in (item.id, f"group:{item.group_id}"):
            todo.extend(related.get(key, ()))
        todo.extend(i for key in (item.parent_id, *item.linked_ids) if key for i in related.get(key, ()))
    # renaming a folder would move what is held inside it
    above = {parent for i in items if i.id in held for parent in i.source.parents}
    held.update(i.id for i in items if i.is_dir and i.source in above)
    if not held:
        return []
    out = [i for i in items if i.id in held]
    for item in out:
        item.included = False
    protected = result.plan.protected_dirs
    result.plan = build_plan(items, result.plan.mode, result.settings)
    result.plan.protected_dirs = protected
    return out
