"""Count the filesystem syscalls of ``Session.verify`` (+ plan + cache save) over a ~3000-file tree.

Usage: .venv/bin/python scripts/bench_io.py [--delay-ms 2]   (tmp dir only, nothing outside is touched)
"""

from __future__ import annotations

import argparse
import collections
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cleanname.core.config import Settings  # noqa: E402
from cleanname.core.models import Mode  # noqa: E402
from cleanname.core.session import Session  # noqa: E402

PATCHED = ("stat", "lstat", "scandir", "listdir", "access", "readlink")


def build_tree(root: Path, shows: int = 40, movies: int = 40) -> int:
    n = 0
    for s in range(shows):
        for season in (1, 2):
            folder = root / f"Show.Number.{s}.S0{season}.1080p.WEB-DL.x264-GRP"
            folder.mkdir(parents=True, exist_ok=True)
            for e in range(1, 16):
                for ext in ("mkv", "srt"):
                    (folder / f"Show.Number.{s}.S0{season}E{e:02d}.1080p.WEB-DL.x264-GRP.{ext}").write_bytes(b"x")
                    n += 1
    for m in range(movies):
        folder = root / f"Movie.Title.{m}.{1980 + m}.1080p.BluRay.x264-GRP"
        folder.mkdir(parents=True, exist_ok=True)
        for ext in ("mkv", "nfo", "srt"):
            (folder / f"Movie.Title.{m}.{1980 + m}.1080p.BluRay.x264-GRP.{ext}").write_bytes(b"x")
            n += 1
    return n


class Counter:
    def __init__(self, delay: float) -> None:
        self.delay = delay
        self.by_func: collections.Counter[str] = collections.Counter()
        self.by_site: collections.Counter[str] = collections.Counter()
        self._orig = {n: getattr(os, n) for n in PATCHED}

    def _wrap(self, name: str):
        orig = self._orig[name]

        def call(*a, **k):
            self.by_func[name] += 1
            f = sys._getframe(1)
            while f is not None and "cleanname" not in f.f_code.co_filename:
                f = f.f_back
            if f is not None:
                self.by_site[f"{Path(f.f_code.co_filename).name}:{f.f_code.co_name}"] += 1
            if self.delay:
                time.sleep(self.delay)
            return orig(*a, **k)
        return call

    def __enter__(self):
        for n in PATCHED:
            setattr(os, n, self._wrap(n))
        return self

    def __exit__(self, *exc) -> None:
        for n, f in self._orig.items():
            setattr(os, n, f)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--delay-ms", type=float, default=0)
    ap.add_argument("--top", type=int, default=12)
    args = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        os.environ["CLEANNAME_HOME"] = str(base / "home")  # the analysis cache never goes to the real home
        root = base / "nas"
        root.mkdir()
        files = build_tree(root)
        session = Session(Settings(), Mode.PLEX, settings_file=base / "settings.json")
        session.set_bookmarks([root])
        with Counter(args.delay_ms / 1000) as c:
            t0 = time.perf_counter()
            result = session.verify()
            session.refresh_plan(use_scan_listing=True)
            session.save_analysis_cache([str(root)])
            dt = time.perf_counter() - t0
        items = max(len(session.items), 1)
        total = sum(c.by_func.values())
        print(f"files={files} items={len(session.items)} added={len(result.added)} time={dt:.2f}s")
        print(f"TOTAL syscalls={total} per item={total / items:.2f}  {dict(c.by_func)}")
        for site, n in c.by_site.most_common(args.top):
            print(f"  {n:7d}  {n / items:6.2f}/item  {site}")


if __name__ == "__main__":
    main()
