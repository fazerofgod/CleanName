"""Read-only benchmark of directory listing on a (network) volume: serial ``scandir`` + ``stat`` against
``cleanname.core.fastwalk`` (concurrent listings, attributes with the listing).

Usage: .venv/bin/python scripts/bench_walk.py /Volumes/Series [--check 30] [--flat /Volumes/A /Volumes/B]

Tree benchmark: every variant gets its OWN, different top-level folders (the macOS SMB client caches what it has just
read, which would favour whichever variant ran second) and walks them all together, as the library index does from
the root of a volume. --flat compares the plain and the bulk listing of two big flat folders (one each, for the same
reason). Nothing is written and no file name is printed.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cleanname.core import fastwalk  # noqa: E402


def serial_walk(tops: list[str]) -> tuple[int, int]:
    """What ``library_index._walk`` does today: ``scandir`` then ``stat`` for every entry, one folder at a time."""
    dirs = files = 0
    stack = list(tops)
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(folder) as it:
                entries = list(it)
        except OSError:
            continue
        dirs += 1
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                entry.stat(follow_symlinks=False)
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                stack.append(entry.path)
            else:
                files += 1
    return dirs, files


def fast_walk(tops: list[str], workers: int, bulk: bool) -> tuple[int, int]:
    dirs = files = 0
    for _folder, entries in fastwalk.walk(tops, workers=workers, bulk=bulk):
        if isinstance(entries, OSError):
            continue
        dirs += 1
        files += sum(1 for e in entries if not e.is_dir)
    return dirs, files


def check(tops: list[str], count: int) -> None:
    """Are the attributes of the bulk call the ones ``stat`` gives? (types, size, dates, inode, device)"""
    fields = ("is_dir", "is_symlink", "size", "mtime_ns", "birthtime_ns", "dev", "ino")
    bad = {f: 0 for f in fields}
    folders = entries_seen = missing = 0
    examples: list[str] = []
    for folder, listing in fastwalk.walk(tops, workers=4, bulk=False):
        if isinstance(listing, OSError):
            continue
        try:
            bulk = {e.name: e for e in fastwalk.list_dir(folder, bulk=True)}
        except OSError:
            continue
        folders += 1
        plain = {e.name: e for e in listing}
        missing += len(set(plain) ^ set(bulk))
        for name, want in plain.items():
            got = bulk.get(name)
            if got is None:
                continue
            entries_seen += 1
            for f in fields:
                a, b = getattr(got, f), getattr(want, f)
                if f == "birthtime_ns" and a is not None and b is not None and abs(a - b) < 1_000:
                    continue
                if a != b:
                    bad[f] += 1
                    if len(examples) < 4:
                        examples.append(f"{f}: bulk={a!r} stat={b!r}")
        if folders >= count:
            break
    print(f"check: {folders} folders, {entries_seen} entries compared, {missing} names present on one side only")
    print("   differing fields:", {f: n for f, n in bad.items() if n} or "none")
    for line in examples:
        print("   e.g.", line)


def flat(plain_dir: str, bulk_dir: str) -> None:
    for label, path, bulk in (("plain (scandir + lstat)", plain_dir, False), ("bulk  (getattrlistbulk)", bulk_dir, True)):
        start = time.perf_counter()
        n = len(fastwalk.list_dir(path, bulk=bulk))
        elapsed = time.perf_counter() - start
        print(f"flat {label}: {n:5d} entries  {elapsed:6.2f} s  {elapsed / max(n, 1) * 1000:6.2f} ms/entry")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("root")
    parser.add_argument("--check", type=int, default=30, help="folders compared bulk vs stat (0: skip)")
    parser.add_argument("--flat", nargs=2, metavar=("PLAIN_DIR", "BULK_DIR"))
    args = parser.parse_args()
    tops = sorted(e.path for e in os.scandir(args.root) if e.is_dir(follow_symlinks=False))
    variants = [
        ("serial scandir + stat (today)", lambda t: serial_walk(t)),
        ("fastwalk 8 threads, plain", lambda t: fast_walk(t, 8, False)),
        ("fastwalk 1 thread, bulk", lambda t: fast_walk(t, 1, True)),
        ("fastwalk 4 threads, bulk", lambda t: fast_walk(t, 4, True)),
        ("fastwalk 8 threads, bulk", lambda t: fast_walk(t, 8, True)),
        ("fastwalk 16 threads, bulk", lambda t: fast_walk(t, 16, True)),
    ]
    print(f"{args.root}: {len(tops)} top-level folders; bulk available: {fastwalk.bulk_available()}")
    base = None
    for i, (label, run) in enumerate(variants):
        mine = tops[i::len(variants)]
        start = time.perf_counter()
        dirs, files = run(mine)
        elapsed = time.perf_counter() - start
        per_dir = elapsed / max(dirs, 1) * 1000
        base = per_dir if base is None else base
        print(f"{label:32s} {dirs:4d} folders {files:5d} files  {elapsed:6.2f} s  {per_dir:7.1f} ms/folder  x{base / per_dir:4.1f}")
    if args.check:
        check(tops[len(variants) - 1::len(variants)] or tops, args.check)
    if args.flat:
        flat(*args.flat)


if __name__ == "__main__":
    main()
