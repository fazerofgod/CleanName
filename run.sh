#!/bin/bash
# Lance CleanName (prépare le venv et les dépendances si besoin).
set -euo pipefail

cd "$(dirname "$0")"
ROOT="$(pwd)"
VENV="$ROOT/.venv"
STAMP="$VENV/.cleanname-deps.sha256"

log() { printf "[CleanName] %s\n" "$1"; }

python_ok() {
  "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1
}

find_python() {
  local c
  for c in /opt/homebrew/bin/python3.15 python3.15 /opt/homebrew/bin/python3.14 python3.14 \
           python3.13 python3.12 python3; do
    if command -v "$c" >/dev/null 2>&1 && python_ok "$c"; then
      command -v "$c"
      return 0
    fi
  done
  return 1
}

SETUP_ONLY=0
RUN_TESTS=0
ARGS=()
for a in "$@"; do
  case "$a" in
    --setup-only) SETUP_ONLY=1 ;;
    --test) RUN_TESTS=1 ;;
    *) ARGS+=("$a") ;;
  esac
done

if [ ! -x "$VENV/bin/python" ] || ! python_ok "$VENV/bin/python"; then
  PY="$(find_python)" || {
    echo "[CleanName] Aucun Python >= 3.12 trouvé. Installez-le : brew install python" >&2
    exit 1
  }
  log "Création de l'environnement virtuel avec $PY"
  rm -rf "$VENV"
  "$PY" -m venv "$VENV"
  rm -f "$STAMP"
fi

CURRENT="$(shasum -a 256 pyproject.toml | cut -d' ' -f1)"
if [ ! -f "$STAMP" ] || [ "$(cat "$STAMP")" != "$CURRENT" ]; then
  log "Installation des dépendances (peut prendre un moment)..."
  "$VENV/bin/python" -m pip install --upgrade pip -q
  "$VENV/bin/python" -m pip install -e ".[dev]" -q
  echo "$CURRENT" > "$STAMP"
fi

if [ "$SETUP_ONLY" -eq 1 ]; then
  log "Environnement prêt."
  exit 0
fi

if [ "$RUN_TESTS" -eq 1 ]; then
  exec "$VENV/bin/pytest" -q
fi

export PYTHONFAULTHANDLER=1  # native crashes leave a Python stack on stderr
exec "$VENV/bin/python" -m cleanname ${ARGS[@]+"${ARGS[@]}"}
