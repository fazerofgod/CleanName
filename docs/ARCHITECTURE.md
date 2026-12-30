# Architecture de CleanName

Python ≥ 3.12, PySide6 pour l'interface, `guessit` pour l'analyse des noms. Le cœur (`core/`) ne dépend pas de Qt.

## Modules et responsabilités

| Module | Rôle |
|---|---|
| `app.py`, `__main__.py` | Point d'entrée : `--version`, `--self-test`, sinon lance l'interface. |
| `cli.py` | `cleanname-cli` : `plan` (lecture seule), `apply`, `undo`, `clean`, `restore`, `history`, `watch`. |
| `core/pipeline.py` | Scan, analyse et plan sans interface, partagés par la CLI et la surveillance. |
| `core/film_info.py`, `film_collections.py` | Lecture des `.nfo` ; choix du dossier `… Collection` (fonction pure). |
| `core/tmdb.py` | Client et cache TMDB. L'analyse ne lit que le cache ; seul `lookup` utilise le réseau. |
| `core/watch.py` | Dossiers surveillés : stabilité, file, tout ou rien, quarantaine, état dans `watch.sqlite`. |
| `logging_setup.py` | Journalisation dans `~/Library/Logs/CleanName/`. |
| `core/config.py` | `Settings` et sections, chargement tolérant, sauvegarde atomique, emplacements (`CLEANNAME_HOME`). |
| `core/scanner.py` | Parcours des chemins (profondeur, exclusions, plafond), sans écriture. |
| `core/parsing/` | Lecture d'un nom de release : guessit (primaire), règles natives (repli), neurelease (second avis optionnel). |
| `core/cleaner.py`, `normalize.py`, `tokens.py` | Nettoyage des noms, séparateurs, casse, noms portables. |
| `core/classify.py`, `associations.py` | Rôle des fichiers (vidéo, sous-titre, NFO, image), extras, échantillons, rattachement des sidecars. |
| `core/plex.py`, `formatting.py` | Génération pure des chemins Plex (film, épisode, extra, sidecar). |
| `core/inplace.py` | Analyse « Plex sur place » : groupes film/série, cibles dans l'arbre courant. |
| `core/analysis.py`, `library.py`, `rename_rules.py` | Contexte d'analyse, index de bibliothèque, règles de renommage. |
| `core/planner.py` | Construit et revalide l'`OperationPlan` (conflits, dossiers à créer). |
| `core/executor.py`, `fsops.py` | Exécution sûre et journalisée ; primitives sans écrasement. |
| `core/history.py` | Journaux JSONL par lot, lecture, plan d'annulation. |
| `core/session.py` | Éléments en cours, modifications manuelles, `apply`, `undo_last`, `undo_batch`. |
| `dsm/` | Version Synology : `cgi.py` (session DSM), `service.py` (socket), `api.py` (Session et surveillance). Voir [DSM.md](DSM.md). |
| `ui/` | Fenêtre principale, modèles de tableau, panneau Shortcuts, dialogues Settings et History, tâches en arrière-plan (`workers.py`). |

## Flux

```
scan → parse → classify → inplace (Plex) → planner → executor → history
```

1. **scan** : liste les fichiers et dossiers ajoutés.
2. **parse** : titre, année, saison, épisodes, tags de release.
3. **classify** : film, épisode, extra, sidecar ; association des sous-titres et NFO.
4. **inplace / plex** : groupes (film ou série) et chemins cibles, tous exprimés dans l'arbre actuel.
5. **planner** : opérations, conflits, dossiers à créer.
6. **executor** : fichiers d'abord, dossiers ensuite (du plus profond au moins profond), chaque opération journalisée.
7. **history** : un fichier JSONL par lot ; sert à l'annulation (`build_undo_plan`) et à la fenêtre History.

L'interface ne fait que présenter la `Session` ; Apply et Undo s'exécutent dans un thread de travail via `Session.apply` / `undo_last` / `undo_batch`.

## Invariants de sécurité

- Aucun écrasement : rename sans remplacement (`RENAME_EXCL`), cible existante = conflit.
- Une source n'est supprimée qu'après une copie vérifiée (hash ou taille) entre volumes ; copie partielle sous `.cleanname-partial-*`.
- Seules les cibles planifiées et leurs dossiers parents manquants sont écrits.
- Revalidation du plan juste avant exécution ; erreurs rapportées par opération, sans interrompre les autres.
- Journal écrit et synchronisé (`fsync`) à chaque opération ; un lot tronqué reste lisible et annulable.
- Les opérations prévues sont écrites dans le journal avant la première : après un arrêt brutal, l'annulation retrouve celle qui était en cours.
- Un verrou (`apply.lock`) réserve l'exécution à un seul processus ; un autre (`watch.lock`) n'autorise qu'un surveillant.
- Le surveillant n'applique que des plans sans élément à vérifier ni conflit ; en cas d'échec, il annule tout le lot de l'entrée.
- Annulation : chemins exprimés dans l'état courant du disque, fichier modifié ou chemin d'origine occupé = opération bloquée et annoncée.
- L'analyse et le plan sont en lecture seule ; seule l'exécution écrit.

## Point d'extension : client torrent (Transmission), futur

Objectif : traiter automatiquement un téléchargement terminé. Ce serait un module **facultatif et isolé** (par exemple `integrations/torrent/`), jamais importé par `core/` : l'application doit fonctionner à l'identique sans lui.

Interface proposée (aucun code pour l'instant) :

- `TorrentClient` : `connect()`, `list_torrents()`, `files_of(torrent_id)`, `close()`.
- `TorrentInfo` : identifiant, nom, dossier de téléchargement, état, liste de fichiers avec leur progression.
- Résultat : une liste de chemins que la `Session` ajoute comme n'importe quel dépôt de fichiers ; le plan, la confirmation Apply et l'historique restent inchangés.

Conditions « téléchargement terminé », sans délai arbitraire :

- le client indique lui-même la fin (progression à 100 %, état « seeding » ou « stopped » avec tous les fichiers complets) ;
- aucun fichier partiel restant (`*.part`, noms provisoires du client) dans la liste du torrent ;
- utilisation d'un événement ou d'un sondage de l'état du client, jamais d'une attente fixe ;
- un torrent en cours de seed n'est pas déplacé sans que le client ait été informé du nouvel emplacement (sinon il perdrait ses fichiers) : cette question est à trancher avant toute implémentation.

Contraintes : activation explicite dans les réglages, identifiants stockés hors de `settings.json`, aucune action sans confirmation de l'utilisateur.
