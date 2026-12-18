#!/usr/bin/env bash
# Double-clic : construit les deux versions de « CleanName », l'une après l'autre
# (verrou commun dans build_app.sh) : Apple Silicon dans build/, Intel sous Rosetta dans build-intel/.
# Résultat : dist/CleanName vX.Y.Z (Apple Silicon).dmg et dist/CleanName vX.Y.Z (Intel).dmg
# (X.Y.Z : VERSION de packaging/app.conf)
# Prérequis : Rosetta et un Python 3.12 universal2 (installeur python.org).
# Options transmises à packaging/build_app.sh : --install, --no-dmg
# Signature Apple : si ce Mac a un certificat Developer ID et un profil de notarisation
# (signature_Apple_CleanName.command, une fois), les deux versions sont notarisées automatiquement.
cd "$(dirname "$0")" || exit 1
pause() { read -r -p "Appuyez sur Entrée pour fermer…" _; }
# shellcheck source=/dev/null
source packaging/app.conf

if ! arch -x86_64 /usr/bin/true 2>/dev/null; then
  echo "Rosetta n'est pas installé : il permet de construire la version Intel sur ce Mac."
  read -r -p "L'installer maintenant ? (o/N) " rep
  if [[ "$rep" =~ ^[oOyY]$ ]]; then
    softwareupdate --install-rosetta --agree-to-license || {
      echo; echo "❌ Installation de Rosetta impossible."; pause; exit 1; }
  else
    pause; exit 1
  fi
fi

echo "======== Apple Silicon ========"
bash packaging/build_app.sh "$@"; arm=$?
echo; echo "======== Intel (Rosetta) ========"
bash packaging/build_app.sh --intel "$@"; intel=$?

echo
notarized=1
report() {  # $1 libellé, $2 statut
  local dmg="dist/$APP_NAME v$VERSION ($1).dmg"
  if [[ $2 -ne 0 ]]; then echo "❌ $1 : échec (code $2), détails ci-dessus."; return; fi
  # Même verdict que Gatekeeper sur un autre Mac après téléchargement.
  if spctl -a -t open --context context:primary-signature "$dmg" 2>/dev/null; then
    echo "✅ $1 : $dmg — notarisée par Apple, s'ouvre partout sans alerte."
  else
    notarized=0
    echo "⚠️  $1 : $dmg — NON notarisée : les autres Mac afficheront « Apple ne peut pas vérifier… »."
  fi
}
report "Apple Silicon" $arm
report "Intel" $intel
if [[ $arm -eq 0 || $intel -eq 0 ]]; then
  echo "   Transmettez le .dmg tel quel (jamais le .app seul : il arriverait « endommagé »)."
  if [[ $notarized -eq 0 ]]; then
    echo "   Pour supprimer l'alerte pour de bon : signature_Apple_CleanName.command (compte Apple"
    echo "   Developer requis, une seule fois), puis relancez ce build. En attendant : Lisez-moi.txt du .dmg."
  fi
  open dist 2>/dev/null || true
fi
if [[ $arm -eq 127 || $intel -eq 127 ]]; then
  read -r -p "Ouvrir la page de téléchargement de Python (python.org) ? (o/N) " rep
  [[ "$rep" =~ ^[oOyY]$ ]] && open "https://www.python.org/downloads/macos/"
fi
pause
[[ $arm -eq 0 && $intel -eq 0 ]]
