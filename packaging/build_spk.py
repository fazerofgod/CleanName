#!/usr/bin/env python3
"""Build the Synology DSM 7 packages: ``python3 packaging/build_spk.py [x86_64|armv8 ...]``."""

from __future__ import annotations

import argparse
import hashlib
import io
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DSM = ROOT / "packaging" / "dsm"
CACHE = ROOT / "build" / "dsm-cache"

PYTHON_URL = "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/"
PYTHONS = {  # arch -> (file name, SHA-256)
    "x86_64": ("cpython-3.12.16+20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz",
               "482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad"),
    "armv8": ("cpython-3.12.16+20261215-aarch64-unknown-linux-gnu-install_only_stripped.tar.gz",
              "377068f63325422b75679c9c1b3f9a73d5630ea545b289cfe4bc6b969dfd1c20"),
}
_PYTHON_SKIP = re.compile(
    r"python/(include|share|lib/python3\.12/(test|idlelib|tkinter|turtledemo|ensurepip|site-packages/pip))"
    r"(/|$)")


def project() -> dict:
    with open(ROOT / "pyproject.toml", "rb") as f:
        return tomllib.load(f)["project"]


def fetch_python(arch: str) -> Path:
    """The pinned interpreter archive of ``arch``, downloaded once, checksum verified every time."""
    name, digest = PYTHONS[arch]
    path = CACHE / name
    if not path.is_file():
        CACHE.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(name + ".part")
        print(f"Downloading {name}")
        # curl rather than urllib: a python.org macOS install may lack the CA certificates.
        subprocess.run(["curl", "--fail", "--location", "--silent", "--show-error",
                        "--output", str(partial), PYTHON_URL + name.replace("+", "%2B")], check=True)
        partial.replace(path)
    with open(path, "rb") as f:
        actual = hashlib.file_digest(f, "sha256").hexdigest()
    if actual != digest:
        sys.exit(f"SHA-256 mismatch for {path} (got {actual}); delete it and retry")
    return path


def install_dependencies(target: Path) -> None:
    """The runtime dependencies except Qt, as pure Python (shared by every architecture)."""
    wanted = [d for d in project()["dependencies"] if not d.startswith("PySide6")]
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--target", str(target),
                    "--only-binary=:all:", "--platform", "any", "--implementation", "py",
                    "--abi", "none", "--python-version", "3.12", *wanted], check=True)
    native = [p.name for p in target.rglob("*") if p.suffix in (".so", ".dylib", ".pyd")]
    if native:
        sys.exit(f"native code in the dependencies, the package would not run on the NAS: {native}")


def _entry(name: str, mode: int, size: int = 0, kind: bytes = tarfile.REGTYPE) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.mode, info.size, info.type = mode, size, kind
    info.uname = info.gname = "root"
    info.mtime = int(time.time())
    return info


def _add(tar: tarfile.TarFile, name: str, data: bytes, mode: int = 0o644) -> int:
    tar.addfile(_entry(name, mode, len(data)), io.BytesIO(data))
    return len(data)


def _add_tree(tar: tarfile.TarFile, source: Path, name: str, skip: tuple[str, ...] = ()) -> int:
    """Add ``source`` as ``name``; ``skip``: entries left out at the top level. Return the file bytes."""
    tar.addfile(_entry(name, 0o755, kind=tarfile.DIRTYPE))
    total = 0
    for path in sorted(source.iterdir()):
        if path.name in skip or path.name in ("__pycache__", ".DS_Store") or path.name.startswith("._"):
            continue
        if path.is_dir():
            total += _add_tree(tar, path, f"{name}/{path.name}")
        else:
            total += _add(tar, f"{name}/{path.name}", path.read_bytes())
    return total


def _add_python(tar: tarfile.TarFile, archive: Path) -> int:
    # Member by member, never extracted: macOS is case-insensitive and would merge files.
    total = 0
    with tarfile.open(archive, "r:gz") as source:
        for member in source:
            if not member.name.startswith("python") or _PYTHON_SKIP.match(member.name):
                continue
            data = source.extractfile(member) if member.isreg() else None
            member.uid = member.gid = 0
            member.uname = member.gname = "root"
            member.pax_headers = {}
            if not member.issym():
                member.mode = 0o755 if member.isdir() or member.mode & 0o111 else 0o644
            tar.addfile(member, data)
            total += member.size
    return total


def build(arch: str, *, version: str, python_tar: Path, deps: Path, out_dir: Path) -> Path:
    """Write ``CleanName-<version>-<arch>.spk`` (``version`` is X.Y.Z-NNNN) and return its path."""
    js_name = f"cleanname-{version}.js"
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w:gz", format=tarfile.GNU_FORMAT) as tar:
        size = _add_python(tar, python_tar)
        size += _add_tree(tar, deps, "lib", skip=("bin",))
        tar.addfile(_entry("lib/cleanname", 0o755, kind=tarfile.DIRTYPE))
        for path in sorted((ROOT / "src" / "cleanname").iterdir()):
            if path.name in ("ui", "__pycache__", ".DS_Store") or path.name.startswith("._"):
                continue
            if path.is_dir():
                size += _add_tree(tar, path, f"lib/cleanname/{path.name}")
            else:
                size += _add(tar, f"lib/cleanname/{path.name}", path.read_bytes())
        for folder in ("ui", "ui/images"):
            tar.addfile(_entry(folder, 0o755, kind=tarfile.DIRTYPE))
        config = (DSM / "ui" / "config").read_text(encoding="utf-8").replace("@JS@", js_name)
        size += _add(tar, "ui/config", config.encode())
        size += _add(tar, "ui/api.cgi", (DSM / "ui" / "api.cgi").read_bytes(), 0o755)
        script = (DSM / "ui" / "cleanname.js").read_text(encoding="utf-8").replace("@VERSION@", version)
        size += _add(tar, f"ui/{js_name}", script.encode())
        for icon in sorted((DSM / "ui" / "images").glob("icon_*.png")):
            size += _add(tar, f"ui/images/{icon.name}", icon.read_bytes())

    info = (DSM / "INFO.in").read_text(encoding="utf-8")
    for key, value in (("VERSION", version), ("ARCH", arch), ("EXTRACTSIZE", str(size // 1024 + 1))):
        info = info.replace(f"@{key}@", value)

    out_dir.mkdir(parents=True, exist_ok=True)
    spk = out_dir / f"CleanName-{version}-{arch}.spk"
    partial = spk.with_name(spk.name + ".part")
    with tarfile.open(partial, "w", format=tarfile.USTAR_FORMAT) as tar:
        _add(tar, "INFO", info.encode())
        _add(tar, "package.tgz", payload.getvalue())
        for folder, mode in (("scripts", 0o755), ("conf", 0o644)):
            tar.addfile(_entry(folder, 0o755, kind=tarfile.DIRTYPE))
            for path in sorted((DSM / folder).iterdir()):
                if not path.name.startswith("."):
                    _add(tar, f"{folder}/{path.name}", path.read_bytes(), mode)
        _add(tar, "PACKAGE_ICON.PNG", (DSM / "ui" / "images" / "icon_64.png").read_bytes())
        _add(tar, "PACKAGE_ICON_256.PNG", (DSM / "ui" / "images" / "icon_256.png").read_bytes())
    partial.replace(spk)
    return spk


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the CleanName packages for Synology DSM 7.")
    parser.add_argument("arch", nargs="*", help="x86_64 and/or armv8 (default: both)")
    parser.add_argument("--build", type=int, help="build number (default: git commit count)")
    args = parser.parse_args()
    unknown = [a for a in args.arch if a not in PYTHONS]
    if unknown:
        parser.error(f"unknown architecture: {', '.join(unknown)}")

    version = project()["version"]
    init = (ROOT / "src" / "cleanname" / "__init__.py").read_text(encoding="utf-8")
    if f'__version__ = "{version}"' not in init:
        sys.exit(f"src/cleanname/__init__.py does not match the version {version} of pyproject.toml")
    number = args.build
    if number is None:
        number = int(subprocess.run(["git", "rev-list", "--count", "HEAD"], cwd=ROOT, check=True,
                                    capture_output=True, text=True).stdout)

    archives = {arch: fetch_python(arch) for arch in args.arch or PYTHONS}
    with tempfile.TemporaryDirectory() as tmp:
        deps = Path(tmp) / "deps"
        install_dependencies(deps)
        for arch, archive in archives.items():
            spk = build(arch, version=f"{version}-{number:04d}", python_tar=archive, deps=deps,
                        out_dir=ROOT / "dist")
            print(f"{spk} ({spk.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
