#!/usr/bin/env bash
# Double-clic : construit les paquets Synology DSM 7 (.spk) dans dist/.
#   CleanName-<version>-x86_64.spk : NAS à processeur Intel ou AMD
#   CleanName-<version>-armv8.spk  : NAS à processeur ARM 64 bits
# Prérequis : un Python 3.12 ou plus récent avec pip ; Internet au premier lancement.
# Options transmises à packaging/build_spk.py : x86_64, armv8, --build N
cd "$(dirname "$0")" || exit 1
pause() { read -r -p "Appuyez sur Entrée pour fermer…" _; }

python=""
for candidate in python3.14 python3.13 python3.12 python3 \
    /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  if "$candidate" -c 'import sys, pip; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
    python="$candidate"
    break
  fi
done
if [[ -z "$python" ]]; then
  echo "❌ Python 3.12 (ou plus récent) avec pip est introuvable : https://www.python.org/downloads/macos/"
  pause; exit 1
fi

"$python" packaging/build_spk.py "$@"
status=$?
echo
if [[ $status -eq 0 ]]; then
  echo "✅ Paquets prêts dans dist/ :"
  echo "   …-x86_64.spk : NAS à processeur Intel ou AMD"
  echo "   …-armv8.spk  : NAS à processeur ARM 64 bits"
  echo "   Installation : DSM > Centre de paquets > Installation manuelle."
  open dist 2>/dev/null || true
else
  echo "❌ Échec (code $status), détails ci-dessus."
fi
pause
exit $status
