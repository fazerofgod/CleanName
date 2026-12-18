# -*- mode: python ; coding: utf-8 -*-
# Spec PyInstaller de CleanName (application fenêtrée), arch = celle du processus (arm64, ou x86_64 sous Rosetta).
# Utilisation : packaging/build_app.sh [--intel] (ou : pyinstaller --noconfirm packaging/CleanName.spec)
import os
import platform
import re
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
VERSION = re.search(r'__version__\s*=\s*"([^"]+)"', (ROOT / "src/cleanname/__init__.py").read_text()).group(1)
ICON = str(ROOT / "packaging" / "CleanName.icns")

# guessit/babelfish/rebulk embarquent des fichiers de données (config, langues, pays).
datas = [(ICON, ".")]
hiddenimports = collect_submodules("cleanname")
for package in ("guessit", "babelfish", "rebulk"):
    datas += collect_data_files(package)
    hiddenimports += collect_submodules(package)

a = Analysis(
    [str(ROOT / "src/cleanname/__main__.py")],
    pathex=[str(ROOT / "src")],
    datas=datas,
    hiddenimports=hiddenimports,
    # neurelease est exclu : la licence de ses poids n'est pas précisée.
    excludes=["neurelease", "tkinter", "pytest", "pytestqt"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="CleanName",
    console=False,
    target_arch=platform.machine(),
    icon=ICON,
)
coll = COLLECT(exe, a.binaries, a.datas, name="CleanName")
app = BUNDLE(
    coll,
    name="CleanName.app",
    icon=ICON,
    bundle_identifier="local.cleanname",
    version=VERSION,
    info_plist={
        "CFBundleName": "CleanName",
        "CFBundleDisplayName": "CleanName",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": os.environ.get("MIN_OS", "26.0"),
    },
)
