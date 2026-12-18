#!/usr/bin/env bash
# Double-clic : commit + push git du projet (message tiré de CHANGELOG.md, section « [Non publié] »),
# puis propose, si packaging/app.conf définit REPO, de publier aussi une release GitHub.
# Refuse de committer des fichiers sensibles (.env*, *.p12, *.pem, *.key, credentials*, .claude/settings.local.json).
cd "$(dirname "$0")" || exit 1
pause() { read -r -p "Appuyez sur Entrée pour fermer…" _; }
end() { echo; if [ "$1" -eq 0 ]; then echo "✅ $2"; else echo "❌ $2"; fi; pause; exit "$1"; }

git rev-parse --git-dir >/dev/null 2>&1 || end 1 "Ce dossier n'est pas un dépôt git."
git add -A || end 1 "git add a échoué."

sensitive="$(git diff --cached --name-only | grep -E '(^|/)(\.env[^/]*|[^/]*\.(p12|pem|key)|credentials[^/]*)$|(^|/)\.claude/settings\.local\.json$')"
if [ -n "$sensitive" ]; then
  git reset -q
  echo "Fichiers sensibles détectés, rien n'a été committé :"; echo "$sensitive" | sed 's/^/  - /'
  end 1 "Retirez-les du projet ou ajoutez-les à .gitignore, puis relancez."
fi

if git diff --cached --quiet; then
  echo "Rien à committer."
else
  # Message : sections ### sous « ## [Non publié] » ; 1er titre = sujet, le reste = corps.
  notes="$(awk '/^## /{p=($0 ~ /^## \[Non publié\]/); next} p' CHANGELOG.md 2>/dev/null)"
  subject="$(printf '%s\n' "$notes" | sed -n 's/^### //p' | head -1)"
  if [ -n "$subject" ]; then
    body="$(printf '%s\n' "$notes" | awk -v s="### $subject" '!d && $0==s {d=1; next} 1' | sed '/./,$!d')"
    msg="$subject"; [ -n "$body" ] && msg="$subject"$'\n\n'"$body"
  else
    read -r -p "Message de commit : " msg
    [ -n "${msg// /}" ] || { git reset -q; end 1 "Message vide : commit annulé."; }
  fi
  git commit -q -m "$msg" || end 1 "git commit a échoué."
  echo "Commit créé : $(git log -1 --format=%s)"
fi

if git rev-parse --abbrev-ref '@{u}' >/dev/null 2>&1; then
  ahead="$(git rev-list --count '@{u}..HEAD')"
  [ "$ahead" -gt 0 ] || end 0 "Rien à pousser, tout est à jour."
  git push || end 1 "git push a échoué."
else
  git push -u origin HEAD || end 1 "git push a échoué (remote « origin » configuré ?)."
fi
echo "Poussé."

# Release GitHub (publish_release.sh committe/tague/pousse lui-même : l'arbre est propre ici).
repo="$( (source packaging/app.conf 2>/dev/null; printf '%s' "${REPO:-}") )"
if [ -n "$repo" ] && [ -f packaging/publish_release.sh ]; then
  read -r -p "Publier aussi une release GitHub ? (o/N) " rep
  if [[ "$rep" =~ ^[oOyY]$ ]]; then
    bash packaging/publish_release.sh "$@"; rc=$?
    [ $rc -eq 0 ] && end 0 "Commit, push et release terminés." || end $rc "La release n'a pas abouti (code $rc)."
  fi
fi
end 0 "Commit et push terminés."
