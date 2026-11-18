# Nettoyage des fichiers parasites (étape 10a : cœur + CLI)

Détecte puis met en quarantaine (ou supprime) les fichiers inutiles d'un dossier de
téléchargement. L'interface graphique viendra à l'étape 10b ; ce document décrit le cœur
(`core/cleanup.py`, `core/cleanup_rules.py`) et la commande `cleanname-cli clean`.

Principes : la détection est en lecture seule et déterministe ; rien n'est supprimé en
silence ; la quarantaine est réversible, la suppression définitive ne l'est JAMAIS.

## Règles par niveau

Toutes les valeurs par défaut vivent dans `core/cleanup_rules.py` et sont exposées (et
persistées) dans `Settings.cleanup` (`settings.json`, section `cleanup`). Les extensions et
motifs sont insensibles à la casse (`.URL`, `.Nfo`).

Chaque catégorie a `enabled` (détectée et affichée) et `auto` (éligible au mode automatique).

| Niveau | Catégorie | Contenu | enabled | auto |
|---|---|---|---|---|
| 1 | `system_files` | `.DS_Store`, `Thumbs.db`, `desktop.ini` | oui | oui |
| 1 | `web_shortcuts` | `.url`, `.webloc`, `.website` | oui | oui |
| 1 | `release_checks` | `.sfv`, `.diz`, `.md5`, `.md5sum`, `.sha1`, `.sha256`, `.sha512` | oui | oui |
| 1 | `logs` | `.log` | oui | oui |
| 2 | `text_metadata` | `.nfo`, `.txt`, `.html`, `.htm`, `.xml`, `.json`, `.web` | oui | non |
| 2 | `images` | `.jpg`, `.jpeg`, `.png`, `.gif`, `.bmp`, `.webp`, `.avif`, `.ico`, `.tbn`, `.thumb` | oui | non |
| 2 | `parity` | `.par`, `.par2` | oui | non |
| 2 | `torrents` | `.torrent` | oui | non |
| 2 | `samples` | vidéos d'extrait CERTIFIÉES, dossiers `Sample` | oui | non |
| 2 | `proofs_screens` | motifs `proof` / `screenshots`, dossiers `Proof` / `Screenshots` | oui | non |
| 2 | `promo_names` | motifs promotionnels (ci-dessous) | oui | non |

`.web` n'est jamais traité comme un raccourci certain : il reste au niveau 2.

### Motifs (tokens entiers du nom, sans extension)

* Forts : `uploaded-by`, `tracked-by`, `visit-us`, `join-us`, `homepage`. Suffisent seuls
  (sauf sur un fichier protégé).
* Faibles : `readme`, `info`, `website`, `sample`, `proof`, `screenshots`. Ne suffisent
  JAMAIS seuls : il faut aussi une extension de niveau 1 ou 2, ou un contexte de dossier
  (`proof` dans `Proof/`). `readme.txt` est candidat ; `info.mkv` est protégé ; `info.dat` est ignoré.
* Dossiers : `Sample(s)`, `Proof(s)`, `Screenshots`. Un tel dossier n'est jamais candidat en
  bloc : seuls ses fichiers le sont, et il n'est retiré (`rmdir`) que s'il est VIDE après
  traitement. Même au niveau 1, un dossier n'est jamais supprimé parce qu'il contient un
  fichier ciblé.

## Protections (non configurables)

Jamais candidats sur la seule base d'une extension ou d'un motif :

* vidéos (`.mkv .mp4 .m4v .avi .mov .wmv .mpg .mpeg .ts .m2ts .webm .vob .ogv .divx`) ;
* sous-titres (`.srt .ass .ssa .sub .idx .vtt .sup`) ;
* audio (`.ac3 .dts .aac .mka .flac .wav .mp3 .m4a .opus`) ;
* DVD/Blu-ray (`.ifo .bup .mpls .clpi .bdmv`, dossiers `VIDEO_TS` et `BDMV`, non parcourus) ;
* archives (`.rar`, `.r00`-`.r99`, `.zip`, `.7z`, `.001` et suivantes, `.iso`, `.img`, `.tar`, `.gz`, `.bz2`, `.xz`) ;
* extras vidéo (dossiers Plex `Extras`, `Featurettes`, `Trailers`..., suffixes `-trailer`...) ;
* illustrations Plex : `poster`, `fanart`, `folder`, `cover`, `background`, `backdrop`,
  `banner`, `logo`, `clearlogo`, `landscape`, `thumb`, `seasonNN-poster`, et toute image
  portant le même nom qu'une vidéo voisine (ou ce nom suivi de `-`). Statut « protected (Plex artwork) ».

### Certification d'un extrait (sample)

Une vidéo n'est candidate que si TOUTES ces conditions sont remplies : token `sample` dans
le nom OU dossier `Sample/` ; une vidéo principale (la plus grosse vidéo non-sample du même
dossier, ou du dossier parent pour un `Sample/`) ; taille < 10 % de la principale ET < 500 Mio.
Sinon elle est protégée : « possible sample — not certified ».

## Détection : périmètre et sécurités

* Racines EXPLICITES uniquement. Refusées : `/`, `/Volumes/X`, `~`, `~/Downloads`,
  `~/Desktop`, `~/Documents`, leurs ancêtres, les racines de bibliothèque configurées, un
  lien symbolique ou un fichier. Déposez un sous-dossier.
* Aucun lien symbolique suivi ; confinement `realpath` à la racine.
* Exclusions du scan respectées (fichiers cachés, `exclude_patterns`, `cleanup.extra_excludes`),
  SAUF les noms système de niveau 1 (`.DS_Store`... sont cachés par nature, et c'est
  précisément ce qu'on veut nettoyer). `.cleanname-quarantine` et `.cleanname-partial-*` sont
  toujours ignorés. Les entrées exclues sont comptées, non listées.
* Dossier contenant un marqueur de téléchargement partiel (`.part`, `.!qB`, `.crdownload`,
  `.partial`, `.aria2`) : dossier entier « busy — skipped ».
* Fichier modifié depuis moins de `recent_seconds` (120 s) : ignoré avec avertissement.
* Profondeur = `scan.max_depth`. Élément illisible : erreur rapportée, sans plantage.
* La vidéo principale est cherchée dans le même dossier : une release multi-CD (`CD1/`,
  `CD2/`) laisse ses extraits non certifiés, donc protégés.

## Modes et commandes

Le mode par défaut est `dry_run`. Action par défaut : `quarantine`.

Les commandes ci-dessous ont été exécutées sur une arborescence de démonstration (`/tmp/cn-demo`).

```sh
# arborescence de démonstration (jetable)
mkdir -p /tmp/cn-demo/Film.2020/Sample && cd /tmp/cn-demo/Film.2020
head -c 200000 /dev/zero > Film.2020.mkv && head -c 1000 /dev/zero > Sample/film-sample.mkv
echo x > Film.nfo && echo x > RARBG.url && echo x > .DS_Store && echo x > poster.jpg
touch -t 202001010000 Film.nfo RARBG.url .DS_Store poster.jpg Film.2020.mkv Sample/film-sample.mkv
# (les fichiers modifiés il y a moins de 120 s sont ignorés : d'où le touch)
cd /Users/valentinmillet/Documents/Perso/scripts/CleanName   # racine du projet (adapter)
export CLEANNAME_HOME=/tmp/cn-home                           # historique isolé pour la démo

# tests
.venv/bin/pytest -q tests/test_cleanup*.py

# dry run (défaut, n'écrit rien) ; --json et --report FILE disponibles
.venv/bin/cleanname-cli clean /tmp/cn-demo
.venv/bin/cleanname-cli clean /tmp/cn-demo --dry-run --level all --json

# nettoyage avec confirmation : niveau 1 par défaut, --level 2 ou all pour d'autres niveaux
.venv/bin/cleanname-cli clean /tmp/cn-demo --confirm            # répondre y à « Proceed? [y/N] »
.venv/bin/cleanname-cli clean /tmp/cn-demo --confirm --level all

# lots d'historique, puis restauration (identifiant complet ou préfixe unique)
.venv/bin/cleanname-cli history
.venv/bin/cleanname-cli restore BATCH_ID
```

Codes de sortie : 0 succès, 1 erreur(s) rapportée(s) (racine refusée, échec de fichier), 2
refus d'usage (`--auto` hors mode auto, lot inconnu ou déjà restauré).

* `--confirm` liste les candidats sélectionnés, affiche le total, demande `Proceed? [y/N]`,
  exécute puis affiche le rapport (l'identifiant du lot et la commande `restore`).
* `--delete` = suppression DÉFINITIVE : double confirmation (`y`, puis taper `delete`).
  Irréversible, jamais annulable, absente du plan d'annulation. Incompatible avec `--auto`.

### Mode automatique

L'activation par l'interface arrive à l'étape 10b. En attendant, éditer `settings.json`
(`~/Library/Application Support/CleanName/settings.json`) :

```json
{ "cleanup": { "mode": "auto",
               "categories": { "text_metadata": { "auto": true } } } }
```

Puis `cleanname-cli clean PATHS... --auto`. Seules les catégories `enabled ET auto` sont
traitées : le niveau 1 par défaut ; un niveau 2 uniquement si son `auto` est explicitement
activé. L'action (`cleanup.action`) vient des réglages. Tout est journalisé.

## Quarantaine et historique

* Emplacement : `<racine>/.cleanname-quarantine/<AAAAmmjj-HHMMSS>-<id>/<chemin relatif d'origine>`,
  sur le même volume que la racine (aucune collision possible entre deux nettoyages).
* Un nettoyage = un lot d'historique `kind="cleanup"` (journal JSONL : niveau, catégorie,
  règle, date par ligne).
* Restauration = annulation du lot via la primitive sans écrasement. Si un chemin d'origine
  est réoccupé, ce fichier reste en quarantaine (conflit bloquant), les autres sont restaurés.
* Les dossiers vidés (Sample...) sont recréés à la restauration ; les dossiers de quarantaine
  vides sont retirés.
* Vidage : `Session.empty_quarantine(root, history)` / `cleanup.empty_quarantine(...)`
  supprime DÉFINITIVEMENT, retourne la liste et la taille, et journalise un lot
  `empty_quarantine` (non restaurable). Aucune commande CLI dédiée ; l'interface suivra (10b).
  À défaut, supprimer manuellement le dossier `.cleanname-quarantine`.
* La quarantaine ne libère pas d'espace disque : seule la suppression le fait (« taille récupérée »).

## Limites et décisions anti-suppression accidentelle

* Dry run par défaut ; quarantaine par défaut ; niveau 2 jamais automatique par défaut.
* Rien n'est supprimé en silence : tout passe par un plan revalidé (source existante,
  confinement à la racine, droits) puis par le journal.
* `DELETE` ne s'applique qu'aux fichiers réguliers (jamais dossiers ni liens), et est
  clairement signalé comme définitif dans le rapport, le journal et le plan d'annulation.
* En cas de doute (extension protégée, sample non certifié, motif faible isolé), le fichier est conservé.
* Un déplacement inter-volumes (point de montage dans la racine) devient une copie vérifiée.
* Les entrées exclues du scan sont comptées mais pas listées.
