# Nettoyage des fichiers parasites (cœur, CLI et interface)

Détecte puis met en quarantaine (ou supprime) les fichiers inutiles d'un dossier de
téléchargement. Ce document décrit le cœur (`core/cleanup.py`, `core/cleanup_rules.py`), la
commande `cleanname-cli clean` et l'interface (section « Interface » plus bas).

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

* Racines EXPLICITES uniquement. TOUJOURS refusées : `/`, `/Users`, `/Volumes`, `~` et ses
  ancêtres, les dossiers système (`/System`, `/Library`, `/Applications`, `/usr`, `/bin`,
  `/sbin`, `/etc`, `/var`, `/private`, `/opt`), un lien symbolique, un fichier, un chemin
  illisible.
* Politique « dossier désigné par l'utilisateur » : `resolve_root(path, settings,
  allow_volume_root=True)`, passé UNIQUEMENT par le dialogue Clean Directory (et Empty
  Quarantine pour vider les quarantaines de ces racines), accepte une racine de volume
  (`/Volumes/X`) ou une racine protégée désignée explicitement, ENTIÈRE, après une feuille de
  confirmation (« <chemin> is the root of volume <X>. Every sub-folder will be scanned… » ;
  « Scan Everything » / « Cancel »). Tout le contenu est examiné, fichiers à la racine inclus,
  et toutes les protections de fichiers restent actives ; la racine n'est jamais retirée. La
  ligne d'explication indique « whole volume — confirmed ». L'auto-cleanup à Apply et la CLI
  n'activent JAMAIS cette option : une racine de volume y reste refusée.
* Sans l'option, une racine de volume est refusée et les racines PROTÉGÉES (`~/Downloads`,
  `~/Desktop`, `~/Documents`, racines de bibliothèque configurées) sont traitées ainsi : le
  nettoyage DESCEND dans leurs sous-dossiers directs qui ressemblent à une
  release (`looks_like_release`) ou qui contiennent des vidéos (jusqu'à `scan.max_depth`), et
  traite chacun comme une racine. Les fichiers posés directement dans la racine protégée ne sont
  JAMAIS candidats, et la racine elle-même n'est jamais retirée. Une ligne d'explication est
  produite (`report.root_notes`). Les quarantaines vivent alors dans chaque sous-dossier.
* Aucun lien symbolique suivi ; confinement `realpath` à la racine.
* Exclusions du scan respectées (fichiers cachés, `exclude_patterns`, `cleanup.extra_excludes`),
  SAUF les noms système de niveau 1 (`.DS_Store`... sont cachés par nature, et c'est
  précisément ce qu'on veut nettoyer). `.cleanname-quarantine` et `.cleanname-partial-*` sont
  toujours ignorés. Les entrées exclues sont comptées, non listées.
* Dossier contenant un marqueur de téléchargement partiel (`.part`, `.!qB`, `.crdownload`,
  `.partial`, `.aria2`) : dossier entier « busy — skipped ».
* Fichier modifié depuis moins de `recent_seconds` (120 s) : ignoré avec avertissement.
* Profondeur = `cleanup.max_depth` (0 = ILLIMITÉE, défaut), indépendante de `scan.max_depth`
  (réglage « Scan depth: 0 = unlimited » dans Settings > Cleanup). Plafond de sécurité
  `cleanup.max_entries` (200 000 par défaut, 0 = sans plafond) : au-delà, la détection s'arrête
  avec un avertissement et un rapport PARTIEL (`report.partial`) ; aucun nettoyage n'est
  possible dessus tant que l'utilisateur ne l'a pas confirmé (dialogue : « Partial Report »).
  Liens symboliques jamais suivis, `.cleanname-quarantine` ignoré. Élément illisible : erreur rapportée, sans plantage.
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
refus d'usage (`--auto` hors mode auto, lot déjà restauré, identifiant invalide).

* En dry run, `[x]` marque ce qui SERAIT appliqué par `--confirm` (niveau 1 par défaut, ou
  `--level`), `[ ]` le reste ; une légende d'une ligne le rappelle.
* `restore` exige un identifiant complet ou un préfixe UNIQUE d'au moins 6 caractères. Vide, trop
  court, inconnu ou ambigu : refusé (code 2, message clair), rien n'est restauré. Même contrôle
  pour `Session.restore_cleanup_batch` (`BatchIdError`).

* `--confirm` liste les candidats sélectionnés, affiche le total, demande `Proceed? [y/N]`,
  exécute puis affiche le rapport (l'identifiant du lot et la commande `restore`).
* `--delete` = suppression DÉFINITIVE : double confirmation (`y`, puis taper `delete`).
  Irréversible, jamais annulable, absente du plan d'annulation. Incompatible avec `--auto`.

### Mode automatique

Dans l'interface : Settings > Cleanup > Mode = Automatic. En ligne de commande, ou à la main,
éditer `settings.json` (`~/Library/Application Support/CleanName/settings.json`) :

```json
{ "cleanup": { "mode": "auto",
               "categories": { "text_metadata": { "auto": true } } } }
```

Puis `cleanname-cli clean PATHS... --auto`. Seules les catégories `enabled ET auto` sont
traitées : le niveau 1 par défaut ; un niveau 2 uniquement si son `auto` est explicitement
activé. L'action (`cleanup.action`) vient des réglages. Tout est journalisé.

Dans l'interface, le mode automatique agit UNIQUEMENT au moment d'Apply : si
`cleanup.mode == "auto"`, Apply lance d'abord `run_auto_cleanup` sur les racines de la session
(dossiers déposés et raccourcis), dans un lot d'historique `cleanup` séparé, puis effectue les
renommages (second lot). Le message de fin indique les deux résultats. Avec le mode par défaut,
Apply est inchangé. Limite : si un dossier est renommé après un nettoyage, la restauration de
ce lot échoue pour ses fichiers (la quarantaine a suivi le dossier) : restaurer avant de renommer.

## Interface

* Menu ☰ et menu File : « Clean Directory… » (⇧⌘K) ; menu ☰ : « Empty Quarantine… ».
* Clean Directory (`ui/cleanup_dialog.py`) : liste des racines (dossiers déposés et raccourcis)
  avec une case chacune ; une racine refusée ou remplacée par ses sous-dossiers est expliquée sur
  une ligne. La détection tourne dans un worker (progression, journal des chemins) et n'écrit
  RIEN (dry run). Arbre Niveau > Catégorie > fichiers (cases, tri-état, colonnes Name, Location,
  Size, Rule, Action). Sélection par défaut : niveau 1 coché, niveau 2 décoché. Boutons « Select
  Level 1 / 2 / None » (sélection exacte du niveau), case « Show protected & ignored » (entrées
  grisées avec leur raison), résumé en direct, contrôle Quarantine | Delete permanently
  (défaut : `cleanup.action`), bouton bleu « Clean N Files ».
* Confirmation : quarantaine = question explicite ; suppression = taper « delete ».
  L'exécution passe par `Session.cleanup_execute` (l'executor, seul code qui écrit), puis un
  rapport : statut par fichier, résumé, « Restore » (annule le lot), « Export Report… » (JSON), « Done ».
* Après un nettoyage ou une restauration, la liste principale est rafraîchie (entrées disparues
  retirées, puis Verify des raccourcis concernés ou réanalyse).
* Empty Quarantine (`ui/quarantine_dialog.py`) : nombre et taille par dossier, confirmation en
  tapant « delete » (suppression DÉFINITIVE, jamais présentée comme réversible). Accessible aussi
  depuis Settings > Cleanup.
* Settings > Cleanup : mode (Dry run / Confirm / Automatic), action, tableau des catégories
  (Enabled, Auto ; les Auto de niveau 2 portent « only when explicitly enabled »). « Restore
  Defaults » couvre aussi cet onglet.
* History liste les lots « Cleanup » et permet de les restaurer.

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
  `empty_quarantine` (non restaurable). Pas de commande CLI dédiée : utiliser l'interface
  (Empty Quarantine…) ou supprimer manuellement le dossier `.cleanname-quarantine`.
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
