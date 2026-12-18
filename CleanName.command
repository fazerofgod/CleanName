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
# Runs the source tree directly (nothing to rebuild after a change): show which revision is launched.
if command -v git >/dev/null 2>&1 && REV=$(git log -1 --format='%h %s' 2>/dev/null); then
  [ -n "$(git status --porcelain --untracked-files=no 2>/dev/null)" ] && REV="$REV (+ modifications locales)"
  echo "Version source : $REV" | tee -a "$LOG_FILE"
fi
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

# Normal quit: close this Terminal window (found by its tty). The closer is detached from the
# terminal (setsid) so Terminal does not ask to terminate a running process.
TTY_NAME=$(tty 2>/dev/null)
if [ -n "$TTY_NAME" ] && [ "$TERM_PROGRAM" = "Apple_Terminal" ]; then
  CLOSE_SCRIPT="tell application \"Terminal\" to close (every window whose tty of selected tab is \"$TTY_NAME\") saving no"
  perl -MPOSIX -e 'POSIX::setsid(); select(undef, undef, undef, 0.4); exec "osascript", "-e", $ARGV[0]' \
    "$CLOSE_SCRIPT" </dev/null >/dev/null 2>&1 &
fi
exit 0
