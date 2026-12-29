"""Update check against the GitHub releases, and installation on the user's consent (no Qt here)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from cleanname.core.config import logs_dir

log = logging.getLogger(__name__)

REPO = "fazerofgod/CleanName"  # same as packaging/app.conf
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
SUMS = "SHA256SUMS.txt"
_HEADERS = {"Accept": "application/vnd.github+json", "User-Agent": "CleanName-updater"}

# waits for the app to quit, swaps the bundle (the old one comes back on any failure), reopens it
_INSTALL_SCRIPT = """#!/bin/bash
pid="$1"; app="$2"; mnt="$3"; work="$4"
backup="${app%.app}.previous-$pid.app"
while kill -0 "$pid" 2>/dev/null; do sleep 0.5; done
if mv "$app" "$backup"; then
  if ditto "$mnt/CleanName.app" "$app" && codesign --verify --deep --strict "$app"; then
    xattr -dr com.apple.quarantine "$app" 2>/dev/null
    rm -rf "$backup"
  else
    echo "update failed: restoring the previous version"
    rm -rf "$app"
    mv "$backup" "$app"
  fi
fi
hdiutil detach "$mnt" -quiet || hdiutil detach "$mnt" -force -quiet
open "$app"
rm -rf "$work"
"""


class Release(NamedTuple):
    version: str
    url: str
    assets: dict[str, str]  # name -> download URL


class UpdateError(Exception):
    """An installation that stopped; the message is shown to the user."""


def _open(url: str, timeout: float, headers: dict[str, str] | None = None,
          *handlers: urllib.request.BaseHandler):  # noqa: ANN202
    context = ssl.create_default_context()
    if os.path.exists("/etc/ssl/cert.pem"):  # a frozen or python.org interpreter may have no CA store
        context.load_verify_locations("/etc/ssl/cert.pem")
    request = urllib.request.Request(url, headers=headers or _HEADERS)
    if handlers:
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), *handlers)
        return opener.open(request, timeout=timeout)
    return urllib.request.urlopen(request, timeout=timeout, context=context)


def latest_release(timeout: float = 5) -> Release | None:
    """The latest published release; None on any network, HTTP or format error (no release: 404)."""
    try:
        with _open(LATEST_URL, timeout) as response:
            data = json.load(response)
        return Release(str(data["tag_name"]).removeprefix("v"), str(data["html_url"]),
                       {str(a["name"]): str(a["browser_download_url"]) for a in data["assets"]})
    except Exception as exc:  # noqa: BLE001 - an update check never disturbs the app
        log.info("update check failed: %s", exc)
        return None


def is_newer(remote: str, local: str) -> bool:
    """Is ``remote`` (strictly ``X.Y.Z``: a pre-release never is) above ``local``?"""
    new = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", remote)
    old = re.match(r"v?(\d+)\.(\d+)\.(\d+)", local)
    return bool(new and old) and tuple(map(int, new.groups())) > tuple(map(int, old.groups()))


def _download(url: str, target: Path, progress: Callable[[int, int], None] | None,
              cancel: threading.Event | None) -> None:
    with _open(url, 30) as response, open(target, "wb") as out:
        total, done = int(response.headers.get("Content-Length") or 0), 0
        while chunk := response.read(1 << 18):
            if cancel is not None and cancel.is_set():
                raise UpdateError("Update cancelled.")
            out.write(chunk)
            done += len(chunk)
            if progress is not None:
                progress(done, total)


def _bundle() -> Path:
    return Path(sys.executable).resolve().parents[2]  # CleanName.app/Contents/MacOS/x


def install_frozen(release: Release, progress: Callable[[int, int], None] | None = None,
                   cancel: threading.Event | None = None) -> bool:
    """Download and verify the .dmg of this architecture, then leave a detached script that replaces
    the running app once it quits. True: quit now. False: the app cannot be replaced where it is,
    the .dmg was opened in Finder instead. Raises :class:`UpdateError` (or OSError)."""
    arch = "arm64" if platform.machine() == "arm64" else "x86_64"
    name = f"CleanName-v{release.version}-{arch}.dmg"
    if name not in release.assets or SUMS not in release.assets:
        raise UpdateError(f"This release has no {name} with its checksums.")
    work = Path(tempfile.mkdtemp(prefix="cleanname-update-"))
    dmg = work / name
    keep = False
    try:
        _download(release.assets[SUMS], work / SUMS, None, cancel)
        _download(release.assets[name], dmg, progress, cancel)
        expected = {p[1].lstrip("*"): p[0].lower() for line in (work / SUMS).read_text().splitlines()
                    if len(p := line.split()) == 2}.get(name)
        with open(dmg, "rb") as fh:
            actual = hashlib.file_digest(fh, "sha256").hexdigest()
        if actual != expected:
            raise UpdateError("The downloaded file does not match its checksum: nothing was installed.")
        app = _bundle()
        if app.suffix != ".app" or not os.access(app.parent, os.W_OK):
            subprocess.run(["open", str(dmg)], check=False)
            keep = True
            return False
        mount = work / "mnt"
        mount.mkdir()
        attached = subprocess.run(["hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint",
                                   str(mount), str(dmg)], capture_output=True, check=False)
        if attached.returncode != 0:
            raise UpdateError("The disk image could not be opened.")
        script = work / "install.sh"
        script.write_text(_INSTALL_SCRIPT)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI", "_MEI"))}
        logs_dir().mkdir(parents=True, exist_ok=True)
        with open(logs_dir() / "update.log", "ab") as out:
            subprocess.Popen(["/bin/bash", str(script), str(os.getpid()), str(app), str(mount), str(work)],
                             start_new_session=True, env=env, stdin=subprocess.DEVNULL,
                             stdout=out, stderr=out)
        keep = True
        return True
    finally:
        if not keep:
            shutil.rmtree(work, ignore_errors=True)


def source_root() -> Path:
    return Path(__file__).resolve().parents[3]


def update_source(repo_root: Path) -> tuple[bool, str]:
    """Fast-forward a clean checkout: (updated, message). Anything unusual changes nothing."""
    manual = "Run “git pull” yourself in the CleanName folder."

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(repo_root), *args], capture_output=True, text=True,
                              check=True, timeout=120,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}).stdout.strip()

    try:
        if git("status", "--porcelain"):
            return False, f"The folder has local changes. {manual}"
        git("rev-parse", "--abbrev-ref", "@{upstream}")
        old = git("rev-parse", "HEAD")
        git("fetch", "--tags")
        git("pull", "--ff-only")
        if git("rev-parse", "HEAD") == old:
            return False, f"The current branch has nothing new. {manual}"
        if "pyproject.toml" in git("diff", "--name-only", old, "HEAD").splitlines():
            subprocess.run([sys.executable, "-m", "pip", "install", "-e", str(repo_root)],
                           capture_output=True, check=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("source update failed: %s %s", exc, getattr(exc, "stderr", ""))
        return False, f"The update could not be completed. {manual}"
    return True, "CleanName was updated."
