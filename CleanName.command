#!/bin/bash
# CleanName launcher: double-click in Finder (runs in Terminal).
# Output is also appended to ~/Library/Logs/CleanName/launcher.log for diagnosis.

pause_and_exit() {
  echo
  read -n 1 -s -r -p "Appuyez sur une touche pour fermer cette fenêtre…"
  echo
  exit "$1"
}

cd "$(dirname "$0")" || {
  echo "Impossible d'accéder au dossier du projet CleanName."
  echo "Vérifiez que Terminal a accès au dossier Documents :"
  echo "Réglages Système › Confidentialité et sécurité › Fichiers et dossiers › Terminal."
  pause_and_exit 1
}

LOG_DIR="$HOME/Library/Logs/CleanName"
LOG_FILE="$LOG_DIR/launcher.log"
mkdir -p "$LOG_DIR" 2>/dev/null
echo "=== $(date '+%Y-%m-%d %H:%M:%S') : lancement depuis $(pwd) ===" >> "$LOG_FILE" 2>/dev/null

echo "CleanName : démarrage…"
echo
./run.sh "$@" 2>&1 | tee -a "$LOG_FILE"
code=${PIPESTATUS[0]}
echo "=== code de sortie : $code ===" >> "$LOG_FILE" 2>/dev/null

if [ "$code" -ne 0 ]; then
  echo
  echo "CleanName s'est arrêté avec le code $code."
  echo "Journal : $LOG_FILE"
  pause_and_exit "$code"
fi
exit 0
