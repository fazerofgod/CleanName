#!/usr/bin/env python3
"""Publie la version Synology sur GitHub : le NAS la voit ensuite dans le Centre de paquets.

Usage : python3 packaging/publish_dsm.py [--dry-run]

Étapes : vérifications, tests DSM, construction des deux .spk, confirmation, release GitHub « dsm-v<version> »
(jamais « latest » : l'app Mac lit cette étiquette pour ses propres mises à jour), contrôle du téléchargement,
puis la page que lit le Centre de paquets (branche gh-pages). Cette page change en dernier : un échec avant elle
ne touche aucun NAS. --dry-run s'arrête avant toute mise en ligne et montre ce qui serait publié.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FEED_BRANCH = "gh-pages"
ICON = ROOT / "packaging" / "dsm" / "ui" / "images" / "icon_256.png"


def run(*command: str | Path, cwd: Path = ROOT, check: bool = True) -> str:
    done = subprocess.run([str(c) for c in command], cwd=cwd, capture_output=True, text=True, check=False)
    if check and done.returncode:
        sys.exit(f"Erreur : {' '.join(map(str, command[:3]))}… : {done.stderr.strip() or done.stdout.strip()}")
    return done.stdout.strip() if done.returncode == 0 else ""


def version_key(version: str) -> tuple[int, ...]:
    """Comparable form of ``X.Y.Z-NNNN``, compared number by number as DSM does."""
    return tuple(int(n) for n in re.findall(r"\d+", version))


def spk_info(spk: Path) -> dict[str, str]:
    with tarfile.open(spk) as tar:
        text = tar.extractfile("INFO").read().decode("utf-8")
    return dict(re.findall(r'^(\w+)="(.*)"$', text, re.MULTILINE))


def feed(spk: Path, link: str, base_url: str, home_url: str) -> dict:
    """What Package Center reads for one architecture."""
    info, data = spk_info(spk), spk.read_bytes()
    return {"packages": [{
        "package": info["package"], "version": info["version"], "dname": info["displayname"],
        "desc": info["description"], "maintainer": info["maintainer"], "maintainer_url": home_url,
        "distributor": info["maintainer"], "distributor_url": home_url,
        "thumbnail": [f"{base_url}/icon-256.png"], "link": link,
        "md5": hashlib.md5(data, usedforsecurity=False).hexdigest(), "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data), "qinst": True, "qstart": True, "qupgrade": True, "start": True,
        "thirdparty": True, "beta": False,
    }]}


def write_site(site: Path, feeds: dict[str, dict], base_url: str, home_url: str) -> None:
    for arch, data in feeds.items():
        (site / arch).mkdir(exist_ok=True)
        (site / arch / "index.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    shutil.copyfile(ICON, site / "icon-256.png")
    (site / ".nojekyll").touch()
    rows = "".join(f"<li><code>{base_url}/{arch}/</code></li>" for arch in feeds)
    (site / "index.html").write_text(
        "<!doctype html><meta charset=\"utf-8\"><title>CleanName for Synology</title>"
        "<h1>CleanName for Synology DSM 7</h1><p>Package Center &gt; Settings &gt; Package Sources &gt; Add "
        f"(x86_64: Intel or AMD, armv8: 64-bit ARM):</p><ul>{rows}</ul><p><a href=\"{home_url}\">Source</a></p>\n",
        encoding="utf-8")


def published_version() -> str:
    """Version offered to the NAS today, "" before the first publication."""
    if not run("git", "ls-remote", "--heads", "origin", FEED_BRANCH):
        return ""
    run("git", "fetch", "--quiet", "origin", FEED_BRANCH)
    text = run("git", "show", "FETCH_HEAD:x86_64/index.json")
    return json.loads(text)["packages"][0]["version"]


def check_sources(repo: str) -> str:
    """The commit to publish: clean and already on GitHub, so that the package matches public code."""
    if repo.lower() not in run("git", "remote", "get-url", "origin").lower():
        sys.exit(f"Erreur : le remote « origin » n'est pas {repo}.")
    if run("git", "status", "--porcelain"):
        sys.exit("Erreur : des modifications ne sont pas commitées. Commitez et poussez d'abord.")
    run("git", "fetch", "--quiet", "origin")
    commit = run("git", "rev-parse", "HEAD")
    if not run("git", "branch", "--remotes", "--contains", commit):
        sys.exit("Erreur : le commit actuel n'est pas sur GitHub. Poussez d'abord.")
    return commit


def push_site(repo: str, feeds: dict[str, dict], base_url: str, home_url: str, version: str) -> None:
    exists = bool(run("git", "ls-remote", "--heads", "origin", FEED_BRANCH))
    with tempfile.TemporaryDirectory() as tmp:
        site = Path(tmp) / "site"
        if exists:
            run("git", "clone", "--quiet", "--depth=1", "--branch", FEED_BRANCH, run(
                "git", "remote", "get-url", "origin"), site)
        else:
            run("git", "init", "--quiet", "--initial-branch", FEED_BRANCH, site)
            run("git", "remote", "add", "origin", run("git", "remote", "get-url", "origin"), cwd=site)
        for key in ("user.name", "user.email"):  # the identity of this repository, when it has its own
            if value := run("git", "config", key, check=False):
                run("git", "config", key, value, cwd=site)
        write_site(site, feeds, base_url, home_url)
        run("git", "add", "-A", cwd=site)
        run("git", "commit", "--quiet", "-m", f"CleanName {version}", cwd=site)
        run("git", "push", "--quiet", "origin", FEED_BRANCH, cwd=site)
    if not run("gh", "api", f"repos/{repo}/pages", check=False):
        run("gh", "api", "-X", "POST", f"repos/{repo}/pages", "-f", f"source[branch]={FEED_BRANCH}",
            "-f", "source[path]=/")


def download_sha256(link: str) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "package.spk"
        run("curl", "--fail", "--location", "--silent", "--show-error", "--retry", "3", "--output", target, link)
        return hashlib.sha256(target.read_bytes()).hexdigest()


def wait_online(url: str, version: str, minutes: int = 5) -> bool:
    for _ in range(minutes * 6):
        if version in run("curl", "--fail", "--location", "--silent", f"{url}?t={time.time()}", check=False):
            return True
        time.sleep(10)
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="construit et montre, sans rien mettre en ligne")
    args = parser.parse_args()

    repo = re.search(r'^REPO="([^"]+)"', (ROOT / "packaging/app.conf").read_text(encoding="utf-8"), re.M)[1]
    owner, name = repo.split("/")
    base_url, home_url = f"https://{owner.lower()}.github.io/{name}", f"https://github.com/{repo}"
    if not args.dry_run:
        run("gh", "auth", "status")
        commit = check_sources(repo)
    previous = published_version()

    python = ROOT / ".venv/bin/python"
    if not python.exists():
        python = Path(sys.executable)
    print("==> Tests")
    if subprocess.run([python, "-m", "pytest", "-q", *sorted((ROOT / "tests").glob("test_dsm_*.py")),
                       ROOT / "tests/test_build_spk.py", ROOT / "tests/test_publish_dsm.py"],
                      cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, check=False).returncode:
        sys.exit("Erreur : les tests échouent, rien n'a été publié.")
    print("==> Construction")
    built = subprocess.run([sys.executable, ROOT / "packaging/build_spk.py"], stdout=subprocess.PIPE, text=True,
                           check=False)
    if built.returncode:
        sys.exit("Erreur : la construction a échoué, rien n'a été publié.")
    packages = {spk_info(p)["arch"]: p for p in map(Path, re.findall(r"^(.+\.spk) \(", built.stdout, re.M))}
    version = spk_info(packages["x86_64"])["version"]
    if previous and version_key(version) <= version_key(previous):
        sys.exit(f"Erreur : {version} n'est pas plus récente que la version déjà publiée ({previous}).")

    tag = f"dsm-v{version}"
    feeds = {arch: feed(spk, f"{home_url}/releases/download/{tag}/{spk.name}", base_url, home_url)
             for arch, spk in packages.items()}
    print(f"\nVersion       : {version} (en ligne : {previous or 'aucune'})\nRelease       : {home_url}/releases/tag/{tag}")
    for arch in feeds:
        print(f"Source NAS    : {base_url}/{arch}/")
    if args.dry_run:
        print(json.dumps(feeds["x86_64"], indent=2))
        print("(--dry-run) Rien n'a été mis en ligne.")
        return
    print("Les NAS en mise à jour automatique installeront cette version sans autre question.")
    if input("Publier ? (o/N) ").strip().lower() not in ("o", "y"):
        sys.exit("Annulé.")

    if run("gh", "release", "view", tag, "--repo", repo, check=False):  # an earlier try stopped after this step
        run("gh", "release", "upload", tag, *packages.values(), "--repo", repo, "--clobber")
        run("gh", "release", "edit", tag, "--repo", repo, "--draft=false", "--latest=false")
    else:
        run("gh", "release", "create", tag, *packages.values(), "--repo", repo, "--target", commit,
            "--title", f"CleanName {version} (Synology)", "--latest=false", "--notes",
            f"CleanName pour Synology DSM 7. Source de paquets : {base_url}/x86_64/ (Intel, AMD) "
            f"ou {base_url}/armv8/ (ARM 64 bits).")
    for data in feeds.values():
        entry = data["packages"][0]
        if download_sha256(entry["link"]) != entry["sha256"]:
            sys.exit(f"Erreur : {entry['link']} ne correspond pas au fichier construit. Les NAS ne voient rien : relancez.")
    push_site(repo, feeds, base_url, home_url, version)
    print("Publié. GitHub met la page en ligne (quelques minutes au plus)…")
    if not wait_online(f"{base_url}/x86_64/", version):
        sys.exit(f"La page ne montre pas encore {version} : revérifiez plus tard {base_url}/x86_64/")
    print(f"✅ {version} est visible par les NAS.")


if __name__ == "__main__":
    main()
