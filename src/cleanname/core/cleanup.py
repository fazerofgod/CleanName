"""Junk-file cleanup: read-only detection, plan building, execution and quarantine handling.

Detection (:func:`detect`) never writes. Execution reuses the planner, the executor and the
history journal: quarantine is a MOVE (no overwrite, undoable), delete is the new
``OpType.DELETE`` (permanent, never undoable).
"""

from __future__ import annotations

import fnmatch
import os
import stat
import threading
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from cleanname.core import cleanup_rules as rules
from cleanname.core.classify import FOLDER_CATEGORIES, INLINE_EXTRA_RE, is_sample
from cleanname.core.config import CleanupCategorySettings, Settings
from cleanname.core.cleaner import looks_like_release
from cleanname.core.executor import ExecutionReport, _is_volume_root, _never_removable, execute
from cleanname.core.fsops import PARTIAL_PREFIX
from cleanname.core.history import (
    KIND_CLEANUP,
    KIND_EMPTY_QUARANTINE,
    PERMANENT_DELETE_NOTE,
    HistoryStore,
)
from cleanname.core.models import Mode, Operation, OperationPlan, OpState, OpType
from cleanname.core.planner import _refresh_dirs, protected_dirs_for, revalidate

DETECTED = "detected"
IGNORED = "ignored"
PROTECTED = "protected"
QUARANTINED = "quarantined"
DELETED = "deleted"
ERROR = "error"

QUARANTINE = "quarantine"
DELETE = "delete"
REMOVE_IF_EMPTY = "remove_if_empty"

_EXTRA_FOLDER_NAMES = frozenset(FOLDER_CATEGORIES)


class CleanupError(Exception):
    """A cleanup request that must be refused (invalid action, mode not enabled...)."""


@dataclass(slots=True)
class CleanupCandidate:
    """One examined entry: a candidate, or a protected / ignored / failed entry."""

    path: Path
    name: str
    ext: str
    size: int | None
    is_dir: bool
    level: int | None
    category: str
    rule: str
    planned_action: str
    status: str = DETECTED
    message: str = ""
    executed_action: str = ""
    root: Path | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "path": str(self.path), "name": self.name, "ext": self.ext, "size": self.size,
            "is_dir": self.is_dir, "level": self.level, "category": self.category,
            "rule": self.rule, "planned_action": self.planned_action,
            "executed_action": self.executed_action, "status": self.status,
            "message": self.message,
        }


@dataclass(slots=True)
class CleanupReport:
    roots: list[Path] = field(default_factory=list)
    candidates: list[CleanupCandidate] = field(default_factory=list)
    protected: list[CleanupCandidate] = field(default_factory=list)
    ignored: list[CleanupCandidate] = field(default_factory=list)
    errors: list[CleanupCandidate] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    scanned: int = 0
    excluded: int = 0  # entries skipped by the scan exclusions (counted, not listed)
    cancelled: bool = False
    #: the scan stopped at ``cleanup.max_entries``: nothing may be cleaned until the user confirms
    partial: bool = False
    partial_reason: str = ""
    partial_confirmed: bool = False
    batch_id: str | None = None
    #: one line per requested root that was refused or expanded into sub-roots (key = the path asked)
    root_notes: dict[str, str] = field(default_factory=dict)
    #: requested protected root -> the release sub-folders cleaned instead
    expanded_roots: dict[str, list[Path]] = field(default_factory=dict)

    def summary(self) -> dict[str, int]:
        files = [c for c in self.candidates if not c.is_dir]
        l1 = [c for c in self.candidates if c.level == rules.LEVEL_1]
        l2 = [c for c in self.candidates if c.level == rules.LEVEL_2]
        done_q = [c for c in self.candidates if c.status == QUARANTINED]
        done_d = [c for c in self.candidates if c.status == DELETED and not c.is_dir]
        size = lambda items: sum(c.size or 0 for c in items)  # noqa: E731
        return {
            "scanned": self.scanned, "level1": len(l1), "level2": len(l2),
            "protected": len(self.protected), "ignored": len(self.ignored) + self.excluded,
            "size_level1": size(c for c in l1 if not c.is_dir),
            "size_level2": size(c for c in l2 if not c.is_dir),
            "size_total": size(files),
            "quarantined": len(done_q), "deleted": len(done_d),
            "size_quarantined": size(done_q),
            # quarantine moves bytes inside the same volume: only a real delete frees space
            "reclaimed_bytes": size(done_d),
            "errors": len(self.errors) + sum(1 for c in self.candidates if c.status == ERROR),
        }

    def all_entries(self) -> list[CleanupCandidate]:
        return [*self.candidates, *self.protected, *self.ignored, *self.errors]

    def to_dict(self) -> dict[str, object]:
        return {
            "roots": [str(r) for r in self.roots], "summary": self.summary(),
            "batch_id": self.batch_id, "cancelled": self.cancelled, "partial": self.partial,
            "warnings": self.warnings,
            "root_notes": dict(self.root_notes),
            "candidates": [c.to_dict() for c in self.candidates],
            "protected": [c.to_dict() for c in self.protected],
            "ignored": [c.to_dict() for c in self.ignored],
            "errors": [c.to_dict() for c in self.errors],
        }


# -- pure classification ------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class Verdict:
    status: str  # detected | protected | ignored
    level: int | None = None
    category: str = ""
    rule: str = ""
    message: str = ""


@dataclass(frozen=True, slots=True)
class FolderContext:
    """What a folder tells about its files (computed from the listing, no extra disk access)."""

    in_sample: bool = False
    in_proof: bool = False
    in_screens: bool = False
    in_extras: bool = False
    video_stems: frozenset[str] = frozenset()
    main_video_size: int | None = None


def name_tokens(stem: str) -> list[str]:
    return [t for t in rules.TOKEN_SPLIT_RE.split(stem.casefold()) if t]


def has_pattern(tokens: list[str], pattern: str) -> bool:
    """True when the tokens of ``pattern`` appear contiguously, as whole tokens, in ``tokens``."""
    want = name_tokens(pattern)
    if not want:
        return False
    n = len(want)
    return any(tokens[i:i + n] == want for i in range(len(tokens) - n + 1))


def split_name(name: str) -> tuple[str, str]:
    """``(stem, extension)``; extension lower case, without dot, empty for dotfiles."""
    path = Path(name)
    return path.stem, path.suffix.lower().lstrip(".")


def _protected_kind(ext: str) -> str | None:
    if ext in rules.PROTECTED_VIDEO:
        return "video"
    if ext in rules.PROTECTED_SUBTITLE:
        return "subtitle"
    if ext in rules.PROTECTED_AUDIO:
        return "audio"
    if ext in rules.PROTECTED_DISC:
        return "DVD/Blu-ray structure"
    if ext in rules.PROTECTED_ARCHIVE or rules.ARCHIVE_PART_RE.match(ext):
        return "archive"
    return None


def _cat(settings: Settings, name: str) -> CleanupCategorySettings:
    return getattr(settings.cleanup.categories, name)


def _ext_categories(settings: Settings, level: int) -> list[tuple[str, CleanupCategorySettings]]:
    return [(n, _cat(settings, n)) for n, d in rules.CATEGORIES.items()
            if d.level == level and _cat(settings, n).extensions]


def _qualifying_extension(ext: str, settings: Settings) -> bool:
    return any(ext in {e.lower().lstrip(".") for e in c.extensions}
               for level in (rules.LEVEL_1, rules.LEVEL_2) for _, c in _ext_categories(settings, level))


def _is_plex_artwork(stem: str, ext: str, ctx: FolderContext) -> bool:
    if ext not in rules.IMAGE_EXTENSIONS:
        return False
    low = stem.casefold()
    if (low in rules.PLEX_ARTWORK_NAMES or rules.ARTWORK_INDEX_RE.sub("", low) in rules.PLEX_ARTWORK_NAMES
            or rules.PLEX_SEASON_ARTWORK_RE.match(low)):
        return True
    return any(low == v or low.startswith(v + "-") for v in ctx.video_stems)


def sample_certification(size: int | None, main_size: int | None) -> tuple[bool, str]:
    """Certified sample: below 10 % of the main video AND below 500 MiB (both sizes known)."""
    if main_size is None or main_size <= 0:
        return False, "no main video in the release"
    if size is None:
        return False, "size unknown"
    if size >= main_size * rules.SAMPLE_MAX_RATIO:
        return False, "size is 10% or more of the main video"
    if size >= rules.SAMPLE_MAX_BYTES:
        return False, "size is 500 MiB or more"
    return True, "certified"


def is_sample_video(name: str, ctx: FolderContext) -> bool:
    return ctx.in_sample or is_sample(Path(name))


def _enabled_or_ignored(matches: list[Verdict], settings: Settings) -> Verdict | None:
    """First enabled match; an ignored verdict when every match belongs to a disabled category."""
    for v in matches:
        if _cat(settings, v.category).enabled:
            return v
    if matches:
        v = matches[0]
        return Verdict(IGNORED, v.level, v.category, v.rule, f"category disabled: {v.category}")
    return None


def classify_file(name: str, size: int | None, ctx: FolderContext, settings: Settings) -> Verdict | None:
    """Deterministic verdict for one file; None when the file is simply not concerned."""
    stem, ext = split_name(name)
    low_name = name.casefold()
    cfg = settings.cleanup
    # 1) system file names
    sys_cat = _cat(settings, "system_files")
    if low_name in {n.casefold() for n in sys_cat.names}:
        v = Verdict(DETECTED, rules.LEVEL_1, "system_files", f"name:{name}")
        return _enabled_or_ignored([v], settings)
    # 2) protected extensions (videos: sample certification)
    kind = _protected_kind(ext)
    if kind == "video":
        if not is_sample_video(name, ctx):
            return Verdict(PROTECTED, message="protected (video)")
        ok, why = sample_certification(size, ctx.main_video_size)
        if not ok:
            return Verdict(PROTECTED, message=f"protected: possible sample — not certified ({why})")
        v = Verdict(DETECTED, rules.LEVEL_2, "samples", "certified-sample")
        return _enabled_or_ignored([v], settings)
    if kind is not None:
        return Verdict(PROTECTED, message=f"protected ({kind})")
    # 3) video extras
    if ctx.in_extras or INLINE_EXTRA_RE.search(stem):
        return Verdict(PROTECTED, message="protected (video extra)")
    # 4) Plex artwork
    if _is_plex_artwork(stem, ext, ctx):
        return Verdict(PROTECTED, message="protected (Plex artwork)")
    tokens = name_tokens(stem)
    matches: list[Verdict] = []
    # 5a) level 1 by extension
    for cat_name, cat in _ext_categories(settings, rules.LEVEL_1):
        if ext in {e.lower().lstrip(".") for e in cat.extensions}:
            matches.append(Verdict(DETECTED, rules.LEVEL_1, cat_name, f"ext:.{ext}"))
    # 5b) patterns and folder context (level 2)
    qualifies = _qualifying_extension(ext, settings) or ext in rules.IMAGE_EXTENSIONS
    for pat in cfg.strong_patterns:
        if has_pattern(tokens, pat):
            matches.append(Verdict(DETECTED, rules.LEVEL_2, "promo_names", f"strong-pattern:{pat}"))
    for pat in cfg.weak_patterns:
        if not has_pattern(tokens, pat):
            continue
        cat_name = rules.WEAK_PATTERN_CATEGORIES.get(pat.casefold(), "promo_names")
        if cat_name == "samples":
            continue  # samples are videos only; a "sample" token never selects another file
        in_folder = ctx.in_proof if pat.casefold() == "proof" else (
            ctx.in_screens if pat.casefold() == "screenshots" else False)
        if qualifies or in_folder:
            why = f"weak-pattern:{pat}+{'folder' if in_folder and not qualifies else f'ext:.{ext}'}"
            matches.append(Verdict(DETECTED, rules.LEVEL_2, cat_name, why))
    if (ctx.in_proof or ctx.in_screens) and qualifies:
        matches.append(Verdict(DETECTED, rules.LEVEL_2, "proofs_screens",
                               "folder:proof" if ctx.in_proof else "folder:screenshots"))
    # 5c) level 2 by extension
    for cat_name, cat in _ext_categories(settings, rules.LEVEL_2):
        if ext in {e.lower().lstrip(".") for e in cat.extensions}:
            matches.append(Verdict(DETECTED, rules.LEVEL_2, cat_name, f"ext:.{ext}"))
    return _enabled_or_ignored(matches, settings)


# -- detection ----------------------------------------------------------------------------------

def _real(path: Path | str) -> str:
    return os.path.realpath(path)


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


# -- roots: refusal, protected containers ---------------------------------------------------------

@dataclass(slots=True)
class RootResolution:
    """What a requested root becomes: itself, release sub-folders (``container``) or a refusal."""

    requested: Path
    roots: list[Path] = field(default_factory=list)
    container: bool = False
    refusal: str = ""
    note: str = ""


#: system folders that are never cleaned (exact match; the first group also refuses everything below)
_SYSTEM_TREES = ("/System", "/Library", "/Applications", "/usr", "/bin", "/sbin")
_SYSTEM_EXACT = ("/etc", "/var", "/private", "/opt", "/Volumes", "/Users", "/tmp", "/dev", "/cores")


def _system_refusal(real: str) -> str:
    """Message when ``real`` is ``/``, /Users, a system folder, the home folder or one of its ancestors."""
    home = os.path.realpath(Path.home())
    if real == os.sep:
        return "refused: '/' is never cleaned (drop a sub-folder)"
    if real == home or (home + os.sep).startswith(real.rstrip(os.sep) + os.sep):
        return "refused: the home folder and its parents are never cleaned (drop a sub-folder)"
    exact = {os.path.realpath(p) for p in (*_SYSTEM_TREES, *_SYSTEM_EXACT)}
    trees = {os.path.realpath(p) for p in _SYSTEM_TREES}
    if real in exact or any(_under(real, t) for t in trees):
        return "refused: system folder (drop a sub-folder)"
    return ""


def _hard_refused(real: str) -> bool:
    """Never cleaned, never descended, whatever the user confirms (``/``, system, home and parents)."""
    return bool(_system_refusal(real))


def whole_root_kind(raw: Path | str, settings: Settings) -> str:
    """``"volume"`` for a volume root, ``"protected"`` for a protected folder, else ``""`` (read-only)."""
    real = _real(Path(raw).expanduser())
    if _hard_refused(real):
        return ""
    if _is_volume_root(real):
        return "volume"
    return "protected" if real in _never_removable(settings) else ""


def _has_video(folder: Path, depth: int) -> bool:
    """True when a video file lives in ``folder`` or within ``depth`` levels below (no symlink followed)."""
    try:
        with os.scandir(folder) as it:
            entries = list(it)
    except OSError:
        return False
    subs = []
    for e in entries:
        try:
            if e.is_symlink():
                continue
            if e.is_dir(follow_symlinks=False):
                subs.append(Path(e.path))
            elif split_name(e.name)[1] in rules.PROTECTED_VIDEO:
                return True
        except OSError:
            continue
    return depth > 1 and any(_has_video(s, depth - 1) for s in subs)


def _release_subfolders(folder: Path, settings: Settings) -> list[Path]:
    """Direct sub-folders of a protected root that look like a release or hold videos."""
    cfg = settings.cleanup
    skip = {n.casefold() for n in _cat(settings, "system_files").names}
    never = _never_removable(settings)
    try:
        with os.scandir(folder) as it:
            names = sorted((e.name for e in it), key=lambda n: (n.casefold(), n))
    except OSError:
        return []
    out: list[Path] = []
    for name in names:
        path = folder / name
        if (name == cfg.quarantine_dir_name or name.startswith(PARTIAL_PREFIX)
                or name.casefold() in skip or name.startswith(".")):
            continue
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode) or _real(path) in never:
            continue
        if looks_like_release(name) or _has_video(path, max(settings.scan.max_depth, 1)):
            out.append(path)
    return out


def resolve_root(raw: Path | str, settings: Settings, *, allow_volume_root: bool = False) -> RootResolution:
    """Decide what a requested root stands for (read-only).

    Always refused: missing, symlink, not a folder, ``/``, /Users, system folders, home and its
    ancestors. Without ``allow_volume_root``, a volume root is refused too, and a protected folder
    (Downloads, Desktop, Documents, library roots) is not cleaned itself: its direct sub-folders
    that look like a release or hold videos are, each as its own root. With ``allow_volume_root``
    (only the Clean Directory dialog, after an explicit confirmation) a folder the user designated
    is accepted whole, a volume root or protected folder included; the root itself is never removed.
    """
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = path.absolute()
    res = RootResolution(path)
    try:
        st = os.lstat(path)
    except OSError as exc:
        res.refusal = f"cannot read root: {exc.strerror or exc}"
        return res
    if stat.S_ISLNK(st.st_mode):
        res.refusal = "refused: root is a symbolic link"
        return res
    if not stat.S_ISDIR(st.st_mode):
        res.refusal = "refused: root is not a folder"
        return res
    real = _real(path)
    refusal = _system_refusal(real)
    if refusal:
        res.refusal = refusal
        return res
    if _is_volume_root(real):
        if not allow_volume_root:
            res.refusal = "refused: volume root (open Clean Directory and confirm to scan the whole volume)"
            return res
        res.roots = [path]
        res.note = "whole volume — confirmed"
        return res
    if real in _never_removable(settings):
        if allow_volume_root:
            res.roots = [path]
            res.note = "whole folder — confirmed"
            return res
        res.container = True
        res.roots = _release_subfolders(path, settings)
        res.note = (f"protected folder: cleaning {len(res.roots)} release sub-folder(s); "
                    "files directly inside are never touched" if res.roots else
                    "protected folder: no release sub-folder found (files directly inside are never touched)")
        return res
    res.roots = [path]
    return res


class _Detector:
    def __init__(self, settings: Settings, on_path: Callable[[Path], None] | None,
                 cancel: threading.Event | None, allow_volume_root: bool = False) -> None:
        self.allow_volume_root = allow_volume_root
        self.settings = settings
        self.cfg = settings.cleanup
        self.on_path = on_path
        self.cancel = cancel
        self.report = CleanupReport()
        self.seen: set[str] = set()
        self.sys_names = {n.casefold() for n in _cat(settings, "system_files").names}
        self.action = settings.cleanup.action
        self.markers = tuple(m.casefold() for m in self.cfg.partial_markers)
        self.root: Path = Path()
        self.root_real = ""

    # -- helpers
    def _stopped(self) -> bool:
        if self.cancel is not None and self.cancel.is_set():
            self.report.cancelled = True
        return self.report.cancelled or self.report.partial

    def _over_limit(self) -> bool:
        """Count one more entry; True (and a partial report) once ``cleanup.max_entries`` is exceeded."""
        limit = self.cfg.max_entries
        if limit > 0 and self.report.scanned > limit and not self.report.partial:
            self.report.partial = True
            msg = (f"safety limit reached: {limit} entries examined — scan stopped, the report is partial "
                   "(narrow the folder or raise Max entries in Settings > Cleanup)")
            self.report.partial_reason = msg
            self.report.warnings.append(msg)
        return self.report.partial

    def _entry(self, path: Path, *, size: int | None, is_dir: bool, verdict: Verdict | None = None,
               status: str | None = None, rule: str = "", message: str = "") -> CleanupCandidate:
        _, ext = split_name(path.name)
        v = verdict
        cand = CleanupCandidate(
            path=path, name=path.name, ext="" if is_dir else ext, size=size, is_dir=is_dir,
            level=v.level if v else None, category=v.category if v else "",
            rule=(v.rule if v else rule), planned_action=self.action if v and v.status == DETECTED else "",
            status=status or (v.status if v else IGNORED), message=message or (v.message if v else ""),
            root=self.root)
        return cand

    def _add(self, cand: CleanupCandidate) -> None:
        target = {DETECTED: self.report.candidates, PROTECTED: self.report.protected,
                  IGNORED: self.report.ignored, ERROR: self.report.errors}[cand.status]
        target.append(cand)

    def _error(self, path: Path, message: str, *, is_dir: bool, rule: str = "unreadable") -> None:
        self._add(self._entry(path, size=None, is_dir=is_dir, status=ERROR, rule=rule, message=message))

    def _excluded(self, name: str) -> bool:
        if name in (self.cfg.quarantine_dir_name, ".cleanname-failed") or name.startswith(PARTIAL_PREFIX):
            return True
        if name.casefold() in self.sys_names:  # level-1 system names bypass the scan exclusions
            return False
        scan = self.settings.scan
        if name.startswith(".") and not scan.include_hidden:
            return True
        return any(fnmatch.fnmatchcase(name, p) for p in [*scan.exclude_patterns, *self.cfg.extra_excludes])

    def _is_partial(self, name: str) -> bool:
        low = name.casefold()
        return any(low.endswith(m) for m in self.markers)

    # -- roots
    def check_root(self, raw: Path) -> list[Path]:
        """Cleaning roots for ``raw``: itself, its release sub-folders (protected root) or nothing."""
        res = resolve_root(raw, self.settings, allow_volume_root=self.allow_volume_root)
        key = str(res.requested)
        if res.refusal:
            self._error(res.requested, res.refusal, is_dir=True, rule="root-refused")
            self.report.root_notes[key] = res.refusal
            return []
        if res.container:
            self.report.expanded_roots[key] = list(res.roots)
            self.report.root_notes[key] = res.note
            if not res.roots:
                self.report.warnings.append(f"{key}: {res.note}")
        elif res.note:
            self.report.root_notes[key] = res.note
        return list(res.roots)

    def run(self, roots: Iterable[Path | str]) -> CleanupReport:
        for raw in roots:
            if self._stopped():
                break
            for root in self.check_root(Path(raw)):
                if self._stopped():
                    break
                self.root, self.root_real = root, _real(root)
                if root in self.report.roots:
                    continue
                self.report.roots.append(root)
                low = root.name.casefold()
                ctx = FolderContext(
                    in_sample=low in _folder_set(self.cfg.sample_folders),
                    in_proof=low in _folder_set(self.cfg.proof_folders),
                    in_screens=low in _folder_set(self.cfg.screenshot_folders),
                    in_extras=low in _EXTRA_FOLDER_NAMES)
                self._walk(root, 1, ctx, None)
        return self.report

    # -- traversal
    def _walk(self, folder: Path, depth: int, ctx: FolderContext, parent_main: int | None) -> None:
        if self._stopped():
            return
        try:
            with os.scandir(folder) as it:
                names = sorted((e.name for e in it), key=lambda n: (n.casefold(), n))
        except OSError as exc:
            self._error(folder, f"cannot list folder: {exc.strerror or exc}", is_dir=True)
            return
        if not _under(_real(folder), self.root_real):
            self._error(folder, "outside the cleaned root (not traversed)", is_dir=True, rule="confinement")
            return
        if any(self._is_partial(n) for n in names):
            msg = "busy — skipped (partial download marker present)"
            self._add(self._entry(folder, size=None, is_dir=True, status=IGNORED, rule="busy", message=msg))
            self.report.warnings.append(f"{folder}: {msg}")
            return
        files: list[tuple[str, os.stat_result]] = []
        dirs: list[str] = []
        for name in names:
            path = folder / name
            if self._excluded(name):
                self.report.excluded += 1
                continue
            try:
                st = os.lstat(path)
            except OSError as exc:
                self._error(path, f"cannot read: {exc.strerror or exc}", is_dir=False)
                continue
            if stat.S_ISLNK(st.st_mode):
                self.report.scanned += 1
                self._add(self._entry(path, size=None, is_dir=False, status=IGNORED, rule="symlink",
                                      message="symbolic link (not followed)"))
                continue
            if stat.S_ISDIR(st.st_mode):
                dirs.append(name)
            elif stat.S_ISREG(st.st_mode):
                files.append((name, st))
        # main video of this release: the biggest non-sample video listed here
        videos = [(n, st) for n, st in files if split_name(n)[1] in rules.PROTECTED_VIDEO]
        sizes = [st.st_size for n, st in videos if not is_sample_video(n, ctx)]
        main = max(sizes) if sizes else (parent_main if ctx.in_sample else None)
        local = FolderContext(
            ctx.in_sample, ctx.in_proof, ctx.in_screens, ctx.in_extras,
            frozenset(split_name(n)[0].casefold() for n, _ in videos), main)
        for name, st in files:
            if self._stopped():
                return
            self._file(folder / name, name, st, local)
        for name in dirs:
            if self._stopped():
                return
            self._directory(folder / name, name, depth, ctx, main)

    def _file(self, path: Path, name: str, st: os.stat_result, ctx: FolderContext) -> None:
        real = _real(path)
        if real in self.seen:
            return
        self.seen.add(real)
        if self.on_path is not None:
            self.on_path(path)
        self.report.scanned += 1
        if self._over_limit():
            return
        if not _under(real, self.root_real):
            self._error(path, "outside the cleaned root", is_dir=False, rule="confinement")
            return
        verdict = classify_file(name, st.st_size, ctx, self.settings)
        if verdict is None:
            return
        cand = self._entry(path, size=st.st_size, is_dir=False, verdict=verdict)
        if verdict.status == DETECTED:
            age = datetime.now().timestamp() - st.st_mtime
            if age < self.cfg.recent_seconds:
                cand.status, cand.planned_action = IGNORED, ""
                cand.message = f"modified {max(int(age), 0)} s ago — skipped (recent file)"
                self.report.warnings.append(f"{path}: {cand.message}")
        self._add(cand)

    def _directory(self, path: Path, name: str, depth: int, ctx: FolderContext, main: int | None) -> None:
        real = _real(path)
        if real in self.seen:
            return
        self.seen.add(real)
        if self.on_path is not None:
            self.on_path(path)
        self.report.scanned += 1
        if self._over_limit():
            return
        low = name.casefold()
        if low in rules.DISC_FOLDERS:
            self._add(self._entry(path, size=None, is_dir=True, status=PROTECTED, rule="disc-structure",
                                  message="protected (DVD/Blu-ray structure, not traversed)"))
            return
        kind = None
        for key, names, category in (
                ("sample", self.cfg.sample_folders, "samples"),
                ("proof", self.cfg.proof_folders, "proofs_screens"),
                ("screenshots", self.cfg.screenshot_folders, "proofs_screens")):
            if low in _folder_set(names):
                kind = (key, category)
        if kind is not None:
            key, category = kind
            enabled = _cat(self.settings, category).enabled
            verdict = Verdict(DETECTED if enabled else IGNORED, rules.LEVEL_2, category, f"{key}-folder",
                              "" if enabled else f"category disabled: {category}")
            cand = self._entry(path, size=None, is_dir=True, verdict=verdict)
            if enabled:
                cand.planned_action = REMOVE_IF_EMPTY
                cand.message = "folder is never removed as a whole: only when empty after cleanup"
            self._add(cand)
        limit = self.cfg.max_depth
        if limit <= 0 or depth < limit:
            sub = FolderContext(
                ctx.in_sample or (kind is not None and kind[0] == "sample"),
                ctx.in_proof or (kind is not None and kind[0] == "proof"),
                ctx.in_screens or (kind is not None and kind[0] == "screenshots"),
                ctx.in_extras or low in _EXTRA_FOLDER_NAMES)
            self._walk(path, depth + 1, sub, main)


def _folder_set(names: Iterable[str]) -> frozenset[str]:
    return frozenset(n.casefold() for n in names)


def detect(
    roots: Iterable[Path | str], settings: Settings, *,
    on_path: Callable[[Path], None] | None = None, cancel: threading.Event | None = None,
    allow_volume_root: bool = False,
) -> CleanupReport:
    """Scan explicit ``roots`` (read-only) and classify every entry. Never writes to disk.

    ``allow_volume_root`` is for the Clean Directory dialog only (see :func:`resolve_root`).
    """
    return _Detector(settings, on_path, cancel, allow_volume_root).run(roots)


# -- selection and plan -------------------------------------------------------------------------

def select_candidates(report: CleanupReport, settings: Settings, *, levels: Iterable[int] = (1,),
                      auto_only: bool = False) -> list[CleanupCandidate]:
    """Detected candidates of the given levels; ``auto_only`` keeps ``enabled AND auto`` categories."""
    wanted = set(levels)
    out = []
    for c in report.candidates:
        if c.status != DETECTED or c.level not in wanted:
            continue
        if auto_only:
            cat = _cat(settings, c.category)
            if not (cat.enabled and cat.auto):
                continue
        out.append(c)
    return out


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _selection_keys(report: CleanupReport, selection: Iterable[CleanupCandidate | Path | str] | None
                    ) -> list[CleanupCandidate]:
    detected = [c for c in report.candidates if c.status == DETECTED]
    if selection is None:
        return detected
    keys = {str(s.path if isinstance(s, CleanupCandidate) else s) for s in selection}
    return [c for c in detected if str(c.path) in keys]


def _meta(c: CleanupCandidate, now: datetime) -> dict[str, object]:
    return {"level": c.level, "category": c.category, "rule": c.rule, "date": now.isoformat()}


def build_cleanup_plan(
    report: CleanupReport, selection: Iterable[CleanupCandidate | Path | str] | None,
    settings: Settings, *, action: str | None = None,
) -> OperationPlan:
    """Plan for the selected candidates: quarantine MOVEs or permanent DELETEs (files only).

    Selected Sample/Proof/Screenshots folders become ``cleanup_dirs`` (removed only if empty).
    """
    action = action or settings.cleanup.action
    if action not in rules.ACTIONS:
        raise CleanupError(f"unknown cleanup action: {action!r}")
    if report.partial and not report.partial_confirmed:
        raise CleanupError("the report is partial (safety limit reached): confirm it before cleaning")
    now = datetime.now(timezone.utc)
    plan = OperationPlan(Mode.CLEANUP)
    batch_dirs: dict[Path, Path] = {}
    roots: list[Path] = []
    dirs: list[Path] = []
    for cand in _selection_keys(report, selection):
        if cand.is_dir:
            dirs.append(cand.path)
            continue
        root = cand.root or cand.path.parent
        if root not in roots:
            roots.append(root)
        if action == DELETE:
            op = Operation(source=cand.path, target=cand.path, op_type=OpType.DELETE)
        else:
            if root not in batch_dirs:
                batch_dirs[root] = root / settings.cleanup.quarantine_dir_name / f"{_stamp()}-{uuid.uuid4().hex[:8]}"
            try:
                rel = cand.path.relative_to(root)
            except ValueError:
                rel = Path(cand.path.name)
            op = Operation(source=cand.path, target=batch_dirs[root] / rel, op_type=OpType.MOVE)
        op.proposed_name = cand.name
        op.scope_root = root
        op.reason = f"cleanup level {cand.level} · {cand.category} ({cand.rule})"
        op.meta = _meta(cand, now)
        plan.operations.append(op)
    _refresh_dirs(plan)
    plan.cleanup_dirs = sorted(set(dirs), key=lambda p: (-len(p.parts), str(p)))
    plan.protected_dirs = protected_dirs_for([*report.roots, *roots], settings)
    revalidate(plan, settings)
    return plan


def apply_execution(report: CleanupReport, plan: OperationPlan, result: ExecutionReport) -> None:
    """Copy the outcome of an execution onto the candidates of ``report`` (in place)."""
    by_source = {str(op.source): op for op in plan.operations}
    outcomes = {str(r.source): r for r in result.results}
    removed = {str(p) for p in result.removed_dirs}
    for cand in report.candidates:
        key = str(cand.path)
        if cand.is_dir:
            if key in removed:
                cand.status, cand.executed_action = DELETED, "rmdir"
                cand.message = "empty folder removed (nothing inside to restore)"
            elif any(str(p) == key for p in plan.cleanup_dirs):
                cand.status, cand.executed_action = PROTECTED, "kept"
                cand.message = "folder kept: not empty after cleanup"
            continue
        op, res = by_source.get(key), outcomes.get(key)
        if op is None or res is None:
            continue
        if res.state is OpState.DONE:
            if op.op_type is OpType.DELETE:
                cand.status, cand.executed_action = DELETED, "delete"
                cand.message = PERMANENT_DELETE_NOTE
            else:
                cand.status, cand.executed_action = QUARANTINED, "quarantine"
                cand.message = f"moved to {res.target}"
        else:
            cand.status, cand.executed_action = ERROR, ""
            cand.message = res.message or "not executed"
    report.batch_id = result.batch_id


def execute_cleanup(
    report: CleanupReport, selection: Iterable[CleanupCandidate | Path | str] | None,
    settings: Settings, history: HistoryStore, *, action: str | None = None,
    cancel: threading.Event | None = None,
    progress: Callable[[int, int, Operation], None] | None = None,
) -> ExecutionReport | None:
    """Plan and execute the selection as one journaled ``cleanup`` batch; None if nothing selected."""
    plan = build_cleanup_plan(report, selection, settings, action=action)
    if not plan.operations and not plan.cleanup_dirs:
        return None
    result = execute(plan, settings, history=history, kind=KIND_CLEANUP, progress=progress, cancel=cancel)
    apply_execution(report, plan, result)
    return result


def run_auto_cleanup(
    roots: Iterable[Path | str], settings: Settings, history: HistoryStore, *,
    cancel: threading.Event | None = None,
    progress: Callable[[int, int, Operation], None] | None = None,
) -> tuple[CleanupReport, ExecutionReport | None]:
    """Automatic mode: only ``enabled AND auto`` categories; level 2 only if its ``auto`` is set."""
    if settings.cleanup.mode != "auto":
        raise CleanupError('automatic cleanup is disabled: set cleanup.mode to "auto" in settings')
    report = detect(roots, settings, cancel=cancel)
    chosen = select_candidates(report, settings, levels=(1, 2), auto_only=True)
    result = execute_cleanup(report, chosen, settings, history, cancel=cancel, progress=progress) if chosen else None
    return report, result


# -- quarantine ---------------------------------------------------------------------------------

@dataclass(slots=True)
class QuarantineFile:
    path: Path
    size: int
    batch: str


@dataclass(slots=True)
class QuarantineListing:
    root: Path
    directory: Path
    files: list[QuarantineFile] = field(default_factory=list)
    dirs: list[Path] = field(default_factory=list)

    @property
    def total_size(self) -> int:
        return sum(f.size for f in self.files)


def list_quarantine(root: Path | str, settings: Settings) -> QuarantineListing:
    """Files held in ``<root>/<quarantine>`` (read-only; symlinks are never followed)."""
    root = Path(root)
    qdir = root / settings.cleanup.quarantine_dir_name
    listing = QuarantineListing(root, qdir)
    if not os.path.isdir(qdir) or os.path.islink(qdir):
        return listing
    for dirpath, dirnames, filenames in os.walk(qdir, followlinks=False):
        here = Path(dirpath)
        listing.dirs.extend(here / d for d in dirnames if not os.path.islink(here / d))
        for fn in sorted(filenames):
            p = here / fn
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                rel = p.relative_to(qdir)
                listing.files.append(QuarantineFile(p, st.st_size, rel.parts[0] if rel.parts else ""))
    listing.files.sort(key=lambda f: str(f.path))
    return listing


def quarantine_roots(roots: Iterable[Path | str], settings: Settings, *,
                     allow_volume_root: bool = False) -> list[Path]:
    """Folders that may hold a quarantine: the roots, or the sub-folders of a protected root.

    With ``allow_volume_root`` (Empty Quarantine dialog) a volume root or a protected root
    designated by the user counts itself, plus the sub-folders that already hold a quarantine.
    """
    qname = settings.cleanup.quarantine_dir_name
    out: list[Path] = []
    for raw in roots:
        res = resolve_root(raw, settings, allow_volume_root=allow_volume_root)
        if res.refusal:
            continue
        if allow_volume_root and not res.container and whole_root_kind(res.requested, settings) == "protected":
            try:
                subs = sorted(p for p in res.requested.iterdir() if not p.is_symlink() and (p / qname).is_dir())
            except OSError:
                subs = []
            found = [res.requested, *subs]
        elif res.container:
            try:
                subs = sorted(p for p in res.requested.iterdir() if (p / qname).is_dir())
            except OSError:
                subs = []
            found = [p for p in subs if not p.is_symlink()]
        else:
            found = [res.requested]
        out.extend(p for p in found if p not in out)
    return out


def empty_quarantine(root: Path | str, settings: Settings, history: HistoryStore, *,
                     cancel: threading.Event | None = None
                     ) -> tuple[QuarantineListing, ExecutionReport | None]:
    """PERMANENTLY delete the quarantine content of ``root``; journaled as its own batch.

    Returns the listing that was deleted (files and total size) and the execution report. The
    caller is responsible for asking the user to confirm beforehand: this cannot be undone.
    """
    root = Path(root)
    listing = list_quarantine(root, settings)
    if not listing.files and not listing.dirs:
        return listing, None
    now = datetime.now(timezone.utc)
    plan = OperationPlan(Mode.CLEANUP)
    for f in listing.files:
        op = Operation(source=f.path, target=f.path, op_type=OpType.DELETE, proposed_name=f.path.name)
        op.scope_root = root
        op.reason = "empty quarantine"
        op.meta = {"level": None, "category": "quarantine", "rule": "empty-quarantine", "date": now.isoformat()}
        plan.operations.append(op)
    plan.cleanup_dirs = sorted([*listing.dirs, listing.directory], key=lambda p: (-len(p.parts), str(p)))
    plan.protected_dirs = protected_dirs_for([root], settings)
    result = execute(plan, settings, history=history, kind=KIND_EMPTY_QUARANTINE, cancel=cancel)
    return listing, result
