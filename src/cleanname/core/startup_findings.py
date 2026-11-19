"""What the launch check announces: new top-level folders and new media files (no Qt)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from cleanname.core.library_index import IndexResult


@dataclass(slots=True)
class StartupFindings:
    folders: list[Path] = field(default_factory=list)  # new folders whose parent is not new
    files: list[Path] = field(default_factory=list)  # new videos/subtitles outside those folders
    shortcuts: list[str] = field(default_factory=list)  # shortcuts that have news (paths)
    baselined: list[str] = field(default_factory=list)  # shortcuts indexed for the first time
    missing: list[str] = field(default_factory=list)  # shortcuts that could not be read

    @property
    def count(self) -> int:
        return len(self.folders) + len(self.files)

    @property
    def paths(self) -> list[Path]:
        return [*self.folders, *self.files]

    def by_shortcut(self) -> dict[str, list[str]]:
        """Display lines per shortcut (folders end with ``/``)."""
        out: dict[str, list[str]] = {}
        for shortcut in self.shortcuts:
            root = Path(shortcut)
            lines = [f"{p.relative_to(root).as_posix()}/" for p in self.folders if p.is_relative_to(root)]
            lines += [p.relative_to(root).as_posix() for p in self.files if p.is_relative_to(root)]
            out[shortcut] = lines
        return out


def collect_findings(results: Iterable[IndexResult], media_extensions: Iterable[str]) -> StartupFindings:
    """Aggregate the non-baseline diffs: only top-level new folders and new media files outside them."""
    exts = {"." + e.lower().lstrip(".") for e in media_extensions}
    found = StartupFindings()
    for result in results:
        if not result.complete:  # absent (unmounted volume...) or unreadable: ignored, reported
            found.missing.append(result.shortcut)
            continue
        diff = result.diff
        if diff is None:
            continue
        if diff.baseline:
            found.baselined.append(result.shortcut)
            continue
        root = Path(result.shortcut)
        new_dirs = set(diff.new_dirs)

        def inside_new(rel: str) -> bool:
            return any(parent in new_dirs for parent in map(str, PurePosixPath(rel).parents) if parent != ".")

        folders = [root / rel for rel in sorted(new_dirs) if not inside_new(rel)]
        files = [root / rel for rel in sorted(diff.new_files)
                 if PurePosixPath(rel).suffix.lower() in exts and not inside_new(rel)]
        if folders or files:
            found.folders += folders
            found.files += files
            found.shortcuts.append(result.shortcut)
    return found
