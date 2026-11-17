#!/bin/bash
# Construit dist/CleanName.app (PyInstaller) puis vérifie le binaire avec --self-test.
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"
PY="$ROOT/.venv/bin/python"

if [ ! -x "$PY" ]; then
  echo "[build] Environnement absent : lancez d'abord ./run.sh --setup-only" >&2
  exit 1
fi

if ! "$PY" -m PyInstaller --version >/dev/null 2>&1; then
  echo "[build] Installation de pyinstaller dans le venv…"
  "$PY" -m pip install -q "pyinstaller>=6.10"
fi

if [ ! -f packaging/CleanName.icns ]; then
  echo "[build] Génération de l'icône…"
  QT_QPA_PLATFORM=offscreen "$PY" scripts/make_icon.py
fi

echo "[build] Construction de dist/CleanName.app…"
"$PY" -m PyInstaller --noconfirm --clean \
  --distpath "$ROOT/dist" --workpath "$ROOT/build/pyinstaller" \
  packaging/CleanName.spec

APP="$ROOT/dist/CleanName.app"
echo "[build] Taille : $(du -sh "$APP" | cut -f1)"
echo "[build] Self-test…"
"$APP/Contents/MacOS/CleanName" --self-test
echo "[build] OK : $APP"
