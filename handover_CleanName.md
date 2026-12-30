# Handover — CleanName

## Projet
Application macOS (Python ≥ 3.12, PySide6) qui renomme et range films et séries selon les conventions Plex.
- `src/cleanname/core/` : moteur sans Qt (scan → analyse → plan → Apply → journal → Undo). `src/cleanname/ui/` : fenêtre.
- Lancer : `_Run_CleanName.command`. Tests : `.venv/bin/pytest -q` (environ 1550, à lancer en plusieurs lots parallèles).
- Construire : `_Build_CleanName.command`. Publier : `_PushGit_CleanName.command` puis « release GitHub : o ».
- Interface en anglais, documentation en français, CHANGELOG en anglais. Détails : `docs/ARCHITECTURE.md`, `docs/WATCH.md`.

## État actuel (30 décembre 2026)
- Version 0.5.0 sur `main` et `feature/collections-series-watch` (même commit). Suite complète verte.
- Nouveautés : collections (actives par défaut), dossiers surveillés et magiques, TMDB optionnel, vue Actions par onglets
  avec Fix / Fix All, erreurs expliquées et réparables, rien de coché par défaut, Settings et en-tête refaits.
- La release GitHub publiée est encore la 0.4.0 : pas de tag ni de `.dmg` 0.5.0.

## Prochaine action
1. Relire l'interface à l'écran (elle n'a été contrôlée que par des mesures et des tests).
2. Publier la release 0.5.0 : `_PushGit_CleanName.command` (tests, deux `.dmg`, tag, notes tirées du CHANGELOG).
   Ne pas créer de release sans `.dmg` : la mise à jour intégrée échouerait chez les utilisateurs.
3. Fusionner `main` dans `feature/dsm` (portage Synology, autre worktree) : les deux touchent `config.py`, `inplace.py`,
   `models.py` et `table_model.py`.

## Points d'attention
- Rien ne déplace un fichier hors du circuit `build_plan` → `execute` : c'est ce qui rend tout annulable.
- `tests/test_freeze_perf.py` fige les messages du planner ; les compléter dans `Session` ou `core/problems.py`.
- Collections : la décision est gardée sur la vidéo principale (`MediaItem.film`) et dans le cache d'analyse. Ré-analyser
  tout un raccourci relit les `.nfo` (plus de 20 s mesurées sur un NAS) : `NeighboursNeeded` le demande seulement si besoin.
- `SETTINGS_VERSION` = 5 : la migration a activé les collections une fois ; les dossiers surveillés gardent leur réglage.
- Plusieurs sessions peuvent partager ce dossier : vérifier la branche, ne pas en changer sous une autre.
- Jamais vérifiés en réel : l'API TMDB, un volume réseau démonté pendant un traitement, la mise à jour intégrée complète.

## Historique (plus récent en haut)
- 2026-12-30 : 0.5.0 (collections, dossiers magiques, Actions par onglets, Fix Errors, nouvelle interface).
- 2026-12-29 : 0.4.0 (mises à jour intégrées, accessibilité, Undo plus sûr).
