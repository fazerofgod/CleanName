"""packaging/build_spk.py with a tiny fake interpreter and dependency folder (no network)."""

from __future__ import annotations

import importlib.util
import io
import json
import re
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _builder():
    spec = importlib.util.spec_from_file_location("build_spk", ROOT / "packaging" / "build_spk.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_python(path: Path) -> Path:
    with tarfile.open(path, "w:gz") as tar:
        for name, mode in (("python/bin/python3.12", 0o775), ("python/lib/python3.12/os.py", 0o664),
                           ("python/lib/python3.12/test/t.py", 0o644), ("python/include/x.h", 0o644),
                           ("python/lib/python3.12/site-packages/pip/a.py", 0o644)):
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.uid = 1, mode, 501
            tar.addfile(info, io.BytesIO(b"x"))
        link = tarfile.TarInfo("python/bin/python3")
        link.type, link.linkname = tarfile.SYMTYPE, "python3.12"
        tar.addfile(link)
    return path


def test_package(tmp_path: Path) -> None:
    deps = tmp_path / "deps"
    for name in ("guessit/config/options.json", "bin/guessit", "guessit/__pycache__/a.pyc", "guessit/._a"):
        (deps / name).parent.mkdir(parents=True, exist_ok=True)
        (deps / name).write_text("x")
    spk = _builder().build("armv8", version="1.2.3-0004", python_tar=_fake_python(tmp_path / "py.tar.gz"),
                           deps=deps, out_dir=tmp_path / "dist")
    assert spk.name == "CleanName-1.2.3-0004-armv8.spk"
    with tarfile.open(spk, "r:") as outer:
        members = {m.name: m for m in outer}
        assert {"INFO", "package.tgz", "scripts/start-stop-status", "scripts/postinst", "conf/privilege",
                "PACKAGE_ICON.PNG", "PACKAGE_ICON_256.PNG"} <= set(members)
        assert all(m.mode == 0o755 for m in members.values() if m.name.startswith("scripts/"))
        info = outer.extractfile("INFO").read().decode()
        assert 'version="1.2.3-0004"' in info and 'arch="armv8"' in info
        assert not re.search(r"@[A-Z]+@", info)
        json.loads(outer.extractfile("conf/privilege").read())
        payload = io.BytesIO(outer.extractfile("package.tgz").read())
    with tarfile.open(fileobj=payload, mode="r:gz") as inner:
        files = {m.name: m for m in inner}
        config = json.loads(inner.extractfile("ui/config").read())
        script = inner.extractfile("ui/cleanname-1.2.3-0004.js").read().decode()
    assert '"CleanName 1.2.3-0004"' in script and "@VERSION@" not in script
    assert list(config) == ["cleanname-1.2.3-0004.js"] and f"ui/{next(iter(config))}" in files
    assert all(m.uid == m.gid == 0 for m in [*members.values(), *files.values()])
    assert files["ui/api.cgi"].mode == files["python/bin/python3.12"].mode == 0o755
    assert files["python/lib/python3.12/os.py"].mode == 0o644
    assert files["python/bin/python3"].linkname == "python3.12"
    assert {"lib/guessit/config/options.json", "lib/cleanname/dsm/service.py",
            "lib/cleanname/core/fsops.py"} <= set(files)
    banned = ("lib/cleanname/ui", "PySide6", "__pycache__", "/._", "lib/bin", "python/include",
              "/test/", "site-packages/pip")
    assert not [n for n in files for b in banned if b in n]
