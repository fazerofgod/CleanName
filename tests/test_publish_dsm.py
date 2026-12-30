"""packaging/publish_dsm.py: the page read by Package Center (no network)."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _publisher():
    spec = importlib.util.spec_from_file_location("publish_dsm", ROOT / "packaging" / "publish_dsm.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_site_describes_the_package(tmp_path: Path) -> None:
    publisher = _publisher()
    info = (ROOT / "packaging/dsm/INFO.in").read_text(encoding="utf-8").replace("@VERSION@", "1.2.3-0004")
    assert 'silent_upgrade="yes"' in info  # without it DSM refuses the automatic update
    spk = tmp_path / "CleanName.spk"
    with tarfile.open(spk, "w") as tar:
        member = tarfile.TarInfo("INFO")
        member.size = len(info.encode())
        tar.addfile(member, io.BytesIO(info.encode()))
    site = tmp_path / "site"
    site.mkdir()
    data = publisher.feed(spk, "https://example.org/CleanName.spk", "https://example.org", "https://example.org/src")
    publisher.write_site(site, {"x86_64": data}, "https://example.org", "https://example.org/src")
    entry = json.loads((site / "x86_64/index.json").read_text(encoding="utf-8"))["packages"][0]
    assert (entry["package"], entry["version"]) == ("CleanName", "1.2.3-0004")
    assert entry["sha256"] == hashlib.sha256(spk.read_bytes()).hexdigest() and entry["size"] == spk.stat().st_size
    assert (site / "icon-256.png").is_file() and (site / ".nojekyll").exists()


def test_versions_are_compared_as_numbers() -> None:
    key = _publisher().version_key
    assert key("0.10.0-0001") > key("0.9.0-0500") and key("0.5.0-0100") > key("0.5.0-0099")
