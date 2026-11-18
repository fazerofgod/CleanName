"""Pure presentation helpers of the cleanup interface (no Qt, never writes except the JSON export).

The cleanup dialogs only display what these functions compute: grouping Level -> Category,
default selection, live totals, report rows and the exported JSON report.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from cleanname.core import cleanup_rules as rules
from cleanname.core.cleanup import (
    DELETE,
    DELETED,
    DETECTED,
    ERROR,
    IGNORED,
    PROTECTED,
    QUARANTINE,
    QUARANTINED,
    REMOVE_IF_EMPTY,
    CleanupCandidate,
    CleanupReport,
    QuarantineListing,
    select_candidates,
)
from cleanname.core.config import Settings

LEVEL_TITLES = {rules.LEVEL_1: "Level 1 — almost certainly useless",
                rules.LEVEL_2: "Level 2 — probably useless"}
CATEGORY_TITLES = {
    "system_files": "System files", "web_shortcuts": "Web shortcuts",
    "release_checks": "Release checks", "logs": "Logs",
    "text_metadata": "Text & metadata", "images": "Images", "parity": "Parity files",
    "torrents": "Torrents", "samples": "Samples", "proofs_screens": "Proofs & screenshots",
    "promo_names": "Promotional names",
}
ACTION_LABELS = {QUARANTINE: "Quarantine", DELETE: "Delete permanently",
                 REMOVE_IF_EMPTY: "Remove if empty"}


def human_size(size: int | None) -> str:
    value = float(size or 0)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TiB"


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def location(c: CleanupCandidate) -> str:
    """Folder of the entry relative to its cleaning root (prefixed by the root's name)."""
    root = c.root
    if root is None:
        return str(c.path.parent)
    try:
        rel = c.path.parent.relative_to(root)
    except ValueError:
        return str(c.path.parent)
    return root.name if str(rel) == "." else f"{root.name}/{rel}"


def action_label(c: CleanupCandidate, action: str) -> str:
    """What would happen to a candidate with the chosen ``action`` (folders: only when empty)."""
    return ACTION_LABELS[REMOVE_IF_EMPTY if c.is_dir else action]


@dataclass(slots=True)
class CategoryGroup:
    category: str
    items: list[CleanupCandidate] = field(default_factory=list)

    @property
    def title(self) -> str:
        return CATEGORY_TITLES.get(self.category, self.category)

    @property
    def files(self) -> list[CleanupCandidate]:
        return [c for c in self.items if not c.is_dir]

    @property
    def size(self) -> int:
        return sum(c.size or 0 for c in self.files)


@dataclass(slots=True)
class LevelGroup:
    level: int
    categories: list[CategoryGroup] = field(default_factory=list)

    @property
    def title(self) -> str:
        return LEVEL_TITLES[self.level]

    @property
    def files(self) -> list[CleanupCandidate]:
        return [c for g in self.categories for c in g.files]

    @property
    def size(self) -> int:
        return sum(g.size for g in self.categories)


def group_candidates(report: CleanupReport) -> list[LevelGroup]:
    """Detected candidates grouped Level -> Category (rule order), files sorted by path."""
    order = list(rules.CATEGORIES)
    out: list[LevelGroup] = []
    for level in (rules.LEVEL_1, rules.LEVEL_2):
        cats: dict[str, CategoryGroup] = {}
        for c in report.candidates:
            if c.level == level and c.status == DETECTED:
                cats.setdefault(c.category, CategoryGroup(c.category)).items.append(c)
        if not cats:
            continue
        groups = sorted(cats.values(), key=lambda g: order.index(g.category) if g.category in order else 99)
        for g in groups:
            g.items.sort(key=lambda c: (not c.is_dir, str(c.path).casefold()))
        out.append(LevelGroup(level, groups))
    return out


def default_selection(report: CleanupReport, settings: Settings) -> set[str]:
    """Paths checked by default: level 1 of the enabled categories (level 2 stays unchecked)."""
    return {str(c.path) for c in select_candidates(report, settings, levels=(rules.LEVEL_1,))}


def level_selection(report: CleanupReport, settings: Settings, level: int) -> set[str]:
    return {str(c.path) for c in select_candidates(report, settings, levels=(level,))}


def selection_totals(report: CleanupReport, selected: set[str]) -> tuple[int, int]:
    """``(files, bytes)`` of the selected candidates (folders are never counted)."""
    files = [c for c in report.candidates
             if c.status == DETECTED and not c.is_dir and str(c.path) in selected]
    return len(files), sum(c.size or 0 for c in files)


def live_summary(report: CleanupReport, selected: set[str]) -> str:
    count, size = selection_totals(report, selected)
    sm = report.summary()
    return (f"{plural(count, 'file')} selected · {human_size(size)} · {sm['protected']} protected · "
            f"{sm['ignored']} ignored · {plural(sm['errors'], 'error')}")


def confirm_text(count: int, size: int, action: str) -> str:
    if action == DELETE:
        return (f"Permanently delete {plural(count, 'file')} ({human_size(size)})? "
                "This cannot be undone.")
    return (f"Move {plural(count, 'file')} ({human_size(size)}) to quarantine? "
            "You can restore them from History.")


# -- report -------------------------------------------------------------------------------------

STATUS_NAMES = {QUARANTINED: "quarantined", DELETED: "deleted", ERROR: "error"}


def report_rows(report: CleanupReport, selected: set[str]) -> list[tuple[CleanupCandidate, str, str]]:
    """``(entry, status, message)``: processed selection, then ignored and failed entries."""
    rows: list[tuple[CleanupCandidate, str, str]] = []
    for c in report.candidates:
        if str(c.path) not in selected:
            continue
        if c.status in STATUS_NAMES:
            rows.append((c, STATUS_NAMES[c.status], c.message))
        elif c.status == PROTECTED:  # a folder kept because it was not empty
            rows.append((c, "kept", c.message))
        else:
            rows.append((c, "ignored", c.message or "not executed"))
    rows.extend((c, "ignored", c.message) for c in report.ignored)
    rows.extend((c, "error", c.message) for c in report.errors)
    return rows


def report_summary_lines(report: CleanupReport, action: str) -> list[str]:
    sm = report.summary()
    processed = sm["quarantined"] + sm["deleted"]
    lines = [f"Scanned {sm['scanned']} · Level 1: {sm['level1']} · Level 2: {sm['level2']} · "
             f"Protected or ignored: {sm['protected'] + sm['ignored']}"]
    if action == DELETE:
        lines.append(f"Processed {processed} · Reclaimed {human_size(sm['reclaimed_bytes'])} "
                     f"(permanently deleted) · Errors {sm['errors']}")
    else:
        lines.append(f"Processed {processed} · Moved to quarantine {human_size(sm['size_quarantined'])} "
                     f"· Errors {sm['errors']}")
    return lines


def write_report_json(report: CleanupReport, path: Path | str, *, action: str, mode: str) -> None:
    """Export the report (summary, candidates, protected, ignored, errors) as indented JSON."""
    payload = {"mode": mode, "action": action, **report.to_dict()}
    Path(path).write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


# -- quarantine ---------------------------------------------------------------------------------

def quarantine_totals(listings: list[QuarantineListing]) -> tuple[int, int]:
    return sum(len(item.files) for item in listings), sum(item.total_size for item in listings)
