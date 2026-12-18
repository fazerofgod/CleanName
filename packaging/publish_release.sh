#!/usr/bin/env bash
# Publie une version complète sur GitHub (jamais lancé automatiquement).
# Usage : bash packaging/publish_release.sh [--beta] [--notes-file F] [--yes] [--dry-run]
#                                           [--skip-tests] [--skip-build] [--no-git]
# Pipeline : vérifications (gh, visibilité du dépôt, release existante, CHANGELOG, git) -> tests (~8 min)
#   -> build Apple Silicon puis Intel (packaging/build_app.sh) -> vérification des deux .dmg
#   -> SHA256SUMS.txt -> récapitulatif + confirmation -> tag annoté, push, release en brouillon,
#   upload des fichiers (--clobber), puis publication.
#   --beta        pré-version (« prerelease ») : marquée « Pre-release » sur GitHub
#   --notes-file  notes de version (markdown) ; sinon RELEASE_NOTES.md, sinon la section « ## [X.Y.Z] - AAAA-MM-JJ » de
#                 CHANGELOG.md (Keep a Changelog), sinon saisie au clavier
#   --yes         ne demande aucune confirmation (les situations risquées font alors échouer le script)
#   --dry-run     affiche toutes les commandes (git, gh) sans rien exécuter ni modifier (tests et build sautés)
#   --skip-tests  ne lance pas pytest        --skip-build  réutilise les .dmg déjà présents dans dist/
#   --no-git      ni commit, ni tag, ni push : gh crée le tag lui-même à la publication
# Reprise : si la release existe en brouillon (échec après sa création), relancer la même commande.
# Prérequis : `gh` (https://cli.github.com) installé et authentifié (`gh auth login`).
# Variables (tests) : PUBLISH_DIST=dossier des .dmg (défaut : dist/), PUBLISH_ROOT=racine du dépôt git/CHANGELOG.
# Noms des assets (sans espace, GitHub les remplacerait) : CleanName-vX.Y.Z-arm64.dmg et -x86_64.dmg
# 
# Version : pyproject.toml (via app.conf) ; tag v<version> ; dépôt : REPO de app.conf.
# Git : le script ne commite JAMAIS de fichier étranger à la release (seuls CHANGELOG.md, pyproject.toml et
# src/cleanname/__init__.py peuvent l'être, après confirmation) ; toute autre modification non commitée l'arrête.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_ROOT="$(cd "$HERE/.." && pwd)"
ROOT="${PUBLISH_ROOT:-$APP_ROOT}"
# shellcheck source=/dev/null
source "$HERE/app.conf"
: "${APP_NAME:?APP_NAME manquant dans app.conf}" "${VERSION:?VERSION manquant dans app.conf}"
INIT_VERSION="$(sed -n 's/^__version__ *= *"\(.*\)"/\1/p' "$APP_ROOT/src/cleanname/__init__.py" | head -1)"
[[ "$INIT_VERSION" == "$VERSION" ]] || { echo "Erreur : version incohérente : pyproject.toml=$VERSION, src/cleanname/__init__.py=$INIT_VERSION." >&2; exit 1; }
DIST="${PUBLISH_DIST:-$APP_ROOT/dist}"
TAG="v$VERSION"
REPO="${REPO:?REPO manquant dans app.conf}"
ASSET_NAME="${APP_NAME// /}"   # sans espace : GitHub les remplacerait

BETA=0; YES=0; DRY=0; NOTES_FILE=""; SKIP_TESTS=0; SKIP_BUILD=0; NO_GIT=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --beta) BETA=1 ;;
    --yes) YES=1 ;;
    --dry-run) DRY=1 ;;
    --skip-tests) SKIP_TESTS=1 ;;
    --skip-build) SKIP_BUILD=1 ;;
    --no-git) NO_GIT=1 ;;
    --notes-file) shift; NOTES_FILE="${1:-}"; [[ -n "$NOTES_FILE" ]] || { echo "--notes-file demande un fichier." >&2; exit 2; } ;;
    *) echo "Option inconnue : $1 (attendu : --beta, --notes-file F, --yes, --dry-run, --skip-tests, --skip-build, --no-git)" >&2; exit 2 ;;
  esac
  shift
done

NOTES=""; STAGE=""; PUBLISHING=0
cleanup() {
  local rc=$?
  [[ -n "$NOTES" ]] && rm -f "$NOTES"
  [[ -n "$STAGE" ]] && rm -rf "$STAGE"
  if [[ $rc -ne 0 && $PUBLISHING -eq 1 ]]; then
    echo "La publication s'est arrêtée en cours de route : la release $TAG est restée en brouillon." >&2
    echo "Il suffit de relancer la même commande : le brouillon sera repris (fichiers renvoyés puis publiés)." >&2
  fi
}
trap cleanup EXIT
die() { echo "Erreur : $*" >&2; exit 1; }
ask() { local r=""; read -r -p "$1 (o/N) " r || true; [[ "$r" =~ ^[oOyY]$ ]]; }
# Exécute, ou affiche seulement avec --dry-run.
run() { if [[ $DRY -eq 1 ]]; then echo "  (--dry-run) $*"; else "$@"; fi; }
git_() { git -C "$ROOT" "$@"; }

# --- b. Vérifications préalables ---------------------------------------------------------------------
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]] || die "VERSION=\"$VERSION\" (pyproject.toml) doit être X.Y.Z ou X.Y.Z-beta.N."
if [[ "$VERSION" == *-* && $BETA -eq 0 ]]; then die "VERSION $VERSION est une pré-version : ajoutez --beta."; fi
if [[ "$VERSION" != *-* && $BETA -eq 1 ]]; then die "--beta demande une VERSION de pré-version (X.Y.Z-beta.N), pas $VERSION."; fi

command -v gh >/dev/null 2>&1 || die "« gh » n'est pas installé (brew install gh), puis « gh auth login »."
gh auth status >/dev/null 2>&1 || die "« gh » n'est pas authentifié : lancez « gh auth login »."

VISIBILITY="$(gh repo view "$REPO" --json visibility --jq .visibility 2>/dev/null || true)"
VISIBILITY="$(printf '%s' "${VISIBILITY:-inconnue}" | tr '[:lower:]' '[:upper:]')"
if [[ "$VISIBILITY" == "PRIVATE" ]]; then
  echo "ATTENTION : le dépôt $REPO est PRIVÉ : seuls ses collaborateurs pourront télécharger cette release." >&2
  if [[ $YES -eq 0 && $DRY -eq 0 ]]; then ask "Continuer malgré tout ?" || { echo "Annulé."; exit 1; }; fi
fi

RESUME=0
if REL_DRAFT="$(gh release view "$TAG" --repo "$REPO" --json isDraft --jq .isDraft 2>/dev/null)"; then
  if [[ "$REL_DRAFT" == "true" ]]; then
    RESUME=1; echo "Un brouillon $TAG existe déjà : reprise (fichiers renvoyés avec --clobber, puis publication)."
  else
    die "la release $TAG existe déjà et est publiée sur $REPO."
  fi
fi

# Format Keep a Changelog : « ## [X.Y.Z] - AAAA-MM-JJ ». Même test pour la vérification et l'extraction des notes.
changelog_notes() { awk -v h="## [$VERSION]" '/^## /{ if (on) exit; on = (index($0, h) == 1); next } on{print}' "$ROOT/CHANGELOG.md"; }
if [[ -z "$NOTES_FILE" ]] && ! { [[ -f "$ROOT/CHANGELOG.md" ]] && changelog_notes | grep -q .; }; then
  echo "CHANGELOG.md n'a pas de section « ## [$VERSION] - AAAA-MM-JJ » non vide : « [Unreleased] » n'a pas été renommé." >&2
  if [[ $YES -eq 1 ]]; then
    die "renommez « ## [Unreleased] » en « ## [$VERSION] - AAAA-MM-JJ » dans CHANGELOG.md, commitez, puis relancez (ou passez --notes-file)."
  fi
  if [[ $DRY -eq 0 ]]; then ask "Publier quand même sans notes issues du CHANGELOG ?" || { echo "Annulé."; exit 1; }; fi
fi

# --- c. Git ------------------------------------------------------------------------------------------
BRANCH=""
if [[ $NO_GIT -eq 0 ]]; then
  git_ rev-parse --git-dir >/dev/null 2>&1 || die "$ROOT n'est pas un dépôt git (ou utilisez --no-git)."
  git_ remote get-url origin >/dev/null 2>&1 || die "le dépôt git n'a pas de remote « origin »."
  BRANCH="$(git_ symbolic-ref --short -q HEAD || true)"
  [[ -n "$BRANCH" ]] || die "HEAD détaché : placez-vous sur une branche."
  if [[ "$BRANCH" != "main" ]]; then
    echo "ATTENTION : la branche courante est « $BRANCH » (et non « main »)." >&2
    if [[ $YES -eq 0 && $DRY -eq 0 ]]; then ask "Publier depuis « $BRANCH » ?" || { echo "Annulé."; exit 1; }; fi
  fi
  # Seuls les fichiers de version peuvent être commités par ce script ; tout le reste doit l'être (ou mis de côté) par vous.
  RELEASE_FILES=(CHANGELOG.md pyproject.toml src/cleanname/__init__.py)
  DIRTY="$(git_ status --porcelain)"
  if [[ -n "$DIRTY" ]]; then
    UNRELATED=""; MINE=()
    while IFS= read -r line; do
      f="${line:3}"
      if [[ " ${RELEASE_FILES[*]} " == *" $f "* ]]; then MINE+=("$f"); else UNRELATED+="$line"$'\n'; fi
    done <<< "$DIRTY"
    if [[ -n "$UNRELATED" ]]; then
      echo "Modifications non commitées étrangères à la release :" >&2; printf '%s' "$UNRELATED" | sed 's/^/  /' >&2
      if [[ $DRY -eq 1 ]]; then
        echo "  (--dry-run) une vraie publication s'arrêterait ici : commitez ou mettez ces fichiers de côté (git stash -u) d'abord." >&2
      else
        die "dépôt non propre (liste ci-dessus) : le build et le tag doivent correspondre à un état commité. Rien n'a été commité."
      fi
    elif [[ ${#MINE[@]} -gt 0 ]]; then
      echo "Fichiers de version non commités : ${MINE[*]}"
      if [[ $DRY -eq 1 ]]; then
        echo "  (--dry-run) git add -- ${MINE[*]} && git commit -m \"Version $VERSION\""
      elif [[ $YES -eq 1 ]]; then
        die "commitez ${MINE[*]} (ou lancez sans --yes pour les commiter en « Version $VERSION »)."
      else
        ask "Commiter uniquement ces fichiers avec le message « Version $VERSION » ?" || { echo "Annulé."; exit 1; }
        git_ add -- "${MINE[@]}" && git_ commit -q -m "Version $VERSION" -- "${MINE[@]}"
      fi
    fi
  fi
  AHEAD="$(git_ rev-list --count '@{u}..HEAD' 2>/dev/null || echo 0)"
  if [[ "$AHEAD" -gt 0 ]]; then
    echo "ATTENTION : $AHEAD commit(s) local(aux) non poussé(s) seront poussés avec la branche « $BRANCH » :" >&2
    git_ log --oneline '@{u}..HEAD' | sed 's/^/  /' >&2
    if [[ $YES -eq 0 && $DRY -eq 0 ]]; then ask "Les pousser avec cette release ?" || { echo "Annulé."; exit 1; }; fi
  fi
  if git_ rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
    [[ "$(git_ rev-list -n1 "$TAG")" == "$(git_ rev-parse HEAD)" ]] || die "le tag $TAG existe déjà et ne pointe pas sur HEAD."
  fi
fi

# --- d. Tests ----------------------------------------------------------------------------------------
if [[ $SKIP_TESTS -eq 0 ]]; then
  echo "==> Tests"
  if [[ $DRY -eq 1 ]]; then
    [[ -x "$APP_ROOT/.venv/bin/python" ]] || echo "  (--dry-run) bash run.sh --setup-only   # crée .venv (absent)"
    echo "  (--dry-run) $APP_ROOT/.venv/bin/python -m pytest -q"
  else
    # .venv absent : run.sh le crée (Python >= 3.12 + pip install -e ".[dev]").
    [[ -x "$APP_ROOT/.venv/bin/python" ]] || (cd "$APP_ROOT" && bash run.sh --setup-only) || die "préparation de .venv impossible."
    (cd "$APP_ROOT" && .venv/bin/python -m pytest -q) || die "les tests échouent : publication abandonnée."
  fi
fi

# --- e. Build ----------------------------------------------------------------------------------------
if [[ $SKIP_BUILD -eq 0 ]]; then
  echo "==> Build Apple Silicon puis Intel"
  if [[ $DRY -eq 1 ]]; then
    echo "  (--dry-run) bash packaging/build_app.sh"; echo "  (--dry-run) bash packaging/build_app.sh --intel"
  else
    if ! arch -x86_64 /usr/bin/true 2>/dev/null; then
      echo "Rosetta n'est pas installé : il permet de construire la version Intel sur ce Mac." >&2
      [[ $YES -eq 0 ]] || die "installez Rosetta : softwareupdate --install-rosetta --agree-to-license"
      ask "L'installer maintenant ?" || die "Rosetta est requis pour la version Intel."
      softwareupdate --install-rosetta --agree-to-license || die "installation de Rosetta impossible."
    fi
    (cd "$APP_ROOT" && bash packaging/build_app.sh) || die "le build Apple Silicon a échoué (détails ci-dessus)."
    (cd "$APP_ROOT" && bash packaging/build_app.sh --intel) || die "le build Intel a échoué (détails ci-dessus)."
  fi
fi

# --- f. Vérification des .dmg, noms d'assets, empreintes, notes ---------------------------------------
LOCAL_ARM="$DIST/$APP_NAME v$VERSION (Apple Silicon).dmg"; LOCAL_INTEL="$DIST/$APP_NAME v$VERSION (Intel).dmg"
ASSET_ARM="$ASSET_NAME-v$VERSION-arm64.dmg"; ASSET_INTEL="$ASSET_NAME-v$VERSION-x86_64.dmg"
VIRTUAL=0; [[ $DRY -eq 1 && $SKIP_BUILD -eq 0 ]] && VIRTUAL=1   # dry-run sans build : les .dmg n'existent pas encore

dmg_version() {
  local mnt v; mnt="$(mktemp -d /tmp/cleanname-pub.XXXX)"
  if ! hdiutil attach -quiet -readonly -nobrowse -mountpoint "$mnt" "$1" >/dev/null 2>&1; then rmdir "$mnt" 2>/dev/null; echo "?"; return; fi
  v="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$mnt/$APP_NAME.app/Contents/Info.plist" 2>/dev/null || echo "?")"
  hdiutil detach -quiet "$mnt" >/dev/null 2>&1 || true; rmdir "$mnt" 2>/dev/null || true
  echo "$v"
}

if [[ $VIRTUAL -eq 0 ]]; then
  for f in "$LOCAL_ARM" "$LOCAL_INTEL"; do [[ -f "$f" ]] || die "image manquante : $f (lancez _Build_CleanName.command)."; done
  for f in "$LOCAL_ARM" "$LOCAL_INTEL"; do
    v="$(dmg_version "$f")"
    [[ "$v" == "$VERSION" ]] || die "$(basename "$f") contient la version « $v » (pyproject.toml : $VERSION). Reconstruisez les deux images."
  done
  # Dossier temporaire sur le même volume : liens physiques (repli : copie) aux noms d'assets.
  STAGE="$(mktemp -d "$DIST/.publish.XXXX")"
  ln "$LOCAL_ARM" "$STAGE/$ASSET_ARM" 2>/dev/null || cp "$LOCAL_ARM" "$STAGE/$ASSET_ARM"
  ln "$LOCAL_INTEL" "$STAGE/$ASSET_INTEL" 2>/dev/null || cp "$LOCAL_INTEL" "$STAGE/$ASSET_INTEL"
  ( cd "$STAGE" && shasum -a 256 "$ASSET_ARM" "$ASSET_INTEL" ) > "$STAGE/SHA256SUMS.txt"
else
  STAGE="$(mktemp -d "${TMPDIR:-/tmp}/cleanname-pub.XXXX")"
  printf '(calculées après le build)  %s\n(calculées après le build)  %s\n' "$ASSET_ARM" "$ASSET_INTEL" > "$STAGE/SHA256SUMS.txt"
fi
SUMS="$STAGE/SHA256SUMS.txt"
FILES=("$STAGE/$ASSET_ARM" "$STAGE/$ASSET_INTEL" "$SUMS")

NOTES="$(mktemp /tmp/cleanname-notes.XXXX)"
if [[ -n "$NOTES_FILE" ]]; then
  [[ -f "$NOTES_FILE" ]] || die "fichier de notes introuvable : $NOTES_FILE"
  cp "$NOTES_FILE" "$NOTES"
elif [[ -f "$ROOT/RELEASE_NOTES.md" ]]; then
  cp "$ROOT/RELEASE_NOTES.md" "$NOTES"
elif [[ -f "$ROOT/CHANGELOG.md" ]] && changelog_notes | grep -q .; then
  changelog_notes > "$NOTES"
elif [[ $YES -eq 0 && $DRY -eq 0 ]]; then
  echo "Notes de version (markdown ; terminez par une ligne vide) :"
  while IFS= read -r line && [[ -n "$line" ]]; do printf '%s\n' "$line" >> "$NOTES"; done
fi
[[ -s "$NOTES" ]] || echo "Release $TAG" > "$NOTES"
{ printf '\n\nEmpreintes SHA-256 :\n\n'; sed 's/^/    /' "$SUMS"; } >> "$NOTES"

# --- g. Récapitulatif et confirmation ----------------------------------------------------------------
TITLE="$APP_NAME $VERSION"
echo "==> Publication"
echo "Dépôt   : $REPO (visibilité : $VISIBILITY)"
echo "Tag     : $TAG$([[ $BETA -eq 1 ]] && echo '  (pré-version)')$([[ $NO_GIT -eq 1 ]] && echo '  (--no-git : créé par gh)')$([[ $RESUME -eq 1 ]] && echo '  (reprise du brouillon)')"
echo "Fichiers:"
for f in "${FILES[@]}"; do
  if [[ -e "$f" && $VIRTUAL -eq 0 ]]; then echo "  - $(basename "$f") ($(du -sh "$f" | cut -f1))"; else echo "  - $(basename "$f")"; fi
done
echo "Notes   :"; sed 's/^/  | /' "$NOTES"
if [[ $DRY -eq 0 && $YES -eq 0 ]]; then ask "Publier cette release sur GitHub ?" || { echo "Annulé."; exit 1; }; fi

# --- h. Publication ----------------------------------------------------------------------------------
[[ $DRY -eq 1 ]] && echo && echo "Commandes qui seraient exécutées :"
if [[ $NO_GIT -eq 0 ]]; then
  if ! git_ rev-parse -q --verify "refs/tags/$TAG" >/dev/null 2>&1; then
    run git -C "$ROOT" tag -a "$TAG" -m "$TITLE"
  fi
  run git -C "$ROOT" push origin "$BRANCH"
  run git -C "$ROOT" push origin "$TAG"
fi
PUBLISHING=1
if [[ $RESUME -eq 0 ]]; then
  CREATE=(gh release create "$TAG" --repo "$REPO" --draft --title "$TITLE" --notes-file "$NOTES")
  [[ $NO_GIT -eq 0 ]] && CREATE+=(--verify-tag)
  [[ $BETA -eq 1 ]] && CREATE+=(--prerelease)
  run "${CREATE[@]}"
fi
run gh release upload "$TAG" "${FILES[@]}" --repo "$REPO" --clobber
EDIT=(gh release edit "$TAG" --repo "$REPO" --draft=false)
[[ $BETA -eq 0 ]] && EDIT+=(--latest)
run "${EDIT[@]}"
PUBLISHING=0
if [[ $DRY -eq 1 ]]; then echo "(--dry-run) Rien n'a été exécuté."; exit 0; fi
echo "OK : release $TAG publiée : $(gh release view "$TAG" --repo "$REPO" --json url --jq .url 2>/dev/null || echo "https://github.com/$REPO/releases/tag/$TAG")"
