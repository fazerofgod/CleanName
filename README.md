# CleanName

CleanName nettoie et renomme des fichiers vidéo (et leurs sous-titres) **sur place**, selon les conventions de nommage de Plex. Vous déposez des dossiers ou des fichiers dans la fenêtre, vous vérifiez la colonne « Transformed », puis vous cliquez sur **Apply**. Rien n'est renommé avant ce clic, et tout renommage peut être annulé (⌘Z).

L'application est en anglais ; cette documentation est en français.

## Nouveautés de la version 0.5.0

- **Collections** : regroupe les films d'une même saga dans un dossier `… Collection`, sur proposition.
- **Dossiers magiques** : leur contenu est renommé automatiquement, sans validation.
- **Actions** : tout ce qu'il y a à faire, par onglet, avec **Fix** (un par un) et **Fix All**.
- **Erreurs expliquées** : la cause, la solution, et **Fix Errors** quand l'application peut corriger.
- **Rien n'est coché par défaut** : vous choisissez ce qui est renommé.
- **Interface** : Settings plus lisibles, menu et recherche dans la barre latérale, lignes plus aérées.
- **En option** : recherche TMDB, préréglage « Season folders » pour les séries, commande `cleanname-cli watch`.

Détail de toutes les versions : [CHANGELOG.md](CHANGELOG.md). Application prête à installer : [Releases](https://github.com/fazerofgod/CleanName/releases).

## Prérequis

- macOS sur Apple Silicon (arm64). Pour un NAS Synology : [docs/DSM.md](docs/DSM.md).
- Python ≥ 3.12 ; Homebrew `python3.15` recommandé (`brew install python@3.15`). `run.sh` cherche automatiquement un Python compatible.

## Installation et lancement

| Besoin | Commande |
|---|---|
| Double-clic depuis le Finder | `_Run_CleanName.command` (journal : `~/Library/Logs/CleanName/launcher.log`) |
| Terminal | `./run.sh` |
| Préparer l'environnement sans lancer | `./run.sh --setup-only` |
| Lancer les tests | `./run.sh --test` |
| Construire l'application (`.dmg`) | `_Build_CleanName.command` (voir « Construire et publier ») |

Au premier lancement, `run.sh` crée `.venv` et installe les dépendances (`pip install -e ".[dev]"`).

Le second avis optionnel `neurelease` s'installe à part : `.venv/bin/pip install -e ".[neural]"`. Il n'est pas inclus dans l'application empaquetée (voir « Limites »).

## Utilisation

- **Ajouter** : glisser-déposer des fichiers ou dossiers dans la fenêtre, ou File > Add Files… (⌘O) / Add Folder… (⇧⌘O).
- **Shortcuts + Refresh** : le panneau de gauche mémorise des dossiers (ex. Téléchargements). Refresh (⌘R) les réanalyse et n'affiche que ce qui doit être renommé ; un badge indique le nombre d'éléments à traiter par dossier. Un simple clic sur un raccourci le sélectionne et filtre les listes Files/Folders sur son contenu (« All shortcuts » rétablit tout ; Apply reste global) ; le double-clic ne lance plus d'actualisation. Le clic droit propose Refresh This Shortcut, Reveal in Finder, Clean This Folder… et Remove Shortcut. Un dossier ajouté (« + » > Add Shortcut… ou glisser-déposer sur le panneau) est sélectionné puis scanné automatiquement.
- **Erreurs** : survolez une ligne en erreur pour voir sa cause et la solution. Le bandeau rouge propose **Fix Errors** quand l'application peut corriger : nouveau nom pour les fichiers qui se gênent (` - 720p`, ` - Version 2`), relecture du dossier pour ceux qui ont bougé. Rien ne change sur le disque avant Apply.
- **Dossier magique** (« + » > Add Magic Folder…, icône dorée) : son contenu est renommé automatiquement, sans validation, y compris ce qu'il contient déjà. Les cas ambigus attendent dans ⚙ > Watched Folders…. Le retirer de la liste arrête le renommage automatique.
- **Files / Folders** (⌘1 / ⌘2) : Files montre un arbre (un film ou un épisode avec ses extras et sous-titres en enfants) ; Folders liste les dossiers qui seront renommés ou créés.
- **Colonne « Content type »** : change la nature d'un élément : Movie, Episode, Movie version (autre version d'un même film : `- 1080p`, `- Version 2`), Personal / Home video (nom conservé, sans dossier), Special (saison 00), les types d'extra (Trailer, Behind The Scenes, Deleted Scene, Featurette, Interview, Scene, Short, Other, avec un choix « Scope: Show / Season / Episode » pour les extras de série) ou Ignore. La colonne « Transformed » est éditable (F2) pour forcer un nom.
- **Bandeau jaune** : quand la source affichée contient des actions à vérifier (déplacements, fusions et créations de dossiers), un seul bandeau indique leur nombre (« N folder moves / merges to review ») ; « Review » ouvre la vue Actions, qui les détaille. Il est masqué sur les vues Sizes et Actions et disparaît quand il n'y a plus rien à revoir.
- **Actions** (⌘4) : tout ce qu'il y a à faire, un onglet par type (Errors, Collections, Renames, Moves into folders, Merges, To review…). Au-dessus de chaque liste, un bandeau explique le problème ; **Fix All** traite tout l'onglet après confirmation, **Fix** une seule ligne ou un seul groupe, sans tenir compte des cases cochées dans les autres vues. Tout s'annule avec Undo Last Apply. Pour les erreurs, Fix propose un autre nom dans la liste sans toucher aux fichiers.
- **Apply (N)** : renomme immédiatement les N opérations en attente (⌘↩). Les éléments en conflit sont ignorés et signalés.
- **Cases à cocher** : rien n'est coché par défaut, vous choisissez quoi renommer (clic, Espace, Edit > Check All / Uncheck All, case d'en-tête) ; les coches ne sont pas gardées après un Apply ni au prochain lancement ; Apply n'exécute que les éléments cochés de la source affichée, et un dossier décoché dans la vue Folders n'est pas renommé, même si ses fichiers le sont : ils sont alors renommés sur place.
- **Undo** : ⌘Z annule le dernier Apply (menu Edit > Undo Last Apply), après confirmation.
- **History** (Window > History…, ⇧⌘H) : liste des lots (Apply / Undo) avec leur statut Complete / Incomplete / Undone, détail des opérations, « Undo Selected Batch… » pour annuler un lot précis, « Reveal History Folder ».
- **Settings** (CleanName > Settings…, ⌘,) : casse des titres, séparateur de mots (Spaces / Dots : `The.Matrix.(1999).mkv`, plus lisible et mieux référencé ; les dossiers `Season NN` gardent leur espace), noms portables, remplacement du « : », tags d'édition ; extensions, profondeur de scan, motifs d'exclusion, plafond d'éléments ; vérification des copies entre volumes (Hash / Size) ; second avis neurelease. Une modification qui touche les noms ou l'analyse relance l'analyse de la liste ; les limites de scan s'appliquent aux fichiers ajoutés ensuite.

## Exemples avant / après

Film avec extras (le dossier et les fichiers sont renommés sur place) :

```
Dune.Part.Two.2024.2160p.UHD.BluRay.REMUX-GRP/
  Dune.Part.Two.2024.2160p.UHD.BluRay.REMUX-GRP.mkv
  Subs/English.srt
  Featurettes/Making.Of.mkv
→
Dune Part Two (2024)/
  Dune Part Two (2024).mkv
  Dune Part Two (2024).en.srt
  Making Of-featurette.mkv
```

Pack de saison :

```
Some.Show.2024.S01.COMPLETE.1080p.WEB-DL-GROUP/Some.Show.2024.S01E01.1080p.WEB-DL-GROUP.mkv
→
Some Show (2024)/Season 01/Some Show (2024) - S01E01.mkv
```

Film isolé (un dossier est créé) :

```
The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv  →  The Matrix (1999)/The Matrix (1999).mkv
```

## Garanties de sécurité

- Rien n'est écrasé : un renommage ne remplace jamais une cible existante (conflit signalé, opération ignorée).
- Tout reste dans le dossier analysé. Seuls un dossier surveillé avec une destination et la commande `apply --mode organize` déplacent vers une autre bibliothèque.
- Une seule exécution déplace des fichiers à la fois, application et ligne de commande confondues.
- Entre deux volumes, la copie est vérifiée (hash ou taille, au choix) avant la suppression de la source.
- Les opérations sont revalidées juste avant exécution ; une modification du disque depuis l'analyse est détectée.
- Chaque opération est écrite dans un journal (`history/`, un fichier JSONL par lot, synchronisé sur disque) : un lot interrompu reste annulable.
- L'annulation refuse de toucher un fichier modifié depuis le lot, ou dont l'emplacement d'origine est occupé ; ces opérations sont annoncées avant confirmation puis ignorées.
- La fenêtre ne peut pas être fermée pendant un renommage.

## Emplacements des données

| Donnée | Chemin |
|---|---|
| Réglages | `~/Library/Application Support/CleanName/settings.json` |
| Historique | `~/Library/Application Support/CleanName/history/` |
| État de la fenêtre | `~/Library/Application Support/CleanName/ui_state.json` |
| Journaux | `~/Library/Logs/CleanName/` (dont `launcher.log`) |

La variable d'environnement `CLEANNAME_HOME` redirige les réglages et l'historique vers `$CLEANNAME_HOME` et les journaux vers `$CLEANNAME_HOME/logs` (utilisée par les tests).

## Collections, séries par saison et dossiers surveillés

- **Collections** (Settings > Collections, ou l'icône en forme de pile dans l'en-tête) : propose de regrouper les films par saga ou par studio dans des dossiers `… Collection`, triés par nom ou par date de sortie. Activé par défaut (sagas) ; rien ne bouge avant Fix ou Apply. Un dossier magique déjà créé garde son propre réglage.
- **Séries par saison** : préréglage « Season folders » de Naming Format…, qui donne `Friends/Saison 01/01 - 01 - Titre.mkv`.
- **Look Up Online** (menu File) : sagas, studios et titres d'épisodes depuis TMDB, avec votre jeton. Désactivé par défaut.
- **Watched Folders…** (menu ⚙) : range tout seul les nouveaux films et séries une fois complets ; les cas ambigus attendent.

Réglages, états, limites et déploiement : [docs/WATCH.md](docs/WATCH.md).

## Ligne de commande

```
.venv/bin/cleanname-cli plan <chemin> [<chemin> …] --mode plex --json   # n'écrit rien
.venv/bin/cleanname-cli apply <chemin> --mode plex --dry-run            # idem ; sans --dry-run : demande puis applique
.venv/bin/cleanname-cli undo LOT
```

Options de `plan` et `apply` : `--mode {clean,organize,plex,rename}`, `--json`, `--depth`, `--movies-root`, `--tv-root`, `--rules`, `--preset`, `--collections`, `--collection-sort`, `--offline`. `apply` laisse de côté les éléments à vérifier, sauf avec `--include-review` ; `--yes` ne demande pas de confirmation. L'interface graphique n'utilise que le mode `plex`. `python -m cleanname --self-test` vérifie le moteur sur des exemples, `--version` affiche la version.

## Nettoyage des fichiers parasites

`cleanname-cli clean PATHS...` détecte les fichiers inutiles (`.DS_Store`, `.url`, `.nfo`,
extraits certifiés...) sans jamais toucher aux vidéos, sous-titres, audio, archives ni
illustrations Plex. Dry run par défaut ; `--confirm` met en quarantaine
(`<dossier>/.cleanname-quarantine`, réversible avec `cleanname-cli restore BATCH_ID`) ;
`--delete` supprime définitivement (irréversible, confirmation tapée). Voir
[docs/CLEANUP.md](docs/CLEANUP.md).

Dans l'interface : menu ⚙ > « Clean Directory… » (⇧⌘K) analyse les dossiers déposés et les
raccourcis (rien n'est écrit), affiche les fichiers par niveau, puis les met en quarantaine ou
les supprime après confirmation ; le rapport propose « Restore » et l'export JSON. « Empty
Quarantine… » vide définitivement les quarantaines. Un dossier désigné (raccourci, dépôt), même
une racine de volume réseau, est analysé en entier après confirmation, à profondeur illimitée
(`cleanup.max_depth` = 0) et avec un plafond de sécurité de 200 000 entrées
(`cleanup.max_entries`, rapport partiel au-delà) ; `/`, `/Users`, `~` et les dossiers système
restent refusés, ainsi que les racines de volume pour la CLI et le mode automatique. Le mode automatique s'active dans
Settings > Cleanup (Mode = Automatic) : il nettoie seulement au moment d'Apply, et uniquement
les catégories « Auto » (niveau 1 par défaut), dans un lot d'historique distinct.

```sh
.venv/bin/cleanname-cli clean ~/Downloads/MonDossier             # dry run
.venv/bin/cleanname-cli clean ~/Downloads/MonDossier --confirm   # avec confirmation
.venv/bin/cleanname-cli history && .venv/bin/cleanname-cli restore BATCH_ID
```

## Construire et publier

Prérequis : Python 3.12 « universal2 » (installeur python.org) et Rosetta (pour la version Intel) ; `gh` authentifié pour publier.

| Besoin | Commande |
|---|---|
| Construire les deux `.dmg` (double-clic) | `_Build_CleanName.command` → `dist/CleanName v<version> (Apple Silicon).dmg` et `(Intel).dmg` |
| Une seule architecture | `bash packaging/build_app.sh` (Apple Silicon, dans `build/`) ou `bash packaging/build_app.sh --intel` (Rosetta, dans `build-intel/`) |
| Commit + push, puis release GitHub proposée (double-clic) | `_PushGit_CleanName.command` (release seule à blanc : `bash packaging/publish_release.sh --dry-run`) |
| Signature Apple + notarisation (une fois) | `_AppleSign_CleanName.command` (compte Apple Developer requis) |

- La version vient de `pyproject.toml` (lue par `packaging/app.conf`) ; `src/cleanname/__init__.py` doit être identique, sinon le build s'arrête. Le build utilise `packaging/CleanName.spec` et un environnement `build*/.venv-build` par architecture (PySide6 6.12 : binaires compilés pour macOS 26 minimum, donc `MIN_OS="26.0"` dans `app.conf`).
- Sans identité Developer ID, les `.dmg` sont signés « ad hoc » et non notarisés (un `Lisez-moi.txt` dans l'image explique l'ouverture). Avec elle, ils sont notarisés automatiquement.
- `publish_release.sh` vérifie `gh`, le dépôt (`REPO` dans `app.conf`), le `CHANGELOG.md` (section `## [X.Y.Z] - AAAA-MM-JJ`, reprise comme notes de version), lance les tests, construit les deux images, écrit `SHA256SUMS.txt`, puis crée le tag `v<version>` et la release (`CleanName-v<version>-arm64.dmg`, `-x86_64.dmg`). Il refuse de continuer si le dépôt contient des modifications non commitées étrangères à la release : il ne commite jamais ces fichiers.

## Mises à jour

Au lancement (au plus une fois par jour), CleanName demande à GitHub si une version plus récente est publiée ; rien d'autre n'est envoyé. Se désactive dans Settings > General (« Check for updates at launch »). Help > « Check for Updates… » vérifie à la demande. Rien n'est installé sans votre accord (« Install and Restart », « Release Notes » ou « Later »).

- **Application (.app)** : le `.dmg` de votre architecture est téléchargé, vérifié avec `SHA256SUMS.txt`, puis l'application est remplacée après sa fermeture et rouverte (l'ancienne est restaurée en cas d'échec, journal `update.log`). Si son dossier n'est pas modifiable, le `.dmg` est simplement ouvert dans le Finder.
- **Depuis les sources** : `git pull --ff-only`, seulement si le dépôt est propre et la branche suivie ; sinon, un message demande de le faire à la main.

## Tests

```
./run.sh --test        # ou : .venv/bin/pytest -q
```

Les tests d'interface tournent en mode `offscreen` (aucune fenêtre affichée) et n'écrivent que dans des dossiers temporaires.

## Limites connues

- Séries par date (talk-shows…) sans numéro de saison : le classement en saison n'est pas déduit ; vérifiez ces éléments (statut « Needs review ») et corrigez-les à la main.
- Numérotation absolue (anime) non convertie en saison/épisode.
- Les fichiers NFO et images ne sont liés à une vidéo que s'ils portent le même nom.
- neurelease (second avis optionnel) : le code est sous licence MIT mais la licence de ses poids n'est pas précisée ; il est donc exclu de l'application empaquetée. Voir `docs/PARSER_EVALUATION.md`.
- L'application n'est pas notarisée : au premier lancement, clic droit > Ouvrir (Gatekeeper).

## Documentation

- `CHANGELOG.md` : changements de chaque version.
- `docs/ARCHITECTURE.md` : modules, flux, invariants, extension future.
- `docs/PLEX_CONVENTIONS.md` : conventions Plex appliquées.
- `docs/PARSER_EVALUATION.md` : évaluation des parseurs de noms.
- `docs/WATCH.md` : collections, séries par saison, TMDB, dossiers surveillés.
- `docs/DSM.md` : version Synology (DSM 7), installation, limites, construction.
- `docs/CLEANUP.md` : nettoyage des fichiers parasites (règles, quarantaine, CLI).
